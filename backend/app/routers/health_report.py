"""Rapport de santé hebdomadaire (#628) : réglages, aperçu et envoi de test. **Administrateurs seulement**, lecture comprise (`app/roles.py`).

Le mot de passe SMTP et l'adresse Teams sont en ÉCRITURE SEULE : chiffrés en base, jamais renvoyés (`has_password`, `has_webhook`), jamais journalisés. Changer le serveur, le port,
le chiffrement ou l'identifiant SMTP exige de ressaisir le mot de passe : il n'est jamais envoyé ailleurs que là où il a été saisi.
"""
import re
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, SecretStr, StrictBool, StrictInt
from sqlalchemy.orm import Session

from .. import audit, healthreport, pveidentity
from ..config import get_settings
from ..crypto import encrypt
from ..db import get_db
from ..deps import get_base_client_factory, service_factory
from ..isospec import check_public_literal, check_url
from ..models import AdminUser, HealthReport
from ..schedulespec import HHMM, next_run, valid_timezone
from .auth import current_user
from .cluster import Factory
from .connections import _get_or_404

router = APIRouter(prefix="/api/connections/{conn_id}/health-report", tags=["health-report"])
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9\-]{0,62}\.)*[A-Za-z0-9\-]{1,63}")
HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.\-:]{0,251}[A-Za-z0-9])?")
MAX_RECIPIENTS = 10
TEST_EVERY = 60
_LAST_TEST: dict[tuple[int, str], float] = {}


class ReportBody(BaseModel):
    enabled: StrictBool = False
    weekday: StrictInt = Field(default=0, ge=0, le=6)
    time: str = Field(default="08:00", pattern=HHMM.pattern)
    timezone: str = Field(default="Europe/Paris", max_length=64)
    lang: str = Field(default="fr", pattern=r"^(fr|en)$")
    cert_days: StrictInt = Field(default=30, ge=1, le=365)
    wear_percent: StrictInt = Field(default=80, ge=1, le=100)
    backup_days: StrictInt = Field(default=7, ge=1, le=365)
    email_enabled: StrictBool = False
    smtp_host: str = Field(default="", max_length=253)
    smtp_port: StrictInt = Field(default=587, ge=1, le=65535)
    smtp_security: str = Field(default="starttls", pattern=r"^(starttls|tls|none)$")
    smtp_user: str = Field(default="", max_length=200)
    smtp_password: SecretStr | None = Field(default=None, max_length=500)          # écriture seule
    mail_from: str = Field(default="", max_length=200)
    mail_to: list[str] = Field(default_factory=list, max_length=MAX_RECIPIENTS)
    teams_enabled: StrictBool = False
    teams_url: SecretStr | None = Field(default=None, max_length=1500)             # écriture seule
    clear_teams_url: StrictBool = False


def _defaults(conn_id: int) -> HealthReport:
    return HealthReport(conn_id=conn_id, enabled=False, weekday=0, time="08:00", timezone="Europe/Paris", lang="fr", cert_days=30, wear_percent=80, backup_days=7, email_enabled=False,
                        smtp_host="", smtp_port=587, smtp_security="starttls", smtp_user="", mail_from="", mail_to="", teams_enabled=False)


def _out(row: HealthReport) -> dict:
    upcoming = next_run([row.weekday], row.time, row.timezone, datetime.now(timezone.utc)) if row.enabled else None
    sent = row.last_sent_at
    return {"enabled": bool(row.enabled), "weekday": row.weekday, "time": row.time, "timezone": row.timezone, "lang": row.lang, "cert_days": row.cert_days,
            "wear_percent": row.wear_percent, "backup_days": row.backup_days, "email_enabled": bool(row.email_enabled), "smtp_host": row.smtp_host, "smtp_port": row.smtp_port,
            "smtp_security": row.smtp_security, "smtp_user": row.smtp_user, "has_password": bool(row.smtp_password_enc), "mail_from": row.mail_from,
            "mail_to": healthreport.recipients(row), "teams_enabled": bool(row.teams_enabled), "has_webhook": bool(row.teams_url_enc),
            "next_run": upcoming.isoformat() if upcoming else None,
            "last_sent_at": (sent if sent.tzinfo else sent.replace(tzinfo=timezone.utc)).isoformat() if sent else None,
            "last_status": row.last_status, "last_detail": row.last_detail}


