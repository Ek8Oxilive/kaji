"""Console web (noVNC, xterm.js) : demande d'une console, puis relais WebSocket vers Proxmox.

Chaque console est un accès interactif à une machine : tout est contrôlé côté serveur (session Kaji, `Origin`, identifiant à usage
unique lié à la session, cible construite par le serveur, limites). **Le ticket Proxmox n'apparaît jamais dans un journal, un
audit ou un message d'erreur.**
"""
import asyncio
import re
import time
from typing import Literal

import websockets
from fastapi import APIRouter, Depends, HTTPException, Path, Request, WebSocket, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import audit, roles
from .. import db as dbm
from ..adminsession import sessions as admin_sessions
from ..consolespec import (IDLE_TIMEOUT, MAX_DURATION, MAX_MESSAGE, NODE_IDLE_TIMEOUT, NODE_MAX_DURATION, SESSION_TTL,
                           UPGRADE_IDLE_TIMEOUT, UPGRADE_MAX_DURATION, ConsoleSessions, Kind, Target, origin_ok, valid_proxy_reply)
from ..db import get_db
from ..deps import get_client_factory
from ..models import AdminUser
from ..upgradespec import is_root_session
from .actions import NODE
from .admin_session import admin_client
from .auth import _session_of, current_user
from .cluster import Factory, _px
from .connections import _get_or_404, _params

router = APIRouter(tags=["console"])

SESSIONS = ConsoleSessions()
WATCHDOG_EVERY = 5.0                       # secondes entre deux contrôles d'inactivité et de durée
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{20,64}")


_SERIAL = re.compile(r"serial[0-3]")


class ConsoleBody(BaseModel):
    kind: Kind = "vnc"
    serial: str | None = None              # port série d'une VM (terminal) ; vide = le premier port série de type socket


def _audit(username: str, conn_id: int, action: str, target: str, st: str, detail: str | None = None) -> None:
    dbm.get_engine()
    with dbm._SessionLocal() as db:
        audit.record(db, username=username, connection_id=conn_id, action=action, target=target, status=st, detail=detail)


@router.post("/api/connections/{conn_id}/guests/{node}/{gtype}/{vmid}/console", status_code=status.HTTP_201_CREATED)
async def open_console(body: ConsoleBody, request: Request, conn_id: int, node: str = Path(pattern=NODE),
                       gtype: Literal["qemu", "lxc"] = Path(), vmid: int = Path(ge=100, le=999999999),
                       db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory),
                       user: AdminUser = Depends(current_user)):
    """Demande une console. Renvoie un identifiant **à usage unique** (valable `SESSION_TTL` secondes, lié à ta session) à présenter
    au WebSocket `/api/console/{session}`. Pour noVNC (`vnc`), la réponse contient aussi le mot de passe VNC (le ticket, valable
    quelques secondes et une seule fois) ; pour xterm.js (`term`), le serveur s'en charge et le ticket ne quitte pas le serveur."""
    found = _session_of(request, db)
    owner = found[1].id if found else ""
    target = f"{gtype}/{vmid}@{node} ({body.kind})"

    def refuse(code: int, msg: str):
        audit.record(db, username=user.username, connection_id=conn_id, action="console-open", target=target, status="error", detail=msg)
        raise HTTPException(code, msg)

    serial_term = body.kind == "term" and gtype == "qemu"                         # terminal série d'une VM
    if body.serial is not None and (not serial_term or not _SERIAL.fullmatch(body.serial)):
        refuse(400, "Port série invalide : serial0 à serial3, et seulement pour le terminal d'une VM")
    cur = await _px(db, factory, conn_id, "get", f"/nodes/{node}/{gtype}/{vmid}/status/current")
    if not isinstance(cur, dict) or cur.get("status") != "running" or cur.get("template"):
        refuse(409, "La machine doit être en marche (et ne pas être un modèle) pour ouvrir sa console")
    params: dict = {"websocket": 1} if body.kind == "vnc" else {}
    if serial_term:
        # Proxmox ne sait relayer qu'un port série de type `socket` : on le vérifie dans la configuration (celle que la VM utilise en marche).
        cfg = await _px(db, factory, conn_id, "get", f"/nodes/{node}/qemu/{vmid}/config", current=1)
        sockets = [f"serial{i}" for i in range(4) if isinstance(cfg, dict) and cfg.get(f"serial{i}") == "socket"]
        if not sockets:
            refuse(409, "Cette VM n'a pas de port série de type socket : ajoute-en un dans l'onglet Périphériques, puis redémarre la VM")
        if body.serial is not None and body.serial not in sockets:
            refuse(409, "Ce port série n'existe pas, ou n'est pas de type socket, sur cette VM")
        params = {"serial": body.serial or sockets[0]}
    path = f"/nodes/{node}/{gtype}/{vmid}/{'vncproxy' if body.kind == 'vnc' else 'termproxy'}"
    try:
        reply = await _px(db, factory, conn_id, "post", path, **params)
    except HTTPException as e:
        audit.record(db, username=user.username, connection_id=conn_id, action="console-open", target=target, status="error", detail=str(e.detail))
        raise
    ok = valid_proxy_reply(reply, body.kind)
    if ok is None:
        refuse(502, "Réponse inattendue de Proxmox pour la console")
    port, ticket, pve_user = ok
    sid = SESSIONS.create(owner, Target(conn_id, node, gtype, vmid, body.kind, port, ticket, pve_user))
    if sid is None:
        refuse(429, "Trop de consoles demandées sans être ouvertes : réessaie dans quelques secondes")
    audit.record(db, username=user.username, connection_id=conn_id, action="console-open", target=target, status="started",
                 upid=audit.task_upid(reply.get("upid") if isinstance(reply, dict) else None))
    return {"session": sid, "kind": body.kind, "expires_in": int(SESSION_TTL), **({"ticket": ticket} if body.kind == "vnc" else {})}


