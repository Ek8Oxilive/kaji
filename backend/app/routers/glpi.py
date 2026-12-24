"""Réglages de la connexion à GLPI (#640) et test de connexion. **Administrateurs seulement**, lecture comprise (`app/roles.py`). Un seul GLPI pour tout Kaji.

Les jetons sont en ÉCRITURE SEULE : chiffrés en base, jamais renvoyés (`has_app_token`, `has_user_token`), jamais journalisés. Changer l'adresse exige de les ressaisir : ils ne partent
jamais ailleurs que là où ils ont été saisis. Le test ne fait que des lectures : il ne crée PAS de ticket.
"""
import asyncio
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

from cryptography import x509
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, SecretStr, StrictBool, StrictInt
from sqlalchemy.orm import Session

from .. import audit, glpi
from ..config import get_settings
from ..crypto import encrypt
from ..db import get_db
from ..glpiclient import GlpiError, diagnose
from ..isospec import check_public_literal, check_url
from ..models import AdminUser, GlpiSettings
from .auth import current_user

router = APIRouter(prefix="/api/glpi", tags=["glpi"])
TOKEN = re.compile(r"[\x21-\x7e]{8,200}")
PATH = re.compile(r"(/[A-Za-z0-9._~\-]{1,64}){0,6}")
CERT = re.compile(r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----")
MAX_CERTS = 10
TEST_EVERY = 10
TEST_TIMEOUT = 40
_LAST_TEST: dict[str, float] = {}


class GlpiBody(BaseModel):
    enabled: StrictBool = False
    url: str = Field(default="", max_length=300)
    app_token: SecretStr | None = Field(default=None, max_length=200)               # écriture seule
    clear_app_token: StrictBool = False
    user_token: SecretStr | None = Field(default=None, max_length=200)              # écriture seule
    entity_id: StrictInt | None = Field(default=None, ge=0, le=2_000_000_000)
    category_id: StrictInt | None = Field(default=None, ge=1, le=2_000_000_000)
    ca_pem: str = Field(default="", max_length=60_000)
    kaji_url: str = Field(default="", max_length=300)
    max_per_hour: StrictInt = Field(default=10, ge=1, le=100)


def _clean_url(url: str, *, https_only: bool, public_only: bool) -> str:
    """Racine sans barre finale ni `/apirest.php` ; lève `ValueError`."""
    url = url.strip()
    if not url:
        return ""
    (check_public_literal if public_only else check_url)(url)
    u = urlsplit(url)
    if https_only and u.scheme != "https":
        raise ValueError("https obligatoire (les jetons ne partent jamais en clair)")
    path = re.sub(r"/(apirest|index)\.php/?$", "", u.path).rstrip("/")
    if u.query or u.fragment or not PATH.fullmatch(path):
        raise ValueError("saisis seulement l'adresse d'accueil, sans paramètres")
    return f"{u.scheme}://{u.netloc}{path}"


def _clean_pem(text: str) -> str | None:
    """Certificats publics seulement ; tout ce qui n'en est pas un (clé privée collée par erreur) est refusé, pas enregistré."""
    text = text.strip()
    if not text:
        return None
    blocks = CERT.findall(text)
    if not blocks or len(blocks) > MAX_CERTS or CERT.sub("", text).strip():
        raise ValueError("certificats au format PEM attendus, rien d'autre")
    for b in blocks:
        x509.load_pem_x509_certificate(b.encode())
    return "\n".join(blocks) + "\n"


def _out(db: Session, row: GlpiSettings) -> dict:
    return {"enabled": bool(row.enabled), "url": row.url, "has_app_token": bool(row.app_token_enc), "has_user_token": bool(row.user_token_enc), "entity_id": row.entity_id,
            "category_id": row.category_id, "ca_pem": row.ca_pem or "", "kaji_url": row.kaji_url, "max_per_hour": row.max_per_hour,
            "allow_private": get_settings().kaji_webhook_allow_private, "stats": glpi.stats(db, datetime.now(timezone.utc))}


def _defaults() -> GlpiSettings:
    return GlpiSettings(id=1, enabled=False, url="", entity_id=None, category_id=None, ca_pem=None, kaji_url="", max_per_hour=10, updated_by="")


def _log(db, user, action, st, detail=None):
    audit.record(db, username=user.username, connection_id=None, action=action, target="GLPI", status=st, detail=detail)


def _refuse(db, user, action, msg, code=status.HTTP_422_UNPROCESSABLE_CONTENT):
    _log(db, user, action, "error", msg)
    raise HTTPException(code, msg)


def _secret(db, user, value: SecretStr | None) -> str:
    text = value.get_secret_value().strip() if value is not None else ""
    if text and not TOKEN.fullmatch(text):
        _refuse(db, user, "glpi-save", "Jeton invalide (8 à 200 caractères, sans espace)")
    return text


@router.get("")
def read_settings(db: Session = Depends(get_db), _u: AdminUser = Depends(current_user)):
    return _out(db, db.get(GlpiSettings, 1) or _defaults())


@router.put("")
def save_settings(body: GlpiBody, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    action = "glpi-save"
    settings = get_settings()
    app_token, user_token = _secret(db, user, body.app_token), _secret(db, user, body.user_token)
    if app_token and body.clear_app_token:
        _refuse(db, user, action, "Jeton d'application et retrait demandés en même temps")
    try:
        url = _clean_url(body.url, https_only=True, public_only=not settings.kaji_webhook_allow_private)
    except ValueError as e:
        _refuse(db, user, action, f"Adresse de GLPI refusée : {e}")
    try:
        kaji_url = _clean_url(body.kaji_url, https_only=False, public_only=False)
    except ValueError as e:
        _refuse(db, user, action, f"Adresse de Kaji refusée : {e}")
    try:
        ca_pem = _clean_pem(body.ca_pem)
    except ValueError:
        _refuse(db, user, action, "Autorité de certification : colle un ou plusieurs certificats PEM, rien d'autre")
    row = db.get(GlpiSettings, 1)
    new = row is None
    row = row or _defaults()
    if row.url and url != row.url and ((row.user_token_enc and not user_token) or (row.app_token_enc and not app_token and not body.clear_app_token)):
        _refuse(db, user, action, "L'adresse de GLPI change : saisis à nouveau les jetons")
    if body.enabled and not (url and (user_token or row.user_token_enc)):
        _refuse(db, user, action, "Pour activer les tickets : il faut l'adresse de GLPI et le jeton utilisateur")
    was_enabled = bool(row.enabled) and not new
    row.enabled, row.url, row.entity_id, row.category_id, row.ca_pem, row.kaji_url, row.max_per_hour, row.updated_by = (
        body.enabled, url, body.entity_id, body.category_id, ca_pem, kaji_url, body.max_per_hour, user.username)
    if app_token:
        row.app_token_enc = encrypt(settings.kaji_secret_key, app_token)
    elif body.clear_app_token:
        row.app_token_enc = None
    if user_token:
        row.user_token_enc = encrypt(settings.kaji_secret_key, user_token)
    if new:
        db.add(row)
    if row.enabled:
        glpi.rearm(db, datetime.now(timezone.utc))
    elif was_enabled:
        glpi.drop_unsent(db)
    db.commit()
    _log(db, user, action, "started", f"{'activé' if row.enabled else 'désactivé'}, {row.max_per_hour} ticket(s) par heure au plus"
         f"{', jeton utilisateur défini' if user_token else ''}{', jeton d’application défini' if app_token else ''}")
    return _out(db, row)


@router.delete("")
def delete_settings(confirm: StrictBool = Query(default=False), db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Supprime les réglages et les jetons. Les tickets déjà ouverts restent dans GLPI et leur lien dans les alertes."""
    if not confirm:
        _refuse(db, user, "glpi-delete", "Suppression : renvoie la requête avec confirm=true", status.HTTP_400_BAD_REQUEST)
    row = db.get(GlpiSettings, 1)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "GLPI n'est pas réglé")
    db.delete(row)
    glpi.drop_unsent(db)
    db.commit()
    _log(db, user, "glpi-delete", "started", "réglages et jetons supprimés")
    return {"deleted": True}


@router.post("/test")
async def test_connection(db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Ouvre une session avec les réglages ENREGISTRÉS et vérifie entité, catégorie et droits. Lectures seulement : aucun ticket créé."""
    row = db.get(GlpiSettings, 1)
    if row is None or not row.url or not row.user_token_enc:
        _refuse(db, user, "glpi-test", "Enregistre d'abord l'adresse de GLPI et le jeton utilisateur", status.HTTP_409_CONFLICT)
    now = time.monotonic()
    if now - _LAST_TEST.get("glpi", -TEST_EVERY) < TEST_EVERY:
        _refuse(db, user, "glpi-test", "Un test toutes les 10 secondes : attends un peu", status.HTTP_429_TOO_MANY_REQUESTS)
    _LAST_TEST["glpi"] = now
    result, error = {"version": None, "warnings": []}, None
    try:
        async with asyncio.timeout(TEST_TIMEOUT):
            async with glpi.open_session(row) as session:
                result = await diagnose(session, row.entity_id, row.category_id)
    except GlpiError as e:
        error = str(e)
    except TimeoutError:
        error = "GLPI ne répond pas (délai dépassé)"
    _log(db, user, "glpi-test", "error" if error else "started", error or f"connexion réussie{f', GLPI ' + result['version'] if result['version'] else ''}")
    return {"ok": error is None, "error": error, **result}
