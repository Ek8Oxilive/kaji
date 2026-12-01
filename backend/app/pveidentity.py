"""Identité Proxmox réellement utilisée par une action, pour l'écrire dans l'audit : le compte ou jeton (`utilisateur@realm!jeton`, ou `utilisateur@realm` d'une session par ticket) et sa nature.

Rien n'est déduit après coup : l'identité est relevée **au moment où un appel part vers Proxmox** (`ProxmoxClient`), dans la portée de l'action en cours (une requête HTTP ou WebSocket,
une planification, l'évaluation des alertes d'une connexion). Aucun appel dans la portée = rien dans l'audit. **Jamais de secret ni de ticket** : seul le nom du compte ou du jeton est gardé.

S'il y a eu au moins une écriture, c'est l'identité de la **dernière écriture** ; sinon celle de la dernière lecture (une relecture après coup ne masque donc pas qui a écrit).
"""
from contextlib import contextmanager
from contextvars import ContextVar

PERSONAL = "personal"              # jeton Proxmox personnel de l'utilisateur de Kaji
SHARED = "shared"                  # jeton partagé de la connexion
SERVICE = "service"                # jeton de service (planificateur, alertes)
ADMIN_SESSION = "admin_session"    # session administrateur (jeton collé, jeton de Kaji ou ticket par mot de passe)
ENTERED = "entered"                # identifiants saisis et pas (encore) enregistrés : test d'une connexion

READ_METHODS = ("GET", "HEAD", "OPTIONS")


class _Trace:
    def __init__(self):
        self.read: tuple[str, str | None] | None = None
        self.write: tuple[str, str | None] | None = None


_current: ContextVar[_Trace | None] = ContextVar("kaji_pve_identity", default=None)


def mark(client, kind: str):
    """Dit la nature de l'identité d'un client Proxmox (à appeler avant son premier appel). Renvoie le client."""
    client.identity_kind = kind
    return client


def note(account: str | None, kind: str | None, *, write: bool) -> None:
    """Un appel part vers Proxmox avec cette identité. Hors portée, ou appel anonyme (`account` vide) : ignoré."""
    trace = _current.get()
    if trace is None or not account:
        return
    if write:
        trace.write = (account, kind)
    else:
        trace.read = (account, kind)


def current() -> tuple[str | None, str | None]:
    """`(compte ou jeton, nature)` de l'action en cours ; `(None, None)` si aucun appel n'est parti vers Proxmox."""
    trace = _current.get()
    found = None if trace is None else trace.write or trace.read
    return found if found is not None else (None, None)


@contextmanager
def scope():
    """Portée d'une action : ce qui a été relevé dedans n'est pas visible dehors, et inversement."""
    token = _current.set(_Trace())
    try:
        yield
    finally:
        _current.reset(token)


class IdentityScope:
    """Middleware ASGI : une portée par requête HTTP et par WebSocket (la fin d'une console est auditée dans la même)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope_, receive, send):
        if scope_["type"] not in ("http", "websocket"):
            return await self.app(scope_, receive, send)
        with scope():
            await self.app(scope_, receive, send)
