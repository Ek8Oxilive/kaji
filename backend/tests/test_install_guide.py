"""Guide « Installer Kaji en lab » (`docs/installation-lab.md`, jalon J1, ticket #425) : il doit rester aligné sur le code.

Ce qui dérive en silence : un droit Proxmox ajouté à `FEATURES` mais absent du guide (l'installateur donne trop peu de droits), une variable de `.env.example`
que le guide n'explique pas, une commande du guide qui cite un fichier ou un module qui n'existe plus, un conseil qui contredit les garde-fous du dépôt
(rôle `Administrator`, option d'administration activée par défaut).
"""
import re
from pathlib import Path

from app.accessspec import FEATURES

ROOT = Path(__file__).resolve().parents[2]
GUIDE = (ROOT / "docs" / "installation-lab.md").read_text(encoding="utf-8")
ENV = (ROOT / ".env.example").read_text(encoding="utf-8")


def _rights_table() -> dict[str, str]:
    """Identifiant de fonction -> texte de la colonne « Droits » du tableau du guide."""
    rows = {}
    for line in GUIDE.splitlines():
        m = re.match(r"^\| `([a-z-]+)` \| [^|]+ \| (.+) \|$", line)
        if m:
            rows[m.group(1)] = m.group(2)
    return rows


def test_every_feature_of_the_access_page_is_in_the_guide_with_its_exact_rights():
    rows = _rights_table()
    assert set(rows) == {f.id for f in FEATURES}                  # ni fonction manquante, ni fonction fantôme
    for f in FEATURES:
        for path, privs in f.needs:
            expected = f"`{path}` : " + ", ".join(f"`{p}`" for p in privs)
            assert expected in rows[f.id], f"{f.id} : « {expected} » absent du guide"


def test_the_guide_labels_match_the_access_page():
    for f in FEATURES:
        assert re.search(rf"^\| `{re.escape(f.id)}` \| {re.escape(f.label)} \|", GUIDE, re.M), f.id


def test_every_variable_of_env_example_is_explained():
    variables = set(re.findall(r"^#?\s*(KAJI_[A-Z_]+)=", ENV, re.M))
    assert {"KAJI_SECRET_KEY", "KAJI_SETUP_TOKEN", "KAJI_ADMIN_USE_KAJI_TOKEN", "KAJI_TLS_SITE"} <= variables     # le motif voit bien les variables commentées
    for v in sorted(variables):
        assert v in GUIDE, f"{v} n'est pas expliquée dans le guide"


def test_the_guide_never_tells_to_give_administrator_to_the_kaji_token():
    """Règle du cadrage : jamais `Administrator` au jeton de Kaji en entreprise ; les commandes du guide n'en contiennent pas."""
    commands = "\n".join(re.findall(r"```bash\n(.*?)```", GUIDE, re.S))
    assert "Administrator" not in commands and "Permissions.Modify" not in commands
    assert "pveum acl modify / --roles PVEAuditor --users 'kaji@pve' --tokens 'kaji@pve!kaji'" in commands
    assert "--privsep 1" in commands                                # jeton à privilèges séparés : lu avec `tokens-ecriture.md`


def test_the_dangerous_admin_option_stays_off_in_the_guide_and_in_the_example():
    assert re.search(r"^# KAJI_ADMIN_USE_KAJI_TOKEN=true", ENV, re.M)                   # commentée dans l'exemple
    assert not re.search(r"^KAJI_ADMIN_USE_KAJI_TOKEN=true", GUIDE, re.M)
    assert "laisse commenté" in GUIDE


def test_the_https_instructions_use_both_compose_files_and_the_real_port():
    assert "docker compose -f docker-compose.yml -f docker-compose.tls.yml up -d --build" in GUIDE
    assert "8443" not in GUIDE                                      # Caddy écoute sur 443 (`KAJI_TLS_PORT`), pas 8443
    assert '"${KAJI_TLS_BIND:-0.0.0.0}:${KAJI_TLS_PORT:-443}:443"' in (ROOT / "docker-compose.tls.yml").read_text(encoding="utf-8")


def test_the_files_and_commands_cited_by_the_guide_exist():
    for rel in sorted(set(re.findall(r"`((?:docs|deploy|backend)/[A-Za-z0-9_./-]+\.(?:md|py|yml|conf))`", GUIDE))):
        assert (ROOT / rel).exists(), rel
    assert (ROOT / "docker-compose.tls.yml").exists() and (ROOT / "backend" / "app" / "admin_cli.py").exists()
    assert (ROOT / "backend" / "app" / "migrations.py").exists()
    cli = (ROOT / "backend" / "app" / "admin_cli.py").read_text(encoding="utf-8")
    assert "reset-password" in cli and "--user" in cli


def test_the_guide_says_what_it_has_not_proven():
    """Honnêteté : le rejeu par un tiers n'est que déclaré par le propriétaire, sans compte rendu (tickets #428, #461) ; la restauration renvoie à #429."""
    assert "#428" in GUIDE and "#429" in GUIDE
    assert GUIDE.count("sans compte rendu joint") == 2 and "aucune relecture de sécurité par un tiers" in GUIDE


def test_the_short_version_comes_first_and_uses_the_three_scripts():
    quick = GUIDE.split("## Version rapide", 1)[1].split("## Version détaillée", 1)[0]
    for script in ("tools/proxmox-create-ct.sh", "install.sh", "tools/proxmox-setup.sh"):
        assert f"https://raw.githubusercontent.com/Ek8Oxilive/kaji/main/{script} -o " in quick, script
        assert (ROOT / script).is_file()
    assert "**`main`**" in quick and "<details>" not in quick            # ce que les scripts installent est dit ; rien de replié


def test_every_script_option_shown_in_the_guide_exists_in_the_script():
    commands = "\n".join(re.findall(r"```bash\n(.*?)```", GUIDE, re.S))
    seen = 0
    for script, path in (("proxmox-create-ct.sh", "tools/proxmox-create-ct.sh"), ("install.sh", "install.sh"), ("proxmox-setup.sh", "tools/proxmox-setup.sh")):
        source = (ROOT / path).read_text(encoding="utf-8")
        for line in commands.splitlines():
            m = re.match(rf"sh (?:/root/)?{re.escape(script)}\b([^#]*)", line)
            for option in re.findall(r"--[a-z-]+", m.group(1) if m else ""):
                seen += 1
                assert re.search(rf"^\s*{option}(\|-[a-z])?\)", source, re.M), f"{script} {option}"
    assert seen >= 4                                                      # le contrôle voit bien des options


def test_the_guide_warns_that_ref_does_not_pin_the_published_images():
    image = (ROOT / "docker-compose.image.yml").read_text(encoding="utf-8")
    assert "${KAJI_VERSION:-latest}" in image
    assert "`--ref` ne choisit pas l'image" in GUIDE and "echo 'KAJI_VERSION=" in GUIDE

