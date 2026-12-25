"""Mise à jour de Kaji lui-même : version installée, nouveautés sur GitHub, notification et demande de mise à jour.

Kaji n'exécute RIEN sur l'hôte : il dépose un fichier de demande (`<dossier>/demande/demande`) que le service installé par `tools/update.sh --install`
remarque, et il lit l'état que ce script écrit dans `<dossier>/etat` (monté en lecture seule). Ni socket Docker, ni commande, ni saisie transmise.
La vérification interroge le dépôt public, sans jeton, au plus toutes les 6 h ; `KAJI_UPDATE_CHECK=false` la coupe.
"""
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, healthreport
from .config import get_settings
from .crypto import decrypt
from .models import HealthReport, SelfUpdate

log = logging.getLogger("kaji.selfupdate")
REPO = "Ek8Oxilive/kaji"
COMPARE = "https://api.github.com/repos/" + REPO + "/compare/{base}...main"
CHECK_EVERY = timedelta(hours=6)
NOTIFY_EVERY = timedelta(hours=24)          # plusieurs fusions par jour : une notification par jour au plus
STALE_RUN = timedelta(hours=1)              # « en cours » depuis plus longtemps : le script est mort (redémarrage de la machine…)
STALE_REQUEST = timedelta(minutes=2)        # demande toujours là : le service ne répond pas
MAX_CHANGES = 15
ACTOR = "mise à jour de Kaji"
SHA = re.compile(r"[0-9a-f]{40}")
STATES = ("en_cours", "reussie", "a_jour", "echec", "annulee", "casse")
STEPS = ("preparation", "sauvegarde", "telechargement", "construction", "demarrage", "controle", "retour")
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


def get_transport() -> httpx.AsyncBaseTransport | None:
    """Remplacé par un faux GitHub dans les tests."""
    return None


def _root() -> Path:
    return Path(get_settings().kaji_update_dir)


def _request_file() -> Path:
    return _root() / "demande" / "demande"


def _read(name: str) -> str | None:
    try:
        with open(_root() / "etat" / name, "rb") as f:
            return f.read(2000).decode("utf-8", "replace").strip()
    except OSError:
        return None


def installed_version() -> str | None:
    value = _read("version")
    return value if value and SHA.fullmatch(value) else None


def service_installed() -> bool:
    folder = _root() / "demande"
    return _read("service") is not None and folder.is_dir() and os.access(folder, os.W_OK)


def run_state(now: datetime | None = None) -> dict | None:
    """État de la dernière mise à jour. Chaque champ est vérifié : seules des valeurs connues sont renvoyées."""
    try:
        data = json.loads(_read("etat.json") or "")
        if data["etat"] not in STATES or data["etape"] not in STEPS:
            return None
    except (ValueError, KeyError, TypeError):
        return None
    out = {"state": data["etat"], "step": data["etape"]}
    for key, name, pattern in (("de", "from", SHA), ("vers", "to", SHA), ("debut", "started_at", STAMP), ("fin", "finished_at", STAMP)):
        value = data.get(key)
        out[name] = value if isinstance(value, str) and pattern.fullmatch(value) else None
    if out["state"] == "en_cours":
        started = datetime.fromisoformat(out["started_at"].replace("Z", "+00:00")) if out["started_at"] else None
        if started is None or (now or datetime.now(timezone.utc)) - started > STALE_RUN:
            out["state"] = "interrompue"
    return out


def request_state(now: datetime | None = None) -> str | None:
    """None : pas de demande ; `pending` : déposée ; `ignored` : personne ne l'a prise."""
    try:
        age = (now or datetime.now(timezone.utc)) - datetime.fromtimestamp(os.lstat(_request_file()).st_mtime, timezone.utc)
    except OSError:
        return None
    return "ignored" if age > STALE_REQUEST else "pending"


def deposit() -> None:
    """Dépose la demande. Le contenu est vide : seul son existence compte. `OSError` si impossible."""
    path = _request_file()
    path.unlink(missing_ok=True)                                   # seulement une demande ignorée : l'appelant a déjà refusé une demande fraîche
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))


def row_of(db: Session) -> SelfUpdate:
    row = db.get(SelfUpdate, 1)
    if row is None:
        row = SelfUpdate(id=1, check_enabled=True, notify=False, changes="[]")
        db.add(row)
        db.commit()
    return row


def aware(value: datetime | None) -> datetime | None:
    return None if value is None else value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _titles(commits: list) -> list[str]:
    titles = []
    for c in reversed(commits):                                    # GitHub les donne du plus ancien au plus récent
        message = c.get("commit", {}).get("message") if isinstance(c, dict) else None
        title = str(message or "").strip().split("\n")[0]
        if title and not title.lower().startswith(("merge ", "merge:")):
            titles.append(audit.clean(title[:150]))
    return titles[:MAX_CHANGES]


