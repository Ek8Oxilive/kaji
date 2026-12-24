"""Mise à jour du cluster nœud par nœud (`app/clusterupdate.py`) : vérifications préalables, lancement, reprise, arrêt. Écritures réservées aux administrateurs."""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import audit, clusterupdate as cu
from ..db import get_db
from ..deps import get_client_factory
from ..models import AdminUser, ClusterUpdate
from .auth import current_user
from .cluster import Factory
from .connections import _get_or_404

router = APIRouter(prefix="/api/connections/{conn_id}/cluster-update", tags=["cluster-update"], dependencies=[Depends(current_user)])

ACCEPTABLE = ("backups", "quorum_loss", "kaji_outside")


class StartBody(BaseModel):
    nodes: list[str] = Field(min_length=1, max_length=64)
    accept: list[str] = Field(default_factory=list, max_length=8)
    backup_days: int = Field(default=cu.BACKUP_DAYS, ge=1, le=365)
    confirm: bool = False
    type_name: str | None = Field(default=None, max_length=100, description="Nom exact de la connexion, retapé")


class ConfirmBody(BaseModel):
    confirm: bool = False


def _shape(run: ClusterUpdate | None) -> dict | None:
    if run is None or run.closed:
        return None
    keep = ("node", "witness", "step", "packages")
    return {"id": run.id, "status": run.status, "wait": run.wait, "error_code": run.error_code, "error_detail": run.error_detail,
            "current": run.current, "created_by": run.created_by, "created_at": run.created_at.isoformat(),
            "nodes": [{**{k: n.get(k) for k in keep}, "rebooted": bool(n.get("reboot_at"))} for n in cu.nodes_of(run)]}


def _refuse(db, user, conn_id: int, code: int, msg: str, detail: str | None = None):
    audit.record(db, username=user.username, connection_id=conn_id, action="cluster-update", target="cluster", status="error", detail=detail or msg)
    raise HTTPException(code, msg)


def _run(db: Session, conn_id: int, run_id: int) -> ClusterUpdate:
    run = cu.latest(db, conn_id)
    if run is None or run.id != run_id or run.closed:
        raise HTTPException(404, "Mise à jour introuvable")
    return run


@router.get("")
async def current(conn_id: int, db: Session = Depends(get_db)):
    _get_or_404(db, conn_id)
    return {"run": _shape(cu.latest(db, conn_id))}


@router.get("/checks")
async def checks(conn_id: int, backup_days: int = Query(default=cu.BACKUP_DAYS, ge=1, le=365), db: Session = Depends(get_db),
                 factory: Factory = Depends(get_client_factory)):
    """Vérifications préalables, lecture seule."""
    try:
        return await cu.preflight(db, factory, conn_id, backup_days=backup_days)
    except cu.Halt as e:
        raise HTTPException(502, "État du cluster illisible : action refusée par précaution") from e


@router.post("", status_code=202)
async def start(body: StartBody, conn_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory),
                user: AdminUser = Depends(current_user)):
    conn = _get_or_404(db, conn_id)
    if not body.confirm or body.type_name != conn.name:
        _refuse(db, user, conn_id, 400, "Confirme la mise à jour et retape le nom exact de la connexion")
    if cu.is_open(cu.latest(db, conn_id)):
        _refuse(db, user, conn_id, 409, "Une mise à jour du cluster est déjà ouverte : reprends-la ou abandonne-la")
    try:
        plan = await cu.preflight(db, factory, conn_id, backup_days=body.backup_days)
    except cu.Halt:
        _refuse(db, user, conn_id, 502, "État du cluster illisible : action refusée par précaution")
    refused = cu.blocking(plan, {a for a in body.accept if a in ACCEPTABLE})
    if refused:
        _refuse(db, user, conn_id, 409, "Des vérifications préalables bloquent la mise à jour : relis-les",
                "vérifications bloquantes : " + ", ".join(sorted({c["code"] for c in refused})))
    by_name = {n["node"]: n for n in plan["nodes"]}
    if any(n not in by_name for n in body.nodes):
        _refuse(db, user, conn_id, 404, "Nœud inconnu du cluster")
    if cu.is_open(cu.latest(db, conn_id)):                     # un autre onglet a lancé pendant les vérifications
        _refuse(db, user, conn_id, 409, "Une mise à jour du cluster est déjà ouverte : reprends-la ou abandonne-la")
    run = cu.create(db, conn_id, user.username, [by_name[n] for n in dict.fromkeys(body.nodes)])
    accepted = ", ".join(sorted(set(body.accept) & set(ACCEPTABLE))) or "rien"
    audit.record(db, username=user.username, connection_id=conn_id, action="cluster-update", target="cluster", status="started",
                 detail=f"#{run.id} : {', '.join(n['node'] for n in cu.nodes_of(run))} ; risques acceptés : {accepted}")
    cu.start(db, factory, run, user.username)
    return {"run": _shape(run)}


@router.post("/{run_id}/continue", status_code=202)
async def resume(body: ConfirmBody, conn_id: int, run_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory),
                 user: AdminUser = Depends(current_user)):
    """Après la mise à jour faite dans le terminal (`upgrade`), après avoir déplacé Kaji (`kaji`), ou pour reprendre après un arrêt ou une erreur."""
    run = _run(db, conn_id, run_id)
    if not body.confirm:
        _refuse(db, user, conn_id, 400, "Confirmation requise")
    if run.status == "running" or run.status == "ok":
        _refuse(db, user, conn_id, 409, "Cette mise à jour n'attend rien")
    if run.status == "waiting" and run.wait == "upgrade":
        nodes = cu.nodes_of(run)
        nodes[run.current]["step"] = "verify"
        cu.save(db, run, nodes)
    audit.record(db, username=user.username, connection_id=conn_id, action="cluster-update", target="cluster", status="started",
                 detail=f"#{run.id} reprise")
    cu.start(db, factory, run, user.username)
    return {"run": _shape(run)}


@router.post("/{run_id}/stop")
async def stop(conn_id: int, run_id: int, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Arrêt immédiat, sans confirmation : Kaji n'envoie plus rien à Proxmox."""
    run = _run(db, conn_id, run_id)
    if run.status == "ok":
        _refuse(db, user, conn_id, 409, "Cette mise à jour est terminée")
    cu.request_stop(db, run, user.username)
    audit.record(db, username=user.username, connection_id=conn_id, action="cluster-update-stop", target="cluster", status="started",
                 detail=f"#{run.id} arrêtée par l'utilisateur")
    return {"run": _shape(run)}


@router.post("/{run_id}/close")
async def close(body: ConfirmBody, conn_id: int, run_id: int, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Abandonne (ou range) une mise à jour qui ne tourne pas. Rien n'est écrit chez Proxmox."""
    run = _run(db, conn_id, run_id)
    if not body.confirm:
        _refuse(db, user, conn_id, 400, "Confirmation requise")
    if run.status == "running":
        _refuse(db, user, conn_id, 409, "Arrête d'abord la mise à jour")
    run.closed = True
    db.commit()
    audit.record(db, username=user.username, connection_id=conn_id, action="cluster-update", target="cluster", status="started",
                 detail=f"#{run.id} fermée")
    return {"run": None}