def _log(db, user, conn_id, action, st, detail=None):
    audit.record(db, username=user.username, connection_id=conn_id, action=action, target=f"connexion #{conn_id}", status=st, detail=detail)


def _refuse(db, user, conn_id, action, msg, code=status.HTTP_422_UNPROCESSABLE_CONTENT):
    _log(db, user, conn_id, action, "error", msg)
    raise HTTPException(code, msg)


def _problem(body: ReportBody) -> str | None:
    """Message d'erreur, ou None. Ne cite jamais la valeur saisie."""
    if not valid_timezone(body.timezone):
        return "Fuseau horaire inconnu"
    if body.smtp_host and not HOST.fullmatch(body.smtp_host):
        return "Nom du serveur SMTP invalide"
    if any(not EMAIL.fullmatch(a) for a in body.mail_to):
        return "Adresse de destinataire invalide"
    if body.mail_from and not EMAIL.fullmatch(body.mail_from):
        return "Adresse d'expéditeur invalide"
    if body.smtp_user and not body.smtp_user.isprintable():
        return "Identifiant SMTP invalide"
    if body.email_enabled and not (body.smtp_host and body.mail_from and body.mail_to):
        return "E-mail : il faut le serveur SMTP, l'expéditeur et au moins un destinataire"
    if body.smtp_security == "none" and body.smtp_user:
        return "Sans chiffrement, Kaji n'envoie pas d'identifiants : choisis STARTTLS ou TLS"
    if body.teams_url is not None and body.clear_teams_url:
        return "Adresse Teams et retrait demandés en même temps"
    if body.enabled and not (body.email_enabled or body.teams_enabled):
        return "Active au moins un canal d'envoi (e-mail ou Teams)"
    return None


@router.get("")
def get_settings_of_report(conn_id: int, db: Session = Depends(get_db), _u: AdminUser = Depends(current_user)):
    _get_or_404(db, conn_id)
    return _out(db.get(HealthReport, conn_id) or _defaults(conn_id))


