import time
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


def record(db: Session, *, username: str, connection_id: int | None, action: str, target: str,
           status: str, upid: str | None = None, detail: str | None = None) -> None:
    global _last_purge
    identity, kind = pveidentity.current()          # ce qui est réellement parti vers Proxmox pendant cette action ; (None, None) sinon
    row = AuditLog(username=username, connection_id=connection_id, action=action, target=target,
                   status=status, upid=upid, detail=(detail or None) and detail[:500],
                   pve_identity=identity and identity[:200], pve_identity_kind=kind)
    db.add(row)
    db.commit()
    from . import auditexport
    auditexport.emit(row)                                  # fichier JSON et/ou syslog (lot #445) : n'élève jamais d'exception
    if time.monotonic() - _last_purge > _PURGE_EVERY:      # purge paresseuse, au plus toutes les 6 h
        _last_purge = time.monotonic()
        purge_old(db, get_settings().kaji_audit_retention_days)
