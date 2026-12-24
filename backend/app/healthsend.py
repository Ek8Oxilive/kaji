"""Envoi du rapport de santé (#628) : e-mail par SMTP et carte Teams par webhook. Aucune erreur ne contient de secret ni de réponse du serveur distant.

Mêmes règles d'adresse que les webhooks d'alerte (`alerts.safe_address`) : adresses publiques seulement sauf `KAJI_WEBHOOK_ALLOW_PRIVATE`, jamais la boucle locale ni le lien local ;
on se connecte à l'adresse validée, le certificat est vérifié sur le NOM saisi.
"""
import asyncio
import smtplib
import socket
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from . import alerts

TIMEOUT = 10
TEAMS_MAX = 20_000                                  # Teams refuse les messages de plus de 28 Ko environ


@dataclass
class Smtp:
    host: str
    port: int
    security: str                                   # starttls, tls, none
    user: str
    password: str | None = field(repr=False)
    sender: str = ""
    to: list[str] = field(default_factory=list)


class _Pinned(smtplib.SMTP):
    """SMTP connecté à l'adresse déjà validée ; `self._host` (le nom) reste celui que TLS vérifie."""
    address = ""

    def _get_socket(self, host, port, timeout):
        return socket.create_connection((self.address, port), timeout)


class _PinnedTls(smtplib.SMTP_SSL):
    address = ""

    def _get_socket(self, host, port, timeout):
        return self.context.wrap_socket(socket.create_connection((self.address, port), timeout), server_hostname=host)


def _tls_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _send(cfg: Smtp, address: str, message: EmailMessage) -> str | None:
    cls = _PinnedTls if cfg.security == "tls" else _Pinned
    client = cls(timeout=TIMEOUT, **({"context": _tls_context()} if cfg.security == "tls" else {}))
    client.address = address
    client._host = cfg.host
    step = "connexion au serveur SMTP impossible"
    try:
        client.connect(cfg.host, cfg.port)
        client.ehlo()
        if cfg.security == "starttls":
            step = "chiffrement STARTTLS refusé ou certificat non reconnu"
            client.starttls(context=_tls_context())
            client.ehlo()
        if cfg.user:
            step = "identifiants refusés par le serveur SMTP"
            client.login(cfg.user, cfg.password or "")
        step = "message refusé par le serveur SMTP"
        refused = client.send_message(message, from_addr=cfg.sender, to_addrs=cfg.to)
        return f"{len(refused)} destinataire(s) refusé(s)" if refused else None
    except ssl.SSLError:
        return "certificat du serveur SMTP non reconnu ou chiffrement impossible"
    except (smtplib.SMTPException, OSError, UnicodeError):
        return step
    finally:
        try:
            client.quit()
        except Exception:
            client.close()


async def send_mail(cfg: Smtp, subject: str, text: str) -> str | None:
    """None si le message est parti, sinon la raison."""
    if not cfg.host or not cfg.sender or not cfg.to:
        return "réglages e-mail incomplets"
    address = await alerts.safe_address(cfg.host)
    if address is None:
        return "adresse du serveur SMTP refusée ou introuvable"
    message = EmailMessage()
    message["Subject"] = " ".join(subject.split())[:200]
    message["From"] = cfg.sender
    message["To"] = ", ".join(cfg.to)
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain="kaji.invalid")          # sans le nom de la machine qui envoie
    message.set_content(text)
    return await asyncio.to_thread(_send, cfg, address, message)


def teams_body(subject: str, text: str) -> dict:
    """Carte adaptative (webhooks « Workflows » de Teams) ; `text` reste lisible par un récepteur plus simple."""
    text = text if len(text) <= TEAMS_MAX else text[:TEAMS_MAX] + "\n…"
    blocks = [{"type": "TextBlock", "text": subject, "weight": "Bolder", "size": "Medium", "wrap": True}]
    blocks += [{"type": "TextBlock", "text": part, "wrap": True} for part in text.split("\n\n")]
    for b in blocks[1:]:
        b["text"] = b["text"].replace("\n", "\n\n")                    # Teams n'affiche un retour à la ligne que doublé
    return {"type": "message", "text": text, "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.4", "body": blocks}}]}


async def send_teams(url: str, subject: str, text: str) -> bool:
    return await alerts.post_json(url, teams_body(subject, text))
