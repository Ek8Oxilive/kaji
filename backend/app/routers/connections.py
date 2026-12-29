import logging
import re
import unicodedata
from collections.abc import Callable

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import addresses, audit, roles, scope
from ..config import get_settings
from ..crypto import SecretUnreadable, decrypt, encrypt
from ..db import get_db
from ..deps import get_client_factory
from ..models import AdminUser, ClusterUpdate, Connection, HealthReport, HaRuleSuspension, MaintenanceItem, MaintenanceRun, RestoreTest, RestoreTestSchedule, ServiceToken, UserToken, WitnessNode
from ..proxmox import ProxmoxClient
from .auth import current_user

log = logging.getLogger("kaji.connections")

router = APIRouter(prefix="/api/connections", tags=["connections"], dependencies=[Depends(current_user)])

_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.\-]*[A-Za-z0-9])?$|^[0-9A-Fa-f:]+$")


class ConnectionBase(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    host: str = Field(min_length=1, max_length=255, description="IP ou nom d'hôte, sans https:// ni chemin")
    port: int = Field(default=8006, ge=1, le=65535)
    user: str = Field(min_length=3, max_length=100, description="ex. kaji@pve")
    token_id: str = Field(min_length=1, max_length=100)
    verify_ssl: bool = False

    @field_validator("name")
    @classmethod
    def _valid_name(cls, v: str) -> str:
        if any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in v):
            raise ValueError("Le nom ne peut pas contenir de caractère de contrôle ni de sens d'écriture")
        return v

    @field_validator("host")
    @classmethod
    def _valid_host(cls, v: str) -> str:
        v = v.strip()
        if not _HOST.fullmatch(v):
            raise ValueError("Hôte invalide : indique seulement une IP ou un nom d'hôte")
        return v

    @field_validator("user")
    @classmethod
    def _valid_user(cls, v: str) -> str:
        if "@" not in v or "!" in v:
            raise ValueError("Utilisateur au format user@realm (sans le token)")
        return v


class ConnectionCreate(ConnectionBase):
    token_secret: str = Field(min_length=1, max_length=200)


class ConnectionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    user: str | None = None
    token_id: str | None = None
    token_secret: str | None = Field(default=None, min_length=1, max_length=200)
    verify_ssl: bool | None = None


class ConnectionOut(BaseModel):
    """Jamais de token dans les réponses."""

    model_config = {"from_attributes": True}
    id: int
    name: str
    host: str
    port: int
    user: str
    token_id: str
    verify_ssl: bool
    tls_pinned: bool = False                  # certificat de Proxmox épinglé (`app/tlspin.py`)
    tls_fingerprint: str | None = None        # son empreinte SHA-256 (publique)


Factory = Callable[..., ProxmoxClient]


async def probe(factory: Factory, **params) -> dict:
    client = factory(**params)
    try:
        v = await client.get("/version")
        return {"ok": True, "version": v.get("version"), "release": v.get("release")}
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        msg = "Utilisateur ou token refusé" if code == 401 else f"Proxmox a répondu {code}"
        return {"ok": False, "error": msg}
    except httpx.TimeoutException:
        return {"ok": False, "error": "Délai dépassé : hôte injoignable ?"}
    except httpx.ConnectError as e:
        hint = " (certificat auto-signé ? désactive la vérification SSL)" if "CERTIFICATE" in str(e).upper() else ""
        return {"ok": False, "error": f"Connexion impossible{hint}"}
    except (httpx.HTTPError, KeyError, ValueError):
        return {"ok": False, "error": "Réponse inattendue du serveur"}
    finally:
        await client.aclose()


UNREADABLE_DETAIL = "Le jeton de cette connexion est illisible avec la clé actuelle (KAJI_SECRET_KEY a changé ?) : ressaisis son secret dans la page « Connexions » (docs/runbook.md)."


def _params(c: Connection) -> dict:
    try:
        secret = decrypt(get_settings().kaji_secret_key, c.token_secret_enc)
    except SecretUnreadable:
        # `HTTPException` et pas `ValueError` : la page l'affiche, et le planificateur la note sur SA planification au lieu d'interrompre les suivantes.
        log.warning("connexion %s : jeton illisible avec la clé actuelle", c.id)
        raise HTTPException(status.HTTP_409_CONFLICT, UNREADABLE_DETAIL)
    return dict(host=c.host, port=c.port, user=c.user, token_id=c.token_id, token_secret=secret,
                verify_ssl=c.verify_ssl, pinned_cert=c.tls_cert_pem or None, **addresses.client_kwargs(c))


def _get_or_404(db: Session, conn_id: int) -> Connection:
    c = db.get(Connection, conn_id)
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Connexion introuvable")
    return c


class ConnectionLimited(BaseModel):
    """Ce que voit un compte qui n'est pas administrateur : de quoi choisir une connexion, jamais l'hôte, le compte ni le nom du jeton Proxmox (pentest #450, F7)."""
    id: int
    name: str


def _view(user: AdminUser, c: Connection):
    return c if roles.normalize(user.role) == "admin" else {"id": c.id, "name": c.name}