async def _compare(base: str) -> tuple[str | None, int | None, str | None, list[str]]:
    """`(erreur, avance, dernier commit, titres)`. Aucune réponse de GitHub n'est recopiée dans une erreur."""
    try:
        async with httpx.AsyncClient(transport=get_transport(), timeout=15, follow_redirects=False) as client:
            r = await client.get(COMPARE.format(base=base), headers={"Accept": "application/vnd.github+json", "User-Agent": "kaji"})
    except httpx.HTTPError:
        return "network", None, None, []
    if r.status_code in (403, 429):
        return "rate_limit", None, None, []
    if r.status_code == 404:
        return "unknown_version", None, None, []
    try:
        data = r.json()
        ahead, commits = data["ahead_by"], data["commits"]
        if r.status_code != 200 or type(ahead) is not int or ahead < 0 or not isinstance(commits, list):
            raise ValueError
        head = commits[-1]["sha"] if commits else base
        if not SHA.fullmatch(head):
            raise ValueError
    except (ValueError, KeyError, TypeError, IndexError):
        return "reply", None, None, []
    return None, ahead, head, _titles(commits)


async def check(db: Session, now: datetime | None = None) -> SelfUpdate:
    """Interroge GitHub et enregistre le résultat. Sans version connue, rien ne part."""
    now = now or datetime.now(timezone.utc)
    row = row_of(db)
    base = installed_version()
    if base is None:
        return row
    error, ahead, latest, titles = await _compare(base)
    if error and row.base_sha == base:                             # panne passagère : on garde ce qu'on savait
        row.checked_at, row.error = now, error
    else:
        row.checked_at, row.error, row.base_sha = now, error, base
        row.ahead, row.latest, row.changes = ahead, latest, json.dumps(titles, ensure_ascii=False)
    db.commit()
    return row


def _destinations(db: Session) -> list[tuple[HealthReport, str]]:
    """Les canaux réglés pour le rapport de santé, sans doublon entre deux connexions."""
    seen, out = set(), []
    for row in db.scalars(select(HealthReport).order_by(HealthReport.conn_id)).all():
        for channel, on in (("email", row.email_enabled), ("teams", row.teams_enabled)):
            if not on:
                continue
            if channel == "email":
                key = (channel, row.smtp_host, row.mail_to)
            else:
                try:
                    key = (channel, decrypt(get_settings().kaji_secret_key, row.teams_url_enc or ""))
                except ValueError:
                    key = (channel, row.teams_url_enc)
            if key not in seen:
                seen.add(key)
                out.append((row, channel))
    return out


def _message(lang: str, row: SelfUpdate) -> tuple[str, str]:
    say = healthreport.translator(lang)
    subject = say("[Kaji] Une nouvelle version est disponible", "[Kaji] A new version is available")
    lines = [say("{n} changement(s) depuis la version installée.", "{n} change(s) since the installed version.", n=row.ahead), ""]
    lines += [f"- {t}" for t in json.loads(row.changes)]
    lines += ["", say("Pour l'installer : page « Mises à jour » de Kaji, ou la commande kaji-maj.", "To install it: Kaji's \"Updates\" page, or the kaji-maj command.")]
    return subject, "\n".join(lines)


async def notify(db: Session, row: SelfUpdate, now: datetime) -> None:
    if not row.notify or row.error or not row.ahead or row.latest == row.notified_latest:
        return
    if row.notified_at and now - aware(row.notified_at) < NOTIFY_EVERY:
        return
    results = []
    for report, channel in _destinations(db):
        subject, text = _message(report.lang, row)
        results.append((channel, await healthreport.deliver(report, channel, subject, text)))
    if not results:
        return
    if any(error is None for _, error in results):                 # tout en échec : on réessaiera à la prochaine vérification
        row.notified_latest, row.notified_at = row.latest, now
        db.commit()
    audit.record(db, username=ACTOR, connection_id=None, action="kaji-update-notify", target="kaji",
                 status="error" if any(e for _, e in results) else "started", detail=" ; ".join(f"{c} : {e or 'envoyé'}" for c, e in results))


async def run_due(db: Session, now: datetime | None = None) -> bool:
    """Vérifie si c'est l'heure (6 h, ou dès que la version installée a changé) puis prévient. Renvoie True si GitHub a été interrogé."""
    now = now or datetime.now(timezone.utc)
    if not get_settings().kaji_update_check:
        return False
    base = installed_version()
    row = row_of(db)
    if base is None or not row.check_enabled:
        return False
    if row.base_sha == base and row.checked_at and now - aware(row.checked_at) < CHECK_EVERY:
        return False
    await notify(db, await check(db, now), now)
    return True
