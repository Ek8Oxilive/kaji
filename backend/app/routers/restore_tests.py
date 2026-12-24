"""Test de restauration (#637) : essais à la main, arrêt, nettoyage, historique et planification. L'exécution est dans `app/restoretest.py`.

Lecture : tout compte non restreint. Écriture : administrateurs (`app/roles.py`). Un essai utilise l'identité Proxmox de qui le lance ; un essai PLANIFIÉ celle des tâches de fond
(jeton de service s'il existe, sinon jeton partagé) : son aperçu et son enregistrement vérifient les droits avec CETTE identité, et Kaji n'en ajoute aucun.
"""
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from pydantic import BaseModel, Field, StrictBool, StrictInt, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit, pveidentity, restoretest
from .. import restoretestspec as spec
from ..db import get_db
from ..deps import get_base_client_factory, get_client_factory, service_factory
from ..models import AdminUser, RestoreTest, RestoreTestSchedule
from ..schedulespec import HHMM, days_to_text, next_run, parse_days, text_to_days, valid_timezone
from ..vmspec import STORAGE
from .actions import NODE
from .auth import current_user
from .cluster import Factory
from .connections import _get_or_404

router = APIRouter(prefix="/api/connections/{conn_id}/restore-tests", tags=["restore-tests"], dependencies=[Depends(current_user)])
HISTORY = 200
NEED_CONFIRM = "Confirmation requise : une copie temporaire de la machine va être créée, démarrée sans réseau, puis supprimée"


class TestBody(BaseModel):
    vmid: StrictInt = Field(ge=100, le=999999999, description="Machine dont on teste la sauvegarde")
    node: str = Field(max_length=63, pattern=NODE)
    storage: str = Field(max_length=64, description="Stockage de destination des disques de la copie")
    hold_seconds: StrictInt = Field(default=spec.HOLD_DEFAULT, ge=spec.HOLD_MIN, le=spec.HOLD_MAX)
    dry_run: StrictBool = False
    confirm: StrictBool = False

    @field_validator("storage")
    @classmethod
    def _storage(cls, v):
        if not STORAGE.fullmatch(v):
            raise ValueError("Nom de stockage invalide")
        return v


class StartBody(TestBody):
    volid: str | None = Field(default=None, max_length=300, description="Absent : la dernière sauvegarde")

    @field_validator("volid")
    @classmethod
    def _volid(cls, v):
        if v is not None and spec.parse_backup(v) is None:
            raise ValueError("Sauvegarde de VM invalide")
        return v


class ScheduleBody(TestBody):
    days: list[Annotated[StrictInt, Field(ge=0, le=6)]] = Field(min_length=1, max_length=7)
    time: str = Field(pattern=HHMM.pattern)
    timezone: str = Field(default="Europe/Paris", max_length=64)
    enabled: StrictBool = True


class ConfirmBody(BaseModel):
    confirm: StrictBool = False


class _Guard:
    """Audite tout refus."""

    def __init__(self, db, user, conn_id, action, target):
        self.db, self.kw = db, {"username": user.username, "connection_id": conn_id, "action": f"restore-test-{action}", "target": target}

    def __enter__(self):
        return self

    def __exit__(self, kind, exc, tb):
        if isinstance(exc, HTTPException):
            audit.record(self.db, status="error", detail=str(exc.detail), **self.kw)
        return False

    def confirmed(self, confirm: bool) -> None:
        if not confirm:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, NEED_CONFIRM)


def _schedule(s: RestoreTestSchedule) -> dict:
    try:
        upcoming = next_run(text_to_days(s.days), s.time, s.timezone, datetime.now(timezone.utc)) if s.enabled else None
    except Exception:
        upcoming = None
    return {"id": s.id, "vmid": s.vmid, "node": s.node, "storage": s.storage, "hold_seconds": s.hold_seconds, "days": text_to_days(s.days), "time": s.time, "timezone": s.timezone,
            "enabled": bool(s.enabled), "created_by": s.created_by, "next_run": upcoming.isoformat() if upcoming else None}


