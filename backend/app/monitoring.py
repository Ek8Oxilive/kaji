"""Supervision par un outil externe (Zabbix, #639) : jeton dédié et mesures en cache. La route est dans `routers/monitoring.py`, la mise en forme dans `monitoringspec.py`.

Jeton : 256 bits tirés au hasard, seule son EMPREINTE SHA-256 est en base (un secret aussi long ne se devine pas : pas besoin d'un hachage lent), comparaison à temps constant.
Mesures : une lecture ne va jamais chez Proxmox plus d'une fois par `STATE_EVERY` (sauvegardes : `BACKUP_EVERY`) et par connexion, quel que soit le nombre de lecteurs.
Une mesure trop vieille est relancée en fond ; la réponse l'attend `WAIT` secondes au plus, puis part avec ce qui est connu : un cluster muet ne bloque ni les autres ni Zabbix.
Identité Proxmox : celle des tâches de fond (jeton de service s'il existe). Lecture seule.
"""
import asyncio
import hashlib
import hmac
import logging
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import alerts, backupcoverage, pveidentity
from . import monitoringspec as spec
from .deps import Factory
from .models import AlertEvent, AlertRule, Connection, MonitoringToken
from .routers.ceph import _says_not_installed
from .routers.cluster import _params, http_error

log = logging.getLogger("kaji.monitoring")
PREFIX = "kajimon_"
STATE_EVERY, STATE_MAX_AGE = timedelta(seconds=55), timedelta(minutes=5)
BACKUP_EVERY, BACKUP_MAX_AGE = timedelta(minutes=15), timedelta(hours=1)
BACKUP_RETRY = timedelta(minutes=2)                          # après un échec complet : ne pas rester « illisible » un quart d'heure pour une coupure d'une minute
CEPH_ABSENT_EVERY = timedelta(minutes=15)                    # Ceph absent : on ne redemande pas à chaque nœud toutes les minutes
ALERTS_MAX_AGE = timedelta(minutes=5)
WAIT = 8.0
READ_TIMEOUT = 60.0                                          # au-delà, une mesure est abandonnée (illisible) et sera retentée
BACKUP_TIMEOUT = 300.0


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ jeton

def new_token() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def find_token(db: Session, header: str | None) -> MonitoringToken | None:
    """Le jeton présenté dans `Authorization: Bearer …`, ou None. TOUTES les empreintes sont comparées, sans sortie anticipée."""
    scheme, _, value = (header or "").partition(" ")
    value = value.strip()
    given = digest(value) if scheme.lower() == "bearer" and value.startswith(PREFIX) and len(value) <= 200 else ""
    found = None
    for row in db.scalars(select(MonitoringToken)).all():
        if hmac.compare_digest(row.token_hash, given):
            found = row
    return found


class Rate:
    """Au plus `limit` passages par clé et par minute, en mémoire (perdu au redémarrage : sans gravité, le jeton ne se devine pas)."""

    def __init__(self, limit: int):
        self.limit = limit
        self._seen: dict[str, list[float]] = {}

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        if len(self._seen) > 1000:
            self._seen = {k: v for k, v in self._seen.items() if v and now - v[-1] < 60}
        recent = [t for t in self._seen.get(key, []) if now - t < 60]
        ok = len(recent) < self.limit
        self._seen[key] = [*recent, now] if ok else recent
        return ok

    def reset(self) -> None:
        self._seen.clear()


# ------------------------------------------------------------------ mesures

@dataclass
class Snapshot:
    at: datetime                                             # heure de la mesure (ou de la tentative)
    data: dict = field(default_factory=dict)


Key = tuple[int, str, int]                                   # (connexion, hôte, port) : une connexion qui change de serveur repart de zéro
_STATE: dict[Key, Snapshot] = {}
_BACKUP: dict[Key, Snapshot] = {}
_CEPH_ABSENT: dict[Key, datetime] = {}
_NODES: dict[Key, list[str]] = {}                            # derniers nœuds connus : ils restent listés, « unknown », quand le cluster ne répond plus
_RUNNING: dict[tuple[str, Key], asyncio.Task] = {}


