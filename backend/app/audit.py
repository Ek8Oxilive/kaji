import time
import unicodedata
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete
from sqlalchemy.orm import Session

from . import pveidentity
from .config import get_settings
from .models import AuditLog

_PURGE_EVERY = 6 * 3600
_last_purge = float("-inf")


def purge_old(db: Session, days: int) -> int:
    """Supprime les entrées plus anciennes que `days` jours (0 = tout conserver). Renvoie le nombre supprimé."""
    if days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    n = db.execute(delete(AuditLog).where(AuditLog.ts < cutoff).execution_options(synchronize_session=False)).rowcount   # pas d'évaluation en Python : SQLite rend des dates sans fuseau
    db.commit()
    return n or 0


def clean(text):
    """Neutralise les caractères de contrôle et de sens d'écriture (retour à la ligne, NUL, bidi `‮`…) : une valeur choisie par un utilisateur ne doit pas tromper la lecture du journal (pentest #450, F4)."""
    if not isinstance(text, str):
        return text
    return "".join("?" if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") else c for c in text)


_REFUSALS: dict[tuple, float] = {}
_REFUSAL_USER: dict[str, list[float]] = {}
REFUSAL_REPEAT_SECONDS = 60          # une même refus (compte, action, cible) : une ligne par minute
REFUSAL_USER_MAX = 30                # et au plus 30 lignes de refus par compte et par minute, quelles que soient les cibles


def record_refusal(db: Session, *, username: str, action: str, target: str, detail: str | None = None) -> None:
    """Refus d'accès (rôle, périmètre) : dédupliqué et plafonné pour qu'un compte à faible privilège ne gonfle pas le journal, ni le collecteur (pentest #450, F5)."""
    now = time.monotonic()
    key = (username, action, target)
    if now - _REFUSALS.get(key, float("-inf")) < REFUSAL_REPEAT_SECONDS:
        return
    recent = [t for t in _REFUSAL_USER.get(username, []) if now - t < 60]
    if len(recent) >= REFUSAL_USER_MAX:
        _REFUSAL_USER[username] = recent
        return
    if len(_REFUSALS) > 5000:
        _REFUSALS.clear()
    if len(_REFUSAL_USER) > 1000:
        _REFUSAL_USER.clear()
    _REFUSALS[key] = now
    _REFUSAL_USER[username] = [*recent, now]
    record(db, username=username, connection_id=None, action=action, target=target, status="error", detail=detail)


def task_upid(raw) -> str | None:
    """L'UPID d'une réponse de Proxmox, à noter dans l'audit (`app/taskauthor.py` s'en sert) ; toute autre réponse n'est jamais recopiée."""
    return raw if isinstance(raw, str) and raw.startswith("UPID:") and len(raw) < 300 else None


def record(db: Session, *, username: str, connection_id: int | None, action: str, target: str,
           status: str, upid: str | None = None, detail: str | None = None) -> None:
    global _last_purge
    identity, kind = pveidentity.current()          # ce qui est réellement parti vers Proxmox pendant cette action ; (None, None) sinon
    row = AuditLog(username=clean(username), connection_id=connection_id, action=action, target=clean(target),
                   status=status, upid=upid, detail=(detail or None) and clean(detail[:500]),
                   pve_identity=identity and identity[:200], pve_identity_kind=kind)
    db.add(row)
    db.commit()
    from . import auditexport
    auditexport.emit(row)                                  # fichier JSON et/ou syslog (lot #445) : n'élève jamais d'exception
    if time.monotonic() - _last_purge > _PURGE_EVERY:      # purge paresseuse, au plus toutes les 6 h
        _last_purge = time.monotonic()
        purge_old(db, get_settings().kaji_audit_retention_days)