@router.get("", response_model=list[ConnectionOut | ConnectionLimited])
def list_connections(db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    limits = scope.scope_of(db, user.id) if roles.normalize(user.role) != "admin" else None
    return [_view(user, c) for c in scope.filter_connections(limits, list(db.scalars(select(Connection).order_by(Connection.name)).all()))]


@router.post("", response_model=ConnectionOut, status_code=status.HTTP_201_CREATED)
def create_connection(body: ConnectionCreate, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    data = body.model_dump(exclude={"token_secret"})
    c = Connection(**data, token_secret_enc=encrypt(get_settings().kaji_secret_key, body.token_secret))
    db.add(c)
    try:
        db.flush()
        addresses.drop(db, c.id)               # SQLite réutilise les identifiants : jamais les adresses d'une connexion disparue
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Ce nom de connexion existe déjà")
    audit.record(db, username=user.username, connection_id=c.id, action="connection-create", target=c.name, status="started", detail="jeton défini")
    return c


@router.post("/test")
async def test_unsaved(body: ConnectionCreate, factory: Factory = Depends(get_client_factory)):
    """Teste des identifiants avant de les enregistrer."""
    return await probe(factory, **body.model_dump(exclude={"name"}))


@router.get("/{conn_id}", response_model=ConnectionOut | ConnectionLimited)
def get_connection(conn_id: int, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    return _view(user, _get_or_404(db, conn_id))


@router.patch("/{conn_id}", response_model=ConnectionOut)
def update_connection(conn_id: int, body: ConnectionUpdate, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    c = _get_or_404(db, conn_id)
    changes = body.model_dump(exclude_unset=True)
    if any(k in changes and changes[k] != getattr(c, k) for k in ("host", "port", "user", "token_id")) and not changes.get("token_secret"):
        # Revue #449 (M3) : le jeton enregistré ne doit jamais partir vers un autre serveur sans que le secret soit ressaisi dans la même requête.
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Changer l'hôte, le port, le compte ou l'identifiant du jeton exige de saisir de nouveau le secret du jeton")
    changed = sorted(k for k in changes if k != "token_secret") + (["token_secret (défini)"] if "token_secret" in changes else [])
    if "token_secret" in changes:
        c.token_secret_enc = encrypt(get_settings().kaji_secret_key, changes.pop("token_secret"))
    try:
        merged = ConnectionBase(**{**ConnectionOut.model_validate(c).model_dump(exclude={"id", "tls_pinned", "tls_fingerprint"}), **changes})
    except ValidationError as e:                                  # `{"host": ""}` : le modèle fusionné refuse, c'était un 500 (pentest #450, F2)
        raise RequestValidationError([{**x, "loc": ("body", *x["loc"])} for x in e.errors(include_url=False, include_context=False, include_input=False)]) from None
    if merged.host != c.host or merged.port != c.port:          # autre serveur
        c.tls_cert_pem = None                 # le certificat épinglé ne vaut plus rien, il faut l'épingler de nouveau
        # #451 : les jetons personnels et le jeton de service ne doivent pas partir vers le nouveau serveur (l'administrateur ne connaît pas leurs secrets) : ils sont retirés.
        dropped = sum(db.execute(delete(model).where(model.conn_id == c.id)).rowcount for model in (UserToken, ServiceToken))
        if dropped:
            changed.append(f"{dropped} jeton(s) personnel(s) ou de service retiré(s)")
        dropped = addresses.drop(db, c.id)     # les adresses de secours appartenaient à l'ancien cluster
        if dropped:
            changed.append(f"{dropped} adresse(s) de secours retirée(s)")
    for k, v in merged.model_dump().items():
        setattr(c, k, v)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Ce nom de connexion existe déjà")
    audit.record(db, username=user.username, connection_id=c.id, action="connection-update", target=c.name, status="started", detail=", ".join(changed))
    return c


@router.delete("/{conn_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_connection(conn_id: int, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    c = _get_or_404(db, conn_id)
    name = c.name
    if db.scalars(select(RestoreTest.id).where(RestoreTest.connection_id == conn_id, (RestoreTest.status == "running") | (RestoreTest.cleanup == "left"))).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "Un essai de restauration est en cours ou sa copie est encore sur ce cluster : termine le nettoyage d'abord (Sauvegardes › Essais)")
    db.delete(c)
    addresses.drop(db, conn_id)
    db.execute(delete(UserToken).where(UserToken.conn_id == conn_id))          # les jetons personnels de cette connexion n'ont plus d'objet
    db.execute(delete(ServiceToken).where(ServiceToken.conn_id == conn_id))    # ni son jeton de service
    db.execute(delete(HealthReport).where(HealthReport.conn_id == conn_id))    # ni son rapport de santé (secrets d'envoi compris)
    db.execute(delete(WitnessNode).where(WitnessNode.connection_id == conn_id))  # ni ses nœuds témoins
    db.execute(delete(ClusterUpdate).where(ClusterUpdate.connection_id == conn_id))  # ni sa mise à jour en cours (la tâche s'arrête à sa prochaine lecture)
    db.execute(delete(MaintenanceItem).where(MaintenanceItem.run_id.in_(select(MaintenanceRun.id).where(MaintenanceRun.connection_id == conn_id))))
    db.execute(delete(MaintenanceRun).where(MaintenanceRun.connection_id == conn_id))     # ni ses maintenances (l'identifiant de connexion peut être réutilisé)
    db.execute(delete(HaRuleSuspension).where(HaRuleSuspension.connection_id == conn_id))  # ni les règles HA qu'il avait mises de côté
    db.execute(delete(RestoreTest).where(RestoreTest.connection_id == conn_id))           # ni ses essais de restauration et leur planification
    db.execute(delete(RestoreTestSchedule).where(RestoreTestSchedule.connection_id == conn_id))
    db.commit()
    audit.record(db, username=user.username, connection_id=None, action="connection-delete", target=name, status="started", detail=f"#{conn_id}")


@router.post("/{conn_id}/test")
async def test_saved(conn_id: int, db: Session = Depends(get_db),
                     factory: Factory = Depends(get_client_factory)):
    """Teste l'adresse PRINCIPALE seule (chaque adresse de secours a son propre essai : `connection_addresses`)."""
    params = _params(_get_or_404(db, conn_id))
    params.pop("failover", None)
    return await probe(factory, **params)
