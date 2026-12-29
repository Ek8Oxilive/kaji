"""Mode maintenance d'un nœud : le vider puis remettre les machines à leur place (`app/maintenance.py`). Lecture : tout compte non restreint ; actions : administrateurs
(`app/roles.py`), avec confirmation et nom du nœud retapé, auditées."""
from fastapi import APIRouter, Depends, HTTPException, Path, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import audit, clusterupdate, maintenance
from ..db import get_db
from ..deps import get_client_factory
from ..models import AdminUser
from .actions import NODE
from .auth import current_user
from .cluster import Factory, _get_or_404

router = APIRouter(prefix="/api/connections/{conn_id}", tags=["maintenance"], dependencies=[Depends(current_user)])

CLUSTER_UPDATING = "Une mise à jour du cluster est en cours et gère la maintenance elle-même : arrête-la d'abord"
NEED_CONFIRM = "Confirme et retape le nom exact du nœud"


class EnterBody(BaseModel):
    dry_run: bool = False
    confirm: bool = False
    type_name: str | None = Field(default=None, max_length=80)
    accept_running: bool = False
    accept_remaining: bool = False
    accept_rules: bool = False
    with_local_disks: bool = True
    target: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$", description="Nœud de destination unique (sinon réparti)")


class ExitBody(BaseModel):
    dry_run: bool = False
    confirm: bool = False
    type_name: str | None = Field(default=None, max_length=80)
    accept_running: bool = False
    accept_remaining: bool = False


class ResumeBody(BaseModel):
    confirm: bool = False
    accept_running: bool = False
    accept_remaining: bool = False
    accept_rules: bool = False


class CloseBody(BaseModel):
    confirm: bool = False
    type_name: str | None = Field(default=None, max_length=80)


class _Guard:
    """Audite tout refus d'une action de maintenance."""

    def __init__(self, db, user, conn_id, action, target):
        self.db, self.kw = db, {"username": user.username, "connection_id": conn_id, "action": f"maintenance-{action}", "target": target}

    def __enter__(self):
        return self

    def __exit__(self, kind, exc, tb):
        if isinstance(exc, HTTPException):
            audit.record(self.db, status="error", detail=str(exc.detail), **self.kw)
        return False

    def confirmed(self, confirm: bool, typed: str | None = None, node: str | None = None):
        if not confirm or (node is not None and typed != node):
            raise HTTPException(400, NEED_CONFIRM if node is not None else "Confirmation requise")


def _not_during_cluster_update(db: Session, conn_id: int):
    """La mise à jour du cluster vide et remplit les nœuds elle-même : ne rien changer sous ses pieds tant qu'elle tourne ou attend (l'arrêt, lui, reste permis)."""
    run = clusterupdate.latest(db, conn_id)
    if clusterupdate.is_open(run) and run.status in ("running", "waiting"):
        raise HTTPException(409, CLUSTER_UPDATING)


@router.get("/maintenance")
async def state(conn_id: int, db: Session = Depends(get_db)):
    """La maintenance ouverte (s'il y en a une) et la dernière terminée."""
    _get_or_404(db, conn_id)
    current, last = maintenance.open_run(db, conn_id), maintenance.last_closed(db, conn_id)
    return {"run": current and maintenance.shape_run(db, current), "last": last and maintenance.shape_run(db, last)}


@router.post("/nodes/{node}/maintenance")
async def enter(body: EnterBody, response: Response, conn_id: int, node: str = Path(pattern=NODE), db: Session = Depends(get_db),
                factory: Factory = Depends(get_client_factory), user: AdminUser = Depends(current_user)):
    """`dry_run` : ce qui partirait, où, et ce qui resterait. Sinon, ouvre la maintenance et lance les migrations (202)."""
    with _Guard(db, user, conn_id, "enter", f"node/{node}") as guard:
        _get_or_404(db, conn_id)
        _not_during_cluster_update(db, conn_id)
        if body.dry_run:
            return await maintenance.build_plan(db, factory, conn_id, node, with_local_disks=body.with_local_disks, target=body.target)
        guard.confirmed(body.confirm, body.type_name, node)
        run = await maintenance.start_drain(db, factory, conn_id, node, user.username, with_local_disks=body.with_local_disks, target=body.target,
                                            accept_running=body.accept_running, accept_remaining=body.accept_remaining,
                                            accept_rules=body.accept_rules)
    response.status_code = 202
    return maintenance.shape_run(db, run)


@router.post("/maintenance/{run_id}/stop")
async def stop(conn_id: int, run_id: int, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Arrêt immédiat : plus rien n'est lancé, la migration en cours est annulée."""
    with _Guard(db, user, conn_id, "stop", f"maintenance/{run_id}"):
        run = maintenance.request_stop(db, maintenance.get_run(db, conn_id, run_id), user.username)
    return maintenance.shape_run(db, run)


@router.post("/maintenance/{run_id}/resume", status_code=202)
async def resume(body: ResumeBody, conn_id: int, run_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory),
                 user: AdminUser = Depends(current_user)):
    with _Guard(db, user, conn_id, "resume", f"maintenance/{run_id}") as guard:
        run = maintenance.get_run(db, conn_id, run_id)
        guard.confirmed(body.confirm)
        _not_during_cluster_update(db, conn_id)
        run = await maintenance.resume(db, factory, run, user.username, accept_running=body.accept_running, accept_remaining=body.accept_remaining,
                                       accept_rules=body.accept_rules)
    return maintenance.shape_run(db, run)


@router.post("/maintenance/{run_id}/restore")
async def restore(body: ExitBody, response: Response, conn_id: int, run_id: int, db: Session = Depends(get_db),
                  factory: Factory = Depends(get_client_factory), user: AdminUser = Depends(current_user)):
    """Sortie de maintenance : `dry_run` pour l'aperçu, sinon chaque machine retourne sur son nœud d'origine (202)."""
    with _Guard(db, user, conn_id, "exit", f"maintenance/{run_id}") as guard:
        run = maintenance.get_run(db, conn_id, run_id)
        _not_during_cluster_update(db, conn_id)
        if body.dry_run:
            return await maintenance.plan_restore(db, factory, run)
        guard.confirmed(body.confirm, body.type_name, run.node)
        run = await maintenance.start_restore(db, factory, run, user.username, accept_running=body.accept_running, accept_remaining=body.accept_remaining)
    response.status_code = 202
    return maintenance.shape_run(db, run)


@router.post("/maintenance/{run_id}/close")
async def close(body: CloseBody, conn_id: int, run_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory),
                user: AdminUser = Depends(current_user)):
    """Quitte la maintenance sans remettre les machines."""
    with _Guard(db, user, conn_id, "close", f"maintenance/{run_id}") as guard:
        run = maintenance.get_run(db, conn_id, run_id)
        guard.confirmed(body.confirm, body.type_name, run.node)
        _not_during_cluster_update(db, conn_id)
        run = maintenance.close_run(db, run, user.username)
    await maintenance.release(db, factory, run, user.username)
    return maintenance.shape_run(db, run)
