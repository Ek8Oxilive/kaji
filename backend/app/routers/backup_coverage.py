"""VM et conteneurs sans sauvegarde récente (#625). Lecture seule, tout rôle ; un compte restreint ne voit que ses machines."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from .. import roles, scope
from ..backupcoverage import blind, collect, problems
from ..db import get_db
from ..deps import get_client_factory
from ..models import AdminUser
from .auth import current_user
from .cluster import Factory, _px

router = APIRouter(prefix="/api/connections/{conn_id}", tags=["backups"])


@router.get("/backup-coverage")
async def backup_coverage(conn_id: int, days: int = Query(default=7, ge=1, le=365), db: Session = Depends(get_db),
                          factory: Factory = Depends(get_client_factory), user: AdminUser = Depends(current_user)):
    """Machines sans sauvegarde ou dont la dernière a plus de `days` jours. `in_job` : couverte par un job planifié (`null` : inconnu)."""
    async def px(path, /, **params):
        return await _px(db, factory, conn_id, "get", path, **params)

    data = await collect(px, await px("/cluster/resources"))
    limits = scope.scope_of(db, user.id) if roles.normalize(user.role) != "admin" else None
    data["guests"] = scope.filter_guests(limits, conn_id, data["guests"])
    try:
        rows = await px("/cluster/backup-info/not-backed-up")
        outside = {r.get("vmid") for r in rows if isinstance(r, dict)} if isinstance(rows, list) else None
    except HTTPException:
        outside = None
    unsure = blind(data)                                        # lecture impossible : aucune machine n'est accusée
    items = [] if unsure else problems(data, days, datetime.now(timezone.utc))
    for i in items:
        i["in_job"] = None if outside is None else i["vmid"] not in outside
    return {"days": days, "total": len(data["guests"]), "items": items, "complete": not unsure and not data["unreadable"],
            "blind": unsure, "no_storage": data["no_storage"],
            "unreadable": [] if limits is not None else data["unreadable"]}     # noms de stockages et de nœuds : hors périmètre