@router.put("")
def save_report(body: ReportBody, conn_id: int, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    _get_or_404(db, conn_id)
    action = "health-report-save"
    if (msg := _problem(body)) is not None:
        _refuse(db, user, conn_id, action, msg)
    settings = get_settings()
    row = db.get(HealthReport, conn_id)
    new = row is None
    row = row or _defaults(conn_id)
    moved = (row.smtp_host, row.smtp_port, row.smtp_security, row.smtp_user) != (body.smtp_host, body.smtp_port, body.smtp_security, body.smtp_user)
    password = body.smtp_password.get_secret_value() if body.smtp_password is not None else ""
    if moved and row.smtp_password_enc and body.smtp_user and not password:
        _refuse(db, user, conn_id, action, "Le serveur ou l'identifiant SMTP change : saisis à nouveau le mot de passe")
    url = body.teams_url.get_secret_value() if body.teams_url is not None else ""
    if url:
        try:
            (check_url if settings.kaji_webhook_allow_private else check_public_literal)(url)
        except ValueError as e:
            _refuse(db, user, conn_id, action, f"Adresse Teams refusée : {e}")
    if body.teams_enabled and not url and (body.clear_teams_url or not row.teams_url_enc):
        _refuse(db, user, conn_id, action, "Teams : saisis l'adresse du webhook")
    for name in ("enabled", "weekday", "time", "timezone", "lang", "cert_days", "wear_percent", "backup_days", "email_enabled", "smtp_host", "smtp_port", "smtp_security", "smtp_user",
                 "mail_from", "teams_enabled"):
        setattr(row, name, getattr(body, name))
    row.mail_to = ",".join(body.mail_to)
    if password:
        row.smtp_password_enc = encrypt(settings.kaji_secret_key, password)
    elif not body.smtp_user:
        row.smtp_password_enc = None
    if url:
        row.teams_url_enc = encrypt(settings.kaji_secret_key, url)
    elif body.clear_teams_url:
        row.teams_url_enc = None
    row.updated_by = user.username
    if new:
        db.add(row)
    db.commit()
    channels = ", ".join(n for n, on in (("e-mail", row.email_enabled), ("Teams", row.teams_enabled)) if on) or "aucun canal"
    _log(db, user, conn_id, action, "started", f"{'activé' if row.enabled else 'désactivé'}, {channels}{', mot de passe défini' if password else ''}{', adresse Teams définie' if url else ''}")
    return _out(row)


@router.delete("")
def delete_report(conn_id: int, confirm: StrictBool = Query(default=False), db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    _get_or_404(db, conn_id)
    if not confirm:
        _refuse(db, user, conn_id, "health-report-delete", "Suppression : renvoie la requête avec confirm=true", status.HTTP_400_BAD_REQUEST)
    row = db.get(HealthReport, conn_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aucun rapport réglé")
    db.delete(row)
    db.commit()
    _log(db, user, conn_id, "health-report-delete", "started", "réglages et secrets supprimés")
    return {"deleted": conn_id}


@router.get("/preview")
async def preview(conn_id: int, lang: str | None = Query(default=None, pattern=r"^(fr|en)$"), db: Session = Depends(get_db), _u: AdminUser = Depends(current_user),
                  base: Factory = Depends(get_base_client_factory)):
    """Le rapport qui partirait maintenant (même jeton que l'envoi planifié). N'envoie rien."""
    _get_or_404(db, conn_id)
    row = db.get(HealthReport, conn_id) or _defaults(conn_id)
    if lang:
        db.expunge_all()                                   # la langue demandée pour l'aperçu n'est pas enregistrée
        row.lang = lang
    with pveidentity.scope():
        report = await healthreport.collect(db, service_factory(base), conn_id, row)
    return report.as_dict()


@router.post("/test")
async def test_send(conn_id: int, channel: str = Query(pattern=r"^(email|teams)$"), confirm: StrictBool = Query(default=False), db: Session = Depends(get_db),
                    user: AdminUser = Depends(current_user), base: Factory = Depends(get_base_client_factory)):
    """Envoie le rapport de maintenant sur UN canal, avec les réglages enregistrés (`confirm=true` : un vrai message part ; une fois par minute et par canal)."""
    _get_or_404(db, conn_id)
    action = "health-report-test"
    if not confirm:
        _refuse(db, user, conn_id, action, "Test d'envoi : renvoie la requête avec confirm=true (un vrai message part)", status.HTTP_400_BAD_REQUEST)
    row = db.get(HealthReport, conn_id)
    if row is None or (channel == "email" and not (row.smtp_host and row.mail_from and row.mail_to)) or (channel == "teams" and not row.teams_url_enc):
        _refuse(db, user, conn_id, action, "Enregistre d'abord les réglages de ce canal", status.HTTP_409_CONFLICT)
    now = time.monotonic()
    if now - _LAST_TEST.get((conn_id, channel), -TEST_EVERY) < TEST_EVERY:
        _refuse(db, user, conn_id, action, "Un test par minute et par canal : attends un peu", status.HTTP_429_TOO_MANY_REQUESTS)
    _LAST_TEST[(conn_id, channel)] = now
    with pveidentity.scope():
        report = await healthreport.collect(db, service_factory(base), conn_id, row)
        error = await healthreport.deliver(row, channel, "[TEST] " + report.subject, report.text())
        _log(db, user, conn_id, action, "error" if error else "started", f"{channel} : {error or 'envoyé'}")
    return {"sent": error is None, "error": error}
