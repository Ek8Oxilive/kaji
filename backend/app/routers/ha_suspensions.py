"""Règles HA mises de côté par Kaji (`app/affinity.py`) : la liste de ce qui attend, et le bouton « Réactiver ». Administrateurs pour l'écriture, audité."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import affinity, audit, maintenance
from ..db import get_db
from ..deps import get_client_factory
from ..models import AdminUser, Connection, HaRuleSuspension, MaintenanceRun
from .auth import current_user
from .cluster import Factory

router = APIRouter(prefix="/api", tags=["ha-suspensions"], dependencies=[Depends(current_user)])

BUSY = "Une maintenance travaille en ce moment : arrête-la d'abord"


class RestoreBody(BaseModel):
    confirm: bool = False


@router.get("/ha-suspensions")
async def waiting(db: Session = Depends(get_db)):
    """Toutes les règles en attente, toutes connexions. `expected` : la maintenance qui les a mises de côté est ouverte et se passe bien."""
    names = dict(db.execute(select(Connection.id, Connection.name)).all())
    out = []
    for row in affinity.pending(db):
        run = db.get(MaintenanceRun, row.run_id)
        if run is not None and run.connection_id == row.connection_id:
            run = maintenance.get_run(db, row.connection_id, run.id)
        expected = run is not None and not run.closed and run.status in ("running", "ok")
        out.append({**affinity.shape(row), "id": row.id, "connection_id": row.connection_id, "connection": names.get(row.connection_id), "node": row.node,
                    "since": row.created_at.isoformat(), "error": row.error, "expected": expected, "busy": run is not None and not run.closed and run.status == "running"})
    return {"items": out}


@router.post("/connections/{conn_id}/ha-suspensions/{row_id}/restore")
async def restore(body: RestoreBody, conn_id: int, row_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory),
                  user: AdminUser = Depends(current_user)):
    """Remet la règle comme avant, à la demande (même si cela déplace des machines : la HA les ramène)."""
    def refuse(code: int, msg: str):
        audit.record(db, username=user.username, connection_id=conn_id, action="ha-affinity-restore", target=f"suspension/{row_id}", status="error", detail=msg)
        raise HTTPException(code, msg)

    row = db.get(HaRuleSuspension, row_id)
    if row is None or row.connection_id != conn_id or row.restored_at is not None:
        refuse(404, "Règle en attente introuvable")
    if not body.confirm:
        refuse(400, "Confirmation requise")
    run = maintenance.open_run(db, conn_id)
    if run is not None and run.status == "running":
        refuse(409, BUSY)
    if not await affinity.restore(db, factory, row, user.username, force=True):
        raise HTTPException(502, row.error)
    return {"restored": row.rule}