@router.get("")
async def state(conn_id: int, db: Session = Depends(get_db)):
    """Essai en cours, copies restées sur le cluster, historique (du plus récent au plus ancien) et planification."""
    _get_or_404(db, conn_id)
    rows = db.scalars(select(RestoreTest).where(RestoreTest.connection_id == conn_id).order_by(RestoreTest.id.desc()).limit(HISTORY)).all()
    running = restoretest.current(db, conn_id)
    schedules = db.scalars(select(RestoreTestSchedule).where(RestoreTestSchedule.connection_id == conn_id).order_by(RestoreTestSchedule.id)).all()
    return {"running": running and restoretest.shape(running), "leftovers": [restoretest.shape(r) for r in restoretest.leftovers(db, conn_id)],
            "items": [restoretest.shape(r) for r in rows], "schedules": [_schedule(s) for s in schedules]}


@router.post("")
async def start(body: StartBody, response: Response, conn_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory), user: AdminUser = Depends(current_user)):
    """`dry_run` : tous les contrôles, sans rien écrire. Sinon (avec `confirm`) lance l'essai (202)."""
    _get_or_404(db, conn_id)
    what = {"vmid": body.vmid, "node": body.node, "storage": body.storage, "volid": body.volid, "hold": body.hold_seconds}
    if body.dry_run:
        return await restoretest.build_plan(db, factory, conn_id, **what)
    with _Guard(db, user, conn_id, "start", f"qemu/{body.vmid} (sauvegarde)") as guard:
        guard.confirmed(body.confirm)
        run = await restoretest.start(db, factory, conn_id, user.username, **what)
    response.status_code = status.HTTP_202_ACCEPTED
    return restoretest.shape(run)


async def _checked(db: Session, base: Factory, conn_id: int, body: ScheduleBody) -> dict:
    """Aperçu avec l'identité des TÂCHES DE FOND, celle qui servira à l'heure dite. `can_schedule` : seuls des empêchements passagers (ou aucun) s'opposent à l'essai."""
    with pveidentity.scope():
        plan = await restoretest.build_plan(db, service_factory(base), conn_id, vmid=body.vmid, node=body.node, storage=body.storage, hold=body.hold_seconds)
    return {**plan, "can_schedule": all(r["reason"] in restoretest.TRANSIENT for r in plan["reasons"])}


async def _save(db: Session, base: Factory, conn_id: int, body: ScheduleBody, guard: _Guard) -> dict:
    guard.confirmed(body.confirm)
    days = parse_days(list(body.days))
    if days is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Jours invalides (0 = lundi à 6 = dimanche, sans doublon)")
    if not valid_timezone(body.timezone):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Fuseau horaire inconnu (ex. Europe/Paris, UTC)")
    if body.enabled:                                          # désactiver reste toujours possible
        plan = await _checked(db, base, conn_id, body)
        lasting = next((r for r in plan["reasons"] if r["reason"] not in restoretest.TRANSIENT), None)
        if lasting:
            raise HTTPException(status.HTTP_409_CONFLICT, lasting["reason"])
    return {"vmid": body.vmid, "node": body.node, "storage": body.storage, "hold_seconds": body.hold_seconds, "days": days_to_text(days), "time": body.time, "timezone": body.timezone,
            "enabled": body.enabled}


def _log(db: Session, user: AdminUser, conn_id: int, action: str, s: RestoreTestSchedule) -> None:
    audit.record(db, username=user.username, connection_id=conn_id, action=f"restore-test-{action}", target=f"qemu/{s.vmid} (sauvegarde)", status="started",
                 detail=f"#{s.id} sur {s.node}/{s.storage}, {s.time} jours {s.days} {s.timezone}{'' if s.enabled else ' (désactivé)'}")


