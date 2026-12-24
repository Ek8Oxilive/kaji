"""Vieux snapshots (#638) : liste en lecture seule, tout rôle. Un compte restreint à des machines est refusé (politique par défaut de `app/scope.py`) : il a l'onglet Snapshots de chacune."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_client_factory
from ..oldsnapshots import blind, collect, old, state_sizes, undated
from .auth import current_user
from .cluster import Factory, _px

router = APIRouter(prefix="/api/connections/{conn_id}", tags=["snapshots"], dependencies=[Depends(current_user)])


@router.get("/old-snapshots")
async def old_snapshots(conn_id: int, days: int = Query(default=30, ge=1, le=365), db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """Snapshots de plus de `days` jours. `complete` : toutes les machines visibles ont été lues ; `blind` : rien ne permet de conclure ; `hidden` : des machines sont peut-être invisibles au jeton."""
    async def px(path, /, **params):
        return await _px(db, factory, conn_id, "get", path, **params)

    data = await collect(px, await px("/cluster/resources"))
    items = old(data, days, datetime.now(timezone.utc))
    await state_sizes(px, items)
    for i in items:
        del i["time"]                                           # interne (tri) : l'interface lit `date`
    return {"days": days, "total": len(data["guests"]), "read": len(data["snaps"]), "items": items, "undated": undated(data),
            "complete": not data["unreadable"] and not data["hidden"], "blind": blind(data), "hidden": data["hidden"], "unreadable": data["unreadable"]}
