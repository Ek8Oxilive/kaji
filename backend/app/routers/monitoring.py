"""Supervision par un outil externe (Zabbix, #639) : la route que Zabbix lit, et ses jetons (administrateurs).

`GET /api/monitoring/status` n'accepte QUE le jeton de supervision (`Authorization: Bearer …`), pas une session ; ce jeton n'ouvre aucune autre route. Sans aucun jeton créé, la route
est donc fermée : même réponse 401 que pour un mauvais jeton. Le jeton n'est affiché qu'à sa création, jamais journalisé ; seule son empreinte est en base.
"""
import unicodedata
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, Field, StrictBool, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit, monitoring
from ..config import get_settings
from ..db import get_db
from ..deps import Factory, get_base_client_factory, service_factory
from ..models import AdminUser, MonitoringToken
from ..monitoringspec import iso
from ..security import client_ip
from .auth import current_user

router = APIRouter(prefix="/api/monitoring", tags=["monitoring"])
MAX_TOKENS = 5
READS = monitoring.Rate(30)                                    # par jeton et par minute
FAILURES = monitoring.Rate(20)                                 # par adresse et par minute
USED_EVERY = timedelta(minutes=1)
ACTOR = "supervision"


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def monitoring_token(request: Request, db: Session = Depends(get_db)) -> int:
    """Identifiant du jeton valide. Le bon jeton est reconnu AVANT de compter les échecs : un tiers derrière la même adresse ne peut pas couper Zabbix en se trompant exprès."""
    row = monitoring.find_token(db, request.headers.get("authorization"))
    if row is None:
        ip = client_ip(request, get_settings().kaji_trust_proxy)
        if not FAILURES.allow(ip):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Trop de tentatives, réessaie plus tard", headers={"Retry-After": "60"})
        if request.headers.get("authorization"):
            audit.record_refusal(db, username=ACTOR, action="monitoring-refused", target="jeton de supervision", detail=f"jeton refusé depuis {ip}"[:200])
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Jeton de supervision absent ou invalide", headers={"WWW-Authenticate": "Bearer"})
    if not READS.allow(str(row.id)):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Trop de lectures : 30 par minute au plus", headers={"Retry-After": "60"})
    now = datetime.now(timezone.utc)
    if row.last_used_at is None or now - _aware(row.last_used_at) >= USED_EVERY:
        row.last_used_at = now
        db.commit()
    return row.id


@router.get("/status")
async def monitoring_status(backup_days: int = Query(default=7, ge=1, le=365, description="Une machine sans sauvegarde depuis plus de tant de jours est comptée"),
                            _token: int = Depends(monitoring_token), db: Session = Depends(get_db), base: Factory = Depends(get_base_client_factory)):
    return await monitoring.report(db, service_factory(base), backup_days)


class TokenBody(BaseModel):
    name: str = Field(min_length=3, max_length=64)

    @field_validator("name")
    @classmethod
    def _printable(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 3 or any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in v):
            raise ValueError("Nom invalide (3 à 64 caractères, sans caractère de contrôle)")
        return v


def _out(t: MonitoringToken) -> dict:
    return {"id": t.id, "name": t.name, "created_by": t.created_by, "created_at": iso(t.created_at), "last_used_at": iso(t.last_used_at)}


@router.get("/tokens")
def list_tokens(db: Session = Depends(get_db), _u: AdminUser = Depends(current_user)):
    return {"max": MAX_TOKENS, "tokens": [_out(t) for t in db.scalars(select(MonitoringToken).order_by(MonitoringToken.id))]}


@router.post("/tokens", status_code=status.HTTP_201_CREATED)
def create_token(body: TokenBody, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Crée un jeton. `token` n'est renvoyé que par CETTE réponse."""
    def refuse(msg: str):
        audit.record(db, username=user.username, connection_id=None, action="monitoring-token-create", target=body.name, status="error", detail=msg)
        raise HTTPException(status.HTTP_409_CONFLICT, msg)
    if (db.scalar(select(func.count()).select_from(MonitoringToken)) or 0) >= MAX_TOKENS:
        refuse("5 jetons de supervision au plus : révoque celui qui ne sert plus")
    if db.scalar(select(MonitoringToken.id).where(MonitoringToken.name == body.name)) is not None:
        refuse("Un jeton de supervision porte déjà ce nom")
    secret = monitoring.new_token()
    row = MonitoringToken(name=body.name, token_hash=monitoring.digest(secret), created_by=user.username)
    db.add(row)
    db.commit()
    audit.record(db, username=user.username, connection_id=None, action="monitoring-token-create", target=row.name, status="started", detail=f"#{row.id} défini, lecture seule de la supervision")
    return {**_out(row), "token": secret}


@router.delete("/tokens/{token_id}")
def revoke_token(token_id: int = Path(ge=1), confirm: StrictBool = Query(default=False), db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    row = db.get(MonitoringToken, token_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Jeton de supervision inconnu")
    name = row.name
    if not confirm:
        msg = "Révocation : renvoie la requête avec confirm=true (Zabbix ne pourra plus lire Kaji avec ce jeton)"
        audit.record(db, username=user.username, connection_id=None, action="monitoring-token-revoke", target=name, status="error", detail=msg)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, msg)
    db.delete(row)
    db.commit()
    audit.record(db, username=user.username, connection_id=None, action="monitoring-token-revoke", target=name, status="started", detail=f"#{token_id} révoqué")
    return {"revoked": token_id}