@router.post("/schedules")
async def create_schedule(body: ScheduleBody, response: Response, conn_id: int, db: Session = Depends(get_db), base: Factory = Depends(get_base_client_factory),
                          user: AdminUser = Depends(current_user)):
    _get_or_404(db, conn_id)
    if body.dry_run:
        return await _checked(db, base, conn_id, body)
    with _Guard(db, user, conn_id, "schedule-create", f"qemu/{body.vmid} (sauvegarde)") as guard:
        if (db.scalar(select(func.count()).select_from(RestoreTestSchedule).where(RestoreTestSchedule.connection_id == conn_id)) or 0) >= spec.MAX_SCHEDULES:
            raise HTTPException(status.HTTP_409_CONFLICT, "Trop d'essais planifiés sur cette connexion")
        s = RestoreTestSchedule(connection_id=conn_id, created_by=user.username, **await _save(db, base, conn_id, body, guard))
    db.add(s)
    db.commit()
    _log(db, user, conn_id, "schedule-create", s)
    response.status_code = status.HTTP_201_CREATED
    return _schedule(s)


def _get_schedule(db: Session, conn_id: int, sid: int) -> RestoreTestSchedule:
    s = db.get(RestoreTestSchedule, sid)
    if s is None or s.connection_id != conn_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Planification inconnue")
    return s


@router.put("/schedules/{sid}")
async def update_schedule(body: ScheduleBody, conn_id: int, sid: int = Path(ge=1), db: Session = Depends(get_db), base: Factory = Depends(get_base_client_factory),
                          user: AdminUser = Depends(current_user)):
    s = _get_schedule(db, conn_id, sid)
    if body.dry_run:
        return await _checked(db, base, conn_id, body)
    with _Guard(db, user, conn_id, "schedule-update", f"qemu/{body.vmid} (sauvegarde)") as guard:
        for key, value in (await _save(db, base, conn_id, body, guard)).items():
            setattr(s, key, value)
    s.last_key = None
    db.commit()
    _log(db, user, conn_id, "schedule-update", s)
    return _schedule(s)


@router.delete("/schedules/{sid}")
def delete_schedule(conn_id: int, sid: int = Path(ge=1), confirm: StrictBool = Query(default=False), db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    s = _get_schedule(db, conn_id, sid)
    if not confirm:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Suppression : renvoie la requête avec confirm=true")
    _log(db, user, conn_id, "schedule-delete", s)
    db.delete(s)
    db.commit()
    return {"deleted": sid}


@router.post("/{run_id}/stop")
async def stop(conn_id: int, run_id: int = Path(ge=1), db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Arrête l'essai à l'étape suivante, puis supprime la copie. Une restauration en cours va d'abord à son terme."""
    with _Guard(db, user, conn_id, "cancel", f"essai/{run_id}"):
        return restoretest.shape(restoretest.request_stop(db, restoretest.get_run(db, conn_id, run_id), user.username))


@router.post("/{run_id}/cleanup", status_code=status.HTTP_202_ACCEPTED)
async def cleanup(body: ConfirmBody, conn_id: int, run_id: int = Path(ge=1), db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory),
                  user: AdminUser = Depends(current_user)):
    """Retente la suppression de la copie, avec les mêmes vérifications (identifiant en base et marque)."""
    with _Guard(db, user, conn_id, "clean", f"essai/{run_id}") as guard:
        run = restoretest.get_run(db, conn_id, run_id)
        if not body.confirm:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Confirmation requise : la copie va être arrêtée et supprimée")
        return restoretest.shape(restoretest.clean_now(db, factory, run, user.username))


@router.post("/{run_id}/dismiss")
async def dismiss(body: ConfirmBody, conn_id: int, run_id: int = Path(ge=1), db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Ne plus signaler une copie laissée (vérifiée à la main). Aucun appel à Proxmox."""
    with _Guard(db, user, conn_id, "dismiss", f"essai/{run_id}"):
        run = restoretest.get_run(db, conn_id, run_id)
        if not body.confirm:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Confirmation requise : Kaji ne signalera plus cette machine et ne la supprimera pas")
        return restoretest.shape(restoretest.dismiss(db, run, user.username))
