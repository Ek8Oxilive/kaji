"""Adresses de secours d'une connexion (#668) : bascule quand l'adresse principale ne répond plus, retour quand elle répond. Détail : `docs/api/adresses-de-secours.md`.

Règles :
- on ne passe à l'adresse suivante que sur un **échec d'établissement de la connexion** (TCP ou TLS) : rien n'a été envoyé, ni jeton ni écriture. Une réponse (401, 403, 5xx),
  une coupure ou un délai APRÈS la connexion ne basculent pas, et la requête n'est jamais rejouée ailleurs ;
- chaque adresse de secours a son propre certificat épinglé (`app/tlspin.py`), seul accepté ;
- un certificat refusé sur l'adresse principale **en cours d'usage** est une erreur, pas une raison de basculer (quelqu'un répond à sa place : il faut le voir).

L'état (adresse en cours) est en mémoire : après un redémarrage, l'adresse principale est essayée en premier.
"""
import logging
import ssl
import time
from dataclasses import dataclass, field

import httpx
from sqlalchemy.orm import Session

from .tlspin import context_for

log = logging.getLogger("kaji.failover")

CONNECT_TIMEOUT = 4.0       # par adresse, quand il y en a plusieurs : un nœud éteint ne répond rien
RETRY_PRIMARY = 30.0        # secondes entre deux essais de l'adresse principale pendant une bascule
UNREACHABLE, BAD_CERT = "unreachable", "certificate"


@dataclass(frozen=True)
class Endpoint:
    host: str
    port: int
    pinned_cert: str | None = None


@dataclass(frozen=True)
class Failover:
    """Les adresses de secours d'UNE connexion, dans l'ordre d'essai (l'adresse principale est celle du client)."""
    conn_id: int
    name: str
    fallbacks: tuple[Endpoint, ...]


@dataclass
class _State:
    current: tuple[str, int] | None = None                    # adresse de secours en cours ; None = adresse principale
    retry_at: float = 0.0
    problems: dict[tuple[str, int], str] = field(default_factory=dict)


_STATES: dict[tuple, _State] = {}


def reset() -> None:
    _STATES.clear()


def netloc(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def state_of(conn_id: int, host: str, port: int) -> _State:
    return _STATES.setdefault((conn_id, host, port), _State())


def forget(conn_id: int) -> None:
    for k in [k for k in _STATES if k[0] == conn_id]:
        del _STATES[k]


def _index(state: _State, endpoints: list[Endpoint]) -> int:
    return next((i for i, e in enumerate(endpoints) if i and (e.host, e.port) == state.current), 0)


def current_endpoint(spec: Failover, primary: Endpoint) -> Endpoint:
    """L'adresse en cours (pour ce qui n'est pas un appel HTTP : console WebSocket, proxy SPICE)."""
    endpoints = [primary, *spec.fallbacks]
    return endpoints[_index(state_of(spec.conn_id, primary.host, primary.port), endpoints)]


def _order(state: _State, endpoints: list[Endpoint]) -> tuple[int, list[int]]:
    cur = _index(state, endpoints)
    rest = [i for i in range(1, len(endpoints)) if i != cur]
    if cur == 0:
        return cur, [0, *rest]
    now = time.monotonic()
    if now >= state.retry_at:                                   # une seule requête à la fois paie l'essai de l'adresse principale
        state.retry_at = now + RETRY_PRIMARY
        return cur, [0, cur, *rest]
    return cur, [cur, *rest, 0]


def is_cert_error(e: BaseException) -> bool:
    seen: BaseException | None = e
    while seen is not None:
        if isinstance(seen, ssl.SSLCertVerificationError):
            return True
        seen = seen.__cause__ or seen.__context__
    return "CERTIFICATE_VERIFY_FAILED" in str(e).upper()


def _audit_switch(spec: Failover, to: Endpoint | None, primary: Endpoint) -> None:
    detail = (f"retour à l'adresse principale {netloc(primary.host, primary.port)}" if to is None
              else f"adresse principale {netloc(primary.host, primary.port)} injoignable : bascule sur {netloc(to.host, to.port)}")
    log.warning("connexion %s : %s", spec.conn_id, detail)
    try:
        from . import audit
        from .db import get_engine
        with Session(get_engine()) as db:
            audit.record(db, username="kaji", connection_id=spec.conn_id, action="connection-failover", target=spec.name, status="started", detail=detail)
    except Exception:                                           # le journal ne doit jamais empêcher la bascule
        log.exception("connexion %s : bascule non auditée", spec.conn_id)


class FailoverTransport(httpx.AsyncBaseTransport):
    """Transport httpx qui essaie les adresses d'une connexion. `inner` : transport commun imposé (tests) ; sinon un transport par adresse, avec SA vérification TLS."""

    def __init__(self, spec: Failover, primary: Endpoint, verify_ssl: bool, inner: httpx.AsyncBaseTransport | None = None):
        self._spec, self._primary, self._verify, self._inner = spec, primary, verify_ssl, inner
        self._endpoints = [primary, *spec.fallbacks]
        self._transports: dict[int, httpx.AsyncBaseTransport] = {}

    def _transport(self, i: int) -> httpx.AsyncBaseTransport:
        if self._inner is not None:
            return self._inner
        if i not in self._transports:
            pin = self._endpoints[i].pinned_cert
            if i and not pin:
                raise httpx.ConnectError("adresse de secours sans certificat épinglé")        # jamais de repli sans vérification
            self._transports[i] = httpx.AsyncHTTPTransport(verify=context_for(pin) if pin else self._verify)
        return self._transports[i]

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        state = state_of(self._spec.conn_id, self._primary.host, self._primary.port)
        current, order = _order(state, self._endpoints)
        url = request.url
        request.extensions = {**request.extensions, "timeout": {**(request.extensions.get("timeout") or {}), "connect": CONNECT_TIMEOUT}}
        unreachable: httpx.HTTPError | None = None
        refused: httpx.HTTPError | None = None
        for i in order:
            ep = self._endpoints[i]
            request.url = url.copy_with(host=ep.host, port=ep.port)
            request.headers["Host"] = netloc(ep.host, ep.port)
            try:
                response = await self._transport(i).handle_async_request(request)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                if is_cert_error(e):
                    state.problems[(ep.host, ep.port)] = BAD_CERT
                    if i == 0 and current == 0:
                        raise
                    refused = e
                else:
                    state.problems[(ep.host, ep.port)] = UNREACHABLE
                    unreachable = e
                continue
            state.problems.pop((ep.host, ep.port), None)
            self._use(state, i)
            return response
        raise refused or unreachable                            # type: ignore[misc]  (au moins une adresse a été essayée)

    def _use(self, state: _State, i: int) -> None:
        ep = self._endpoints[i]
        new = (ep.host, ep.port) if i else None
        if new == state.current:
            return
        state.current = new
        if i:
            state.retry_at = time.monotonic() + RETRY_PRIMARY
        _audit_switch(self._spec, ep if i else None, self._primary)

    async def aclose(self) -> None:
        for t in self._transports.values():
            await t.aclose()
        if self._inner is not None:
            await self._inner.aclose()
