"""Auteur d'une tâche Proxmox : le compte de Kaji qui l'a LANCÉE, retrouvé dans le journal d'audit par l'UPID exact (jamais deviné d'après l'heure ou la machine).

Proxmox ne connaît que le jeton (le même pour tous) : l'audit de Kaji, lui, garde le compte et l'UPID de chaque tâche lancée.
- Arrêter une tâche n'en fait pas l'auteur (`task-stop` est écarté) ; la première ligne qui porte l'UPID l'emporte.
- Une exécution du planificateur est dite « planifiée », avec le compte qui a créé la planification si elle existe encore.
- Sans ligne d'audit (tâche lancée dans Proxmox, par la HA, ou audit purgé) : pas de nom.
- Le journal d'audit est réservé aux administrateurs (`app/roles.py`) : un autre rôle ne voit que SON propre nom.
"""
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import AdminUser, AuditLog, ScheduledAction
from .roles import normalize

SCHEDULER = "planificateur"                      # `scheduler.ACTOR`
_SCHEDULE_ID = re.compile(r"#([0-9]{1,18}) .*", re.S)    # début du détail écrit par `scheduler.run_due`

MARGIN = timedelta(days=1)


def _utc(d):
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)      # SQLite rend des dates sans fuseau


def _schedule_author(db: Session, row: AuditLog) -> str | None:
    """Le créateur de la planification, seulement si c'est bien la même : SQLite peut redonner l'identifiant d'une planification supprimée à une nouvelle."""
    m = _SCHEDULE_ID.fullmatch(row.detail or "")
    s = db.get(ScheduledAction, int(m[1])) if m else None
    if s is None or s.conn_id != row.connection_id or _utc(s.created_at) > _utc(row.ts):
        return None
    return s.created_by


def authors(db: Session, conn_id: int, tasks: list[dict], viewer: AdminUser) -> dict[str, dict]:
    """`{upid: {"kaji_user", "scheduled"}}` pour les tâches lancées par Kaji sur cette connexion, réduit à ce que `viewer` a le droit de savoir."""
    if not tasks:
        return {}
    starts = [datetime.fromisoformat(t["start"]) for t in tasks if t["start"]]
    # L'UPID n'est pas indexé, la date l'est : inutile de relire l'audit d'avant la plus ancienne tâche (un jour de marge si les horloges diffèrent).
    since = [AuditLog.ts >= min(starts) - MARGIN] if len(starts) == len(tasks) else []
    rows = db.scalars(select(AuditLog).where(*since, AuditLog.connection_id == conn_id, AuditLog.upid.in_([t["upid"] for t in tasks]),
                                             AuditLog.action != "task-stop").order_by(AuditLog.id)).all()
    admin = normalize(viewer.role) == "admin"
    out: dict[str, dict] = {}
    for r in rows:
        if r.upid in out:
            continue
        scheduled = r.username == SCHEDULER and r.action.startswith("schedule-")
        name = _schedule_author(db, r) if scheduled else r.username
        out[r.upid] = {"kaji_user": name if admin or name == viewer.username else None, "scheduled": scheduled}
    return out
