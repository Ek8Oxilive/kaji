"""Prévision de capacité (lecture seule) : stockage plein dans X jours, RAM restante si un nœud tombe."""
import asyncio
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..capacityspec import MIN_DAYS, forecast, memory, urgency
from ..db import get_db
from ..deps import get_client_factory
from ..storagespec import shape_storages
from ..witness import witness_nodes
from .actions import NODE
from .auth import current_user
from .cluster import Factory, _px

router = APIRouter(prefix="/api/connections/{conn_id}/capacity", tags=["capacity"], dependencies=[Depends(current_user)])

_PARALLEL = 6          # historiques lus en même temps


@router.get("/storage")
async def storage_capacity(conn_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """Un résultat par stockage (un seul pour un stockage partagé), le plus urgent d'abord. Un historique refusé n'empêche pas les autres."""
    rows = shape_storages(await _px(db, factory, conn_id, "get", "/cluster/resources", type="storage"))
    chosen: dict = {}
    for r in rows:
        key = r["storage"] if r["shared"] else (r["storage"], r["node"])
        if key not in chosen or (r["active"] and not chosen[key]["active"]):
            chosen[key] = r
    limit = asyncio.Semaphore(_PARALLEL)

    async def one(r: dict) -> dict:
        out = {"storage": r["storage"], "node": None if r["shared"] else r["node"], "shared": r["shared"], "used": r["used"],
               "total": r["total"], "status": "inactive", "days_left": None, "per_day": None, "history_days": 0.0}
        if not r["active"]:
            return out
        out["status"] = "unreadable"
        # le nom du nœud et du stockage viennent de Proxmox et entrent dans un chemin : forme vérifiée
        if r["used"] is None or not r["total"] or not re.fullmatch(NODE, r["node"] or "") or r["storage"] in (".", ".."):
            return out
        async with limit:
            try:
                data = await _px(db, factory, conn_id, "get", f"/nodes/{r['node']}/storage/{quote(r['storage'], safe='')}/rrddata",
                                 timeframe="month", cf="AVERAGE")
            except HTTPException:
                return out
        return {**out, **forecast(data, r["used"], r["total"])} if isinstance(data, list) else out

    return {"min_days": MIN_DAYS, "storages": sorted(await asyncio.gather(*(one(r) for r in chosen.values())), key=urgency)}


@router.get("/memory")
async def memory_capacity(conn_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """RAM restante si chaque nœud tombe. Les nœuds témoins (vote seulement) ne comptent pas."""
    items = await _px(db, factory, conn_id, "get", "/cluster/resources")
    return memory(items, witness_nodes(db, conn_id))
