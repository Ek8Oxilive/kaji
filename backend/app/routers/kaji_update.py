"""Mise à jour de Kaji : version installée, nouveautés, réglages et demande de mise à jour (`app/selfupdate.py`). **Administrateurs seulement** (`app/roles.py`)."""
import json
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, StrictBool
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, selfupdate
from ..config import get_settings
from ..db import get_db
from ..models import AdminUser, ClusterUpdate, MaintenanceRun, RestoreTest
from .auth import current_user

router = APIRouter(prefix="/api/kaji-update", tags=["kaji-update"], dependencies=[Depends(current_user)])

CHECK_PAUSE = 60
_last_check = float("-inf")
# Opérations menées par Kaji lui-même : le redémarrer les couperait en plein milieu.
BUSY = ((ClusterUpdate, "Une mise à jour du cluster est en cours : attends sa fin avant de mettre Kaji à jour"),
        (MaintenanceRun, "Une mise en maintenance est en cours : attends sa fin avant de mettre Kaji à jour"),
        (RestoreTest, "Un test de restauration est en cours : attends sa fin avant de mettre Kaji à jour"))


class StartBody(BaseModel):
    confirm: StrictBool = False


class SettingsBody(BaseModel):
    check_enabled: StrictBool
    notify: StrictBool


def _view(db: Session) -> dict:
    row = selfupdate.row_of(db)
    version = selfupdate.installed_version()
    fresh = version is not None and row.base_sha == version              # un résultat d'avant la dernière mise à jour ne veut plus rien dire
    checked = selfupdate.aware(row.checked_at)
    return {"version": version, "installed": selfupdate.service_installed(), "check_allowed": get_settings().kaji_update_check,
            "check_enabled": bool(row.check_enabled), "notify": bool(row.notify),
            "checked_at": checked.isoformat() if fresh and checked else None, "error": row.error if fresh else None,
            "available": row.ahead if fresh else None, "latest": row.latest if fresh else None,
            "changes": json.loads(row.changes) if fresh else [],
            "request": selfupdate.request_state(), "run": selfupdate.run_state()}


def _log(db: Session, user: AdminUser, action: str, st: str, detail: str | None = None) -> None:
    audit.record(db, username=user.username, connection_id=None, action=action, target="kaji", status=st, detail=detail)


def _refuse(db: Session, user: AdminUser, action: str, msg: str, code: int = status.HTTP_409_CONFLICT):
    _log(db, user, action, "error", msg)
    raise HTTPException(code, msg)


@router.get("")
def read(db: Session = Depends(get_db)):
    """Ne contacte pas GitHub : renvoie le dernier résultat connu."""
    return _view(db)


@router.post("/check")
async def check_now(db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    global _last_check
    action = "kaji-update-check"
    if not get_settings().kaji_update_check:
        _refuse(db, user, action, "La vérification est désactivée sur ce serveur (KAJI_UPDATE_CHECK=false)")
    if selfupdate.installed_version() is None:
        _refuse(db, user, action, "Version installée inconnue : lance la commande kaji-maj une fois")
    if time.monotonic() - _last_check < CHECK_PAUSE:
        _refuse(db, user, action, "Une vérification par minute : attends un peu", status.HTTP_429_TOO_MANY_REQUESTS)
    _last_check = time.monotonic()
    row = await selfupdate.check(db)
    await selfupdate.notify(db, row, datetime.now(timezone.utc))
    _log(db, user, action, "error" if row.error else "started", row.error)
    return _view(db)


@router.put("/settings")
def save(body: SettingsBody, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    row = selfupdate.row_of(db)
    row.check_enabled, row.notify = body.check_enabled, body.notify
    db.commit()
    _log(db, user, "kaji-update-settings", "started",
         f"vérification {'activée' if body.check_enabled else 'désactivée'}, notification {'activée' if body.notify else 'désactivée'}")
    return _view(db)


@router.post("")
def start(body: StartBody, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Dépose la demande de mise à jour. Aucune valeur envoyée par le navigateur n'atteint l'hôte."""
    action = "kaji-update-start"
    if not body.confirm:
        _refuse(db, user, action, "Mise à jour de Kaji : renvoie la requête avec confirm=true", status.HTTP_400_BAD_REQUEST)
    if not selfupdate.service_installed():
        _refuse(db, user, action, "Le service de mise à jour n'est pas installé sur la machine de Kaji (tools/update.sh --install)")
    run = selfupdate.run_state()
    if selfupdate.request_state() == "pending" or (run and run["state"] == "en_cours"):
        _refuse(db, user, action, "Une mise à jour de Kaji est déjà demandée ou en cours")
    for model, message in BUSY:
        if db.scalars(select(model).where(model.status == "running")).first() is not None:
            _refuse(db, user, action, message)
    try:
        selfupdate.deposit()
    except OSError:
        _refuse(db, user, action, "Impossible de déposer la demande de mise à jour (droits du dossier maj/demande)")
    _log(db, user, action, "started", "demande déposée")
    return _view(db)