def reset() -> None:
    for store in (_STATE, _BACKUP, _CEPH_ABSENT, _NODES, _RUNNING):
        store.clear()


async def _try(client, path: str, /, **params):
    """La réponse de Proxmox, ou None si elle n'a pas pu être lue (panne, refus, forme inattendue)."""
    try:
        return await client.get(path, **params)
    except httpx.HTTPError:
        return None


async def _ceph(client, key: Key, nodes: dict[str, str]) -> tuple[str, dict]:
    """« Absent » seulement si TOUS les nœuds en ligne disent que Ceph n'est pas installé : le nœud interrogé (un témoin, par exemple) peut être le seul à ne pas l'avoir."""
    since = _CEPH_ABSENT.get(key)
    if since and _now() - since < CEPH_ABSENT_EVERY:
        return "absent", {}
    online = [n for n, s in nodes.items() if s == "online"]
    silent = not online
    for path in ("/cluster/ceph/status", *(f"/nodes/{n}/ceph/status" for n in online)):
        try:
            return spec.read_ceph(await client.get(path))
        except httpx.HTTPStatusError as e:
            if not _says_not_installed(e):
                if e.response.status_code < 500:             # refus de droits : les autres nœuds diraient pareil
                    return "unreadable", {}
                silent = True
        except httpx.HTTPError:
            silent = True
    if silent:
        return "unreadable", {}
    _CEPH_ABSENT[key] = _now()
    return "absent", {}


async def _measure_state(client, key: Key) -> dict:
    raw_nodes, raw_status = await asyncio.gather(_try(client, "/nodes"), _try(client, "/cluster/status"))
    state, values, nodes = spec.read_nodes(raw_nodes)
    if nodes:
        _NODES[key] = list(nodes)
    if raw_nodes is None and raw_status is None:             # cluster injoignable : inutile d'attendre Ceph en plus
        ceph = ("unreadable", {})
    else:
        ceph = await _ceph(client, key, nodes)
    return {"nodes": (state, values), "quorum": spec.read_quorum(raw_status), "ceph": ceph, "list": nodes}


async def _measure_backups(client, key: Key) -> dict:
    async def px(path: str, /, **params):
        try:
            return await client.get(path, **params)
        except httpx.HTTPError as e:
            raise http_error(e) from None

    resources = await _try(client, "/cluster/resources")
    if not isinstance(resources, list):
        return {"coverage": None, "sees_all": False}
    rights = await _try(client, "/access/permissions", path="/vms")
    held = rights.get("/vms") if isinstance(rights, dict) else None
    return {"coverage": await backupcoverage.collect(px, resources), "sees_all": isinstance(held, dict) and held.get("VM.Audit") == 1}


async def _refresh(kind: str, key: Key, factory: Factory, params: dict) -> None:
    measure, store, limit = (_measure_state, _STATE, READ_TIMEOUT) if kind == "state" else (_measure_backups, _BACKUP, BACKUP_TIMEOUT)
    data: dict = {}
    client = None
    try:
        with pveidentity.scope():
            client = factory(**params)
            data = await asyncio.wait_for(measure(client, key), limit)
    except (HTTPException, TimeoutError):                      # jeton de service absent, expiré, refusé ; mesure trop longue
        pass
    except Exception:
        log.exception("supervision : lecture de la connexion %s", key[0])
    finally:
        if client is not None:
            await client.aclose()
        store[key] = Snapshot(_now(), data)                    # un échec remplace la mesure : jamais l'ancienne présentée comme bonne


def _launch(kind: str, key: Key, factory: Factory, conn: Connection, now: datetime) -> asyncio.Task | None:
    """Relance la mesure si elle a vieilli ; une seule à la fois par connexion."""
    store, every = (_STATE, STATE_EVERY) if kind == "state" else (_BACKUP, BACKUP_EVERY)
    running = _RUNNING.get((kind, key))
    if running is not None and not running.done():
        return running
    known = store.get(key)
    if known is not None and kind == "backups" and known.data.get("coverage") is None:
        every = BACKUP_RETRY
    if known is not None and timedelta() <= now - known.at < every:
        return None
    try:
        params = _params(conn)
    except HTTPException:                                      # jeton de la connexion illisible avec la clé actuelle
        store[key] = Snapshot(now, {})
        return None
    task = asyncio.create_task(_refresh(kind, key, factory, params))
    _RUNNING[(kind, key)] = task
    return task


