#!/usr/bin/env python3
"""Génère `docs/CARTE.md` : la carte du projet (un fichier par ligne, avec son rôle et ses routes), pour retrouver vite où est quoi sans tout lire.

Usage : `python3 tools/carte.py > docs/CARTE.md`. Les rôles viennent des docstrings (Python), du commentaire `/** … */` en tête du fichier ou devant le composant
qui porte son nom (TypeScript) et du premier commentaire (scripts, YAML) : une phrase fausse se corrige dans le fichier. `ROLES` ne sert qu'aux fichiers sans commentaire.
"""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX = 90
ROLES: dict[str, str] = {
    'backend/app/audit.py': "Journal d'audit : écrire un événement (`record`), sans secret",
    'backend/app/config.py': "Réglages du backend lus dans l'environnement (variables KAJI_*)",
    "backend/app/db.py": "Connexion à la base SQLite (moteur, sessions, taille du pool)",
    "backend/app/main.py": "Application FastAPI : montage, en-têtes, erreurs de validation, planificateur",
    "backend/app/models.py": "Tables de la base (SQLAlchemy)",
    'backend/app/proxmox.py': "Client HTTP de l'API Proxmox (jeton ou ticket, TLS, erreurs)",
    "backend/app/routers/auth.py": "Connexion à Kaji : première configuration, session, mot de passe",
    "backend/app/routers/connections.py": "Connexions aux clusters Proxmox : créer, tester, modifier, supprimer",
    'frontend/src/App.tsx': "Racine de l'application : session, pages, navigation",
    "frontend/src/pages/Acces.tsx": "Page Accès : utilisateurs, rôles, ACL, jetons, realms",
    "frontend/src/pages/AuthScreen.tsx": "Écran de connexion et de première configuration",
    "frontend/src/pages/Ceph.tsx": "Page Ceph : état, moniteurs, OSD, pools",
    "frontend/src/pages/Connections.tsx": "Page Connexions : clusters Proxmox, certificat, jeton de service",
    "frontend/src/pages/Dashboard.tsx": "Tableau de bord : nœuds, machines, regroupements, actions",
    'frontend/src/pages/Machine.tsx': "Page d'une machine (VM ou conteneur) et ses onglets",
    'frontend/src/pages/Node.tsx': "Page d'un nœud : système, disques, pare-feu, réplication",
    "frontend/src/pages/Reseau.tsx": "Page Réseau : interfaces, pare-feu, SDN",
    "frontend/src/pages/Sauvegardes.tsx": "Page Sauvegardes : fichiers, jobs, restauration",
    "frontend/src/pages/Stockage.tsx": "Page Stockage : usage, contenu, configuration",
    "frontend/src/pages/Taches.tsx": "Page Tâches : tâches, journal du cluster, planifications, alertes",
    ".github/workflows/ci.yml": "CI : tests backend, build frontend, Docker et essais",
}