class NodeConsoleBody(BaseModel):
    confirm: bool = False


@router.post("/api/connections/{conn_id}/nodes/{node}/console", status_code=status.HTTP_201_CREATED)
async def open_node_console(body: NodeConsoleBody, request: Request, conn_id: int, node: str = Path(pattern=NODE),
                            db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory),
                            user: AdminUser = Depends(current_user)):
    """Ouvre le **shell d'un nœud** (xterm.js). C'est un accès au système de l'hôte : **`confirm: true` est exigé**, le nœud doit être en
    ligne, et les limites sont plus courtes (10 min d'inactivité, 1 h). Proxmox exige le droit `Sys.Console` sur `/nodes/{node}` ; il
    ouvre un terminal qui demande `login:` : il faut un compte Unix du nœud, **aucun identifiant n'est stocké ni transmis par Kaji**.
    Même identifiant à usage unique et même WebSocket que les consoles de machines ; le ticket ne quitte pas le serveur."""
    found = _session_of(request, db)
    owner = found[1].id if found else ""
    target = f"node/{node} (term)"

    def refuse(code: int, msg: str):
        audit.record(db, username=user.username, connection_id=conn_id, action="console-open", target=target, status="error", detail=msg)
        raise HTTPException(code, msg)

    if not body.confirm:
        refuse(400, "Le shell d'un nœud donne accès au système de l'hôte : renvoie la requête avec confirm=true")
    st = await _px(db, factory, conn_id, "get", f"/nodes/{node}/status")
    if not isinstance(st, dict):
        refuse(409, "Le nœud ne répond pas : sa console n'est pas disponible")
    try:
        reply = await _px(db, factory, conn_id, "post", f"/nodes/{node}/termproxy")
    except HTTPException as e:
        audit.record(db, username=user.username, connection_id=conn_id, action="console-open", target=target, status="error", detail=str(e.detail))
        raise
    ok = valid_proxy_reply(reply, "term")
    if ok is None:
        refuse(502, "Réponse inattendue de Proxmox pour la console du nœud")
    port, ticket, pve_user = ok
    sid = SESSIONS.create(owner, Target(conn_id, node, "node", 0, "term", port, ticket, pve_user))
    if sid is None:
        refuse(429, "Trop de consoles demandées sans être ouvertes : réessaie dans quelques secondes")
    audit.record(db, username=user.username, connection_id=conn_id, action="console-open", target=target, status="started",
                 upid=audit.task_upid(reply.get("upid") if isinstance(reply, dict) else None))
    return {"session": sid, "kind": "term", "expires_in": int(SESSION_TTL)}