def _forget(keys: set[Key]) -> None:
    for store in (_STATE, _BACKUP, _CEPH_ABSENT, _NODES):
        for k in [k for k in store if k not in keys]:
            del store[k]
    for k in [k for k, t in _RUNNING.items() if t.done()]:
        del _RUNNING[k]


def _alerts(db: Session, conn_id: int, now: datetime) -> dict:
    rules = {r.id: r.name for r in db.scalars(select(AlertRule).where(AlertRule.conn_id == conn_id, AlertRule.enabled.is_(True)))}
    at = alerts.LAST_EVALUATED.get(conn_id)
    if not rules:
        return spec.section("alerts", "no_rules", None, now)
    if at is None:
        return spec.section("alerts", "pending", None, now)
    if now - at > ALERTS_MAX_AGE:                              # Kaji n'évalue plus (cluster injoignable, planificateur arrêté) : la liste n'est plus à jour
        return spec.section("alerts", "stale", at, now)
    events = [e for e in db.scalars(select(AlertEvent).where(AlertEvent.conn_id == conn_id, AlertEvent.status == "firing").order_by(AlertEvent.id)) if e.rule_id in rules]
    return spec.section("alerts", "ok", at, now, firing=len(events), items=[spec.alert_item(rules[e.rule_id], e.subject, e.fired_at or e.since) for e in events[:spec.MAX_ITEMS]])


def _view(db: Session, conn: Connection, key: Key, days: int, now: datetime) -> tuple[dict, list[dict]]:
    def build(kind: str, snap: Snapshot | None, max_age: timedelta, read) -> dict:
        if snap is None:
            return spec.section(kind, "pending", None, now)
        if now - snap.at > max_age:
            return spec.section(kind, "stale", snap.at, now)
        state, values = read(snap.data)
        return spec.section(kind, state, snap.at, now, **values)

    nothing = ("unreadable", {})
    snap, backup = _STATE.get(key), _BACKUP.get(key)
    parts = {k: build(k, snap, STATE_MAX_AGE, lambda d, k=k: d.get(k, nothing)) for k in ("nodes", "quorum", "ceph")}
    parts["backups"] = build("backups", backup, BACKUP_MAX_AGE, lambda d: spec.read_backups(d.get("coverage"), bool(d.get("sees_all")), days, now))
    parts["alerts"] = _alerts(db, conn.id, now)
    fresh = snap.data.get("list", {}) if snap and parts["nodes"]["state"] == "ok" else {}
    nodes = [{"key": f"{conn.id}/{n}", "connection_id": conn.id, "connection": conn.name, "node": n, "status": fresh.get(n, "unknown")} for n in _NODES.get(key, [])]
    return {"id": conn.id, "name": conn.name, **parts}, nodes


async def report(db: Session, factory: Factory, days: int) -> dict:
    """La réponse complète : une entrée par connexion, et la liste à plat des nœuds (découverte Zabbix)."""
    conns = list(db.scalars(select(Connection).order_by(Connection.id)).all())
    keys: dict[int, Key] = {c.id: (c.id, c.host, c.port) for c in conns}
    _forget(set(keys.values()))
    now = _now()
    tasks = [t for c in conns for kind in ("state", "backups") if (t := _launch(kind, keys[c.id], factory, c, now)) is not None]
    if tasks:
        await asyncio.wait(tasks, timeout=WAIT)              # n'annule rien : ce qui n'a pas fini servira à la lecture suivante
    now = _now()
    views = [_view(db, c, keys[c.id], days, now) for c in conns]
    return {"schema": spec.SCHEMA, "generated_at": spec.iso(now), "connections": [v for v, _ in views], "nodes": [n for _, nodes in views for n in nodes]}