def clip(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip().rstrip(".")
    return s if len(s) <= MAX else s[: MAX - 1].rstrip() + "…"


def py_doc(p: Path) -> str:
    try:
        d = ast.get_docstring(ast.parse(p.read_text(encoding="utf-8")))
    except SyntaxError:
        d = None
    return clip(d.split("\n\n")[0]) if d else ""


ROUTE = re.compile(r'@router\.(get|post|put|delete|patch)\(\s*(?:f)?(?:"([^"]*)"|([A-Z_]+)(?:\s*\+\s*"([^"]*)")?)')
CONST = re.compile(r'^([A-Z_]+)\s*=\s*"([^"]+)"', re.M)


def routes(p: Path) -> str:
    """Toutes les routes du routeur, groupées par chemin (`GET,PUT /x`) pour que `grep` trouve n'importe laquelle."""
    src = p.read_text(encoding="utf-8")
    prefix = ""
    m = re.search(r'APIRouter\([^)]*prefix="([^"]*)"', src)
    if m:
        prefix = m.group(1).replace("/api/connections/{conn_id}", "")
    consts = dict(CONST.findall(src))
    out: dict[str, list[str]] = {}
    for verb, path, name, tail in ROUTE.findall(src):
        path = path or (consts.get(name, name) + (tail or ""))                  # chemin donné par une constante du fichier
        if prefix != "/api/connections":
            path = path.replace("{conn_id}", "").replace("/api/connections", "").replace("/{conn_id}", "")
        out.setdefault(f"{prefix}{path}", []).append(verb.upper())
    return "; ".join(f"{','.join(verbs)} {path}".rstrip() for path, verbs in out.items())


DECL = re.compile(r"^(?:export\s|function\s|const\s|let\s|interface\s|type\s|class\s)", re.M)


EXPORT = re.compile(r"^export (?:default )?(?:async )?(?:function|const|class|interface|type) (\w+)", re.M)


def ts_doc(p: Path) -> str:
    """Seul un commentaire qui parle du FICHIER compte : en tête (avant toute déclaration) ou juste devant l'export qui porte son nom."""
    src = p.read_text(encoding="utf-8")
    for m in re.finditer(r"/\*\*(.*?)\*/", src, re.S):
        own = re.match(rf"\s*export (?:default )?(?:async )?(?:function|const) {re.escape(p.stem)}\b", src[m.end():])
        if own or (p.parent.name != "types" and not DECL.search(src[:m.start()])):
            return clip(re.sub(r"\n\s*\*", " ", m.group(1)))
    names = EXPORT.findall(src)                              # à défaut : ce que le fichier exporte (jamais trompeur, et trouvable par grep)
    return clip("exporte " + ", ".join(names)) if names else ""


def comment_doc(p: Path) -> str:
    """Scripts, YAML, Caddy, nginx : le premier commentaire (ou `name:` d'un workflow)."""
    if p.suffix == ".py":
        return py_doc(p)
    for line in p.read_text(encoding="utf-8").split("\n")[:12]:
        m = re.match(r"\s*(?:#(?!!)|//|/\*+)\s*(\S.*?)(?:\*/)?$", line)
        if m:
            return clip(m.group(1))
    return ""


def section(title: str, files: list[Path], base: Path, doc, extra=None) -> list[str]:
    lines = [f"\n## {title}"]
    for f in sorted(files):
        if f.name == "__init__.py":
            continue
        d = ROLES.get(f.relative_to(base).as_posix()) or doc(f)
        e = extra(f) if extra else ""
        lines.append(f"- `{f.relative_to(base).as_posix()}` — {d}" + (f" — {e}" if e else ""))
    return lines


def build() -> str:
    out = ["# Carte du projet (générée : `python3 tools/carte.py > docs/CARTE.md`)", "",
           "Trouver où est quelque chose : `grep -i mot docs/CARTE.md`. Règles : un test par module (`backend/tests/test_<module>.py`) ; "
           "un doc d'API par fonction (`docs/api/<fonction>.md`) ; types front par domaine (`frontend/src/lib/types/<domaine>.ts`). "
           "Pour modifier une route : lire son routeur et son `*spec.py` (validation), pas plus."]
    app = ROOT / "backend/app"
    out += section("Backend : modules (validation, règles pures, client Proxmox)", [f for f in app.glob("*.py")], ROOT, py_doc)
    out += section("Backend : routeurs (auto-chargés, un fichier = une fonction)", list((app / "routers").glob("*.py")), ROOT, py_doc, routes)
    fe = ROOT / "frontend/src"
    out += section("Frontend : pages", list((fe / "pages").glob("*.tsx")), ROOT, ts_doc)
    out += section("Frontend : composants", list((fe / "components").rglob("*.tsx")), ROOT, ts_doc)
    out += section("Frontend : lib", [f for f in (fe / "lib").rglob("*.ts*")], ROOT, ts_doc)
    ops = [f for pattern in ("*.sh", "docker-compose*.yml", "deploy/*", "tools/*", ".github/workflows/*.yml", "frontend/scripts/*", "frontend/src/*.ts*")
           for f in ROOT.glob(pattern) if f.is_file()]
    out += section("Installation, déploiement, outils, CI, entrée du frontend", ops, ROOT, comment_doc)
    docs = ROOT / "docs"
    lines = ["\n## Documentation"]
    for f in sorted(docs.glob("*.md")) + sorted((docs / "api").glob("*.md")):
        if f.name == "CARTE.md":
            continue                      # la carte ne se décrit pas elle-même (son contenu changerait à chaque génération)
        m = re.search(r"^#\s+(.+)$", f.read_text(encoding="utf-8"), re.M)
        lines.append(f"- `{f.relative_to(ROOT).as_posix()}` — {clip(m.group(1)) if m else ''}")
    out += lines
    return "\n".join(out)


def main() -> None:
    print(build())


if __name__ == "__main__":
    main()