@router.websocket("/api/console/{session}")
async def console_ws(ws: WebSocket, session: str, factory: Factory = Depends(get_client_factory)):
    """Relais binaire navigateur <-> console Proxmox. Refus **avant** d'accepter (réponse HTTP 403) si l'`Origin`, la session
    Kaji ou l'identifiant ne conviennent pas."""
    if not origin_ok(ws.headers.get("origin"), ws.headers.get("host")) or not _SESSION_ID.fullmatch(session):
        await ws.close(code=1008)
        return
    dbm.get_engine()
    with dbm._SessionLocal() as db:
        found = _session_of(ws, db, enforce=False)
        if found is None or not roles.allowed(found[0].role, "GET", ws.url.path, websocket=True):          # une console = accès complet à la machine : administrateurs seulement
            await ws.close(code=1008)
            return
        username, owner = found[0].username, found[1].id
        target = SESSIONS.take(session, owner)
        if target is None:
            await ws.close(code=1008)
            return
        try:
            if target.upgrade:                                  # le terminal de mise à jour n'existe que pour le ticket root@pam qui l'a demandé
                adm = admin_sessions.get(owner, target.conn_id)
                if not is_root_session(adm):
                    await ws.close(code=1008)
                    return
                client = admin_client(db, factory, target.conn_id, adm)
            else:
                client = factory(**_params(_get_or_404(db, target.conn_id)))
        except HTTPException:
            await ws.close(code=1011)
            return
    is_node = target.gtype == "node"
    label = f"node/{target.node} ({'upgrade' if target.upgrade else target.kind})" if is_node else f"{target.gtype}/{target.vmid}@{target.node} ({target.kind})"
    ws_path = f"/nodes/{target.node}/vncwebsocket" if is_node else f"/nodes/{target.node}/{target.gtype}/{target.vmid}/vncwebsocket"
    idle, longest = ((UPGRADE_IDLE_TIMEOUT, UPGRADE_MAX_DURATION) if target.upgrade else
                     (NODE_IDLE_TIMEOUT, NODE_MAX_DURATION) if is_node else (IDLE_TIMEOUT, MAX_DURATION))
    url, headers, ctx = client.ws_target(ws_path, port=target.port, vncticket=target.ticket)
    await client.aclose()

    if not SESSIONS.acquire(owner):
        await ws.close(code=1013)
        return
    started, reason, up = time.monotonic(), "client", None
    try:
        subs = ws.scope.get("subprotocols") or []
        try:
            up = await websockets.connect(url, additional_headers=headers, ssl=ctx if url.startswith("wss:") else None,
                                          subprotocols=["binary"], max_size=MAX_MESSAGE, open_timeout=10, ping_interval=20, ping_timeout=20)
            if target.kind == "term":
                await up.send(f"{target.pve_user}:{target.ticket}\n")
                first = await asyncio.wait_for(up.recv(), 10)
                if (first.decode() if isinstance(first, bytes) else first)[:2] != "OK":
                    raise RuntimeError("terminal refusé")
        except Exception:                                    # le message d'origine peut contenir l'adresse (donc le ticket) : jamais renvoyé
            reason = "error: Proxmox injoignable ou console refusée"
            await ws.accept(subprotocol="binary" if "binary" in subs else None)
            await ws.close(code=1011)
            return
        await ws.accept(subprotocol="binary" if "binary" in subs else None)
        last = time.monotonic()

        async def to_proxmox() -> str:
            nonlocal last
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    return "client"
                data = msg.get("bytes") if msg.get("bytes") is not None else msg.get("text")
                if data is None:
                    continue
                if len(data) > MAX_MESSAGE:
                    await ws.close(code=1009)
                    return "message trop gros"
                try:
                    await up.send(data)
                except websockets.ConnectionClosed:
                    return "proxmox"
                last = time.monotonic()

        async def to_browser() -> str:
            nonlocal last
            try:
                async for m in up:
                    await (ws.send_bytes(m) if isinstance(m, bytes) else ws.send_text(m))
                    last = time.monotonic()
            except websockets.ConnectionClosed:
                pass
            return "proxmox"

        async def watchdog() -> str:
            while True:
                await asyncio.sleep(WATCHDOG_EVERY)
                now = time.monotonic()
                if now - last > idle:
                    return "inactivité"
                if now - started > longest:
                    return "durée maximale"

        tasks = [asyncio.create_task(f()) for f in (to_proxmox, to_browser, watchdog)]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            first_done = next(iter(done))
            reason = "error: relais interrompu" if first_done.exception() else first_done.result()
        finally:
            for t in tasks:
                t.cancel()
    finally:
        SESSIONS.release(owner)
        # L'audit d'abord : si le gestionnaire est interrompu pendant les fermetures ci-dessous (arrêt du serveur…), la fin de la
        # console est quand même journalisée.
        _audit(username, target.conn_id, "console-close", label, "error" if reason.startswith("error") else "ok",
               f"durée {int(time.monotonic() - started)} s · fin : {reason}")
        if up is not None:
            await up.close()
        try:
            await ws.close()
        except RuntimeError:
            pass                                             # déjà fermé
