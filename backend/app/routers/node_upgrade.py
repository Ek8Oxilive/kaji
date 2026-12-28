"""Mises à jour des nœuds : vue d'ensemble, puis mise à jour d'un nœud dans le terminal `pveupgrade` de Proxmox.

Proxmox n'installe rien par son API : son interface ouvre `termproxy` avec `cmd=upgrade`, honoré pour le seul utilisateur `root@pam`. Kaji
exige donc une session administrateur ouverte **par mot de passe** avec ce compte (ticket en mémoire, mot de passe jamais gardé), et ne
demande ce terminal qu'après avoir vérifié lui-même que **toutes** les machines du nœud sont arrêtées. Jamais de redémarrage automatique.
"""
import asyncio

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import audit
from ..adminsession import sessions as admin_sessions
from ..config import get_settings
from ..consolespec import SESSION_TTL, Target, valid_proxy_reply
from ..db import get_db
from ..deps import get_client_factory
from ..models import AdminUser
from ..systemspec import shape_updates
from ..upgradespec import ROOT, blockers, is_root_session, reboot_advised
from .actions import NODE
from .admin_session import admin_client
from .auth import _session_of, current_user
from .cluster import Factory, _get_or_404, _params, http_error, shape_status
from . import console

router = APIRouter(prefix="/api/connections/{conn_id}", tags=["node-upgrade"], dependencies=[Depends(current_user)])

NEED_ROOT = "Ouvre une session administrateur par mot de passe avec root@pam : Proxmox réserve la mise à jour d'un nœud à ce compte"


class UpgradeBody(BaseModel):
    confirm: bool = False
    type_name: str | None = Field(default=None, max_length=80, description="Nom exact du nœud, retapé")


async def _read(client, path: str):
    """`(état, données)` : `ok`, `forbidden` ou `error`."""
    try:
        return "ok", await client.get(path)
    except httpx.HTTPStatusError as e:
        return ("forbidden" if e.response.status_code == 403 else "error"), None
    except httpx.HTTPError:
        return "error", None


async def _node_updates(client, name: str, online: bool) -> dict:
    if not online:
        return {"node": name, "online": False, "state": "offline", "packages": [], "reboot_advised": None}
    (state, updates), (_, versions) = await asyncio.gather(_read(client, f"/nodes/{name}/apt/update"), _read(client, f"/nodes/{name}/apt/versions"))
    if state == "ok" and not isinstance(updates, list):
        state = "error"
    return {"node": name, "online": True, "state": state, "packages": shape_updates(updates) if state == "ok" else [],
            "reboot_advised": reboot_advised(versions)}


@router.get("/updates")
async def updates(conn_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """Paquets à mettre à jour, nœud par nœud (liste du dernier `apt update`). Un nœud illisible n'empêche pas les autres."""
    client = factory(**_params(_get_or_404(db, conn_id)))
    try:
        cluster = shape_status(await client.get("/cluster/status"))
        nodes = [n for n in cluster.get("nodes") or [] if isinstance(n.get("name"), str)]
        rows = await asyncio.gather(*(_node_updates(client, n["name"], bool(n.get("online"))) for n in nodes))
    except httpx.HTTPError as e:
        raise http_error(e) from None
    finally:
        await client.aclose()
    return sorted(rows, key=lambda r: r["node"])


async def _blocking(client, node: str) -> list[dict]:
    """Les machines non arrêtées du nœud. Refuse (409, 502) dès que le nœud ou ses listes ne sont pas lisibles avec certitude."""
    unreadable = "Machines du nœud illisibles : mise à jour refusée par précaution"
    try:
        cluster = shape_status(await client.get("/cluster/status"))
        if not any(n.get("name") == node and n.get("online") for n in cluster.get("nodes") or []):
            raise HTTPException(409, "Nœud inconnu ou hors ligne : mise à jour refusée")
        found = blockers(await client.get(f"/nodes/{node}/qemu"), await client.get(f"/nodes/{node}/lxc"))
    except httpx.HTTPError as e:
        raise HTTPException(http_error(e).status_code, unreadable) from None
    if found is None:
        raise HTTPException(502, unreadable)
    return found


async def _ha_guests(client) -> set[int] | None:
    """Les machines gérées par la HA (`hastate` de `/cluster/resources`) ; `None` si illisible : on ne dit jamais « hors HA » sans preuve."""
    state, rows = await _read(client, "/cluster/resources")
    if state != "ok" or not isinstance(rows, list):
        return None
    return {r.get("vmid") for r in rows if isinstance(r, dict) and r.get("hastate")}


def _client(db: Session, factory: Factory, conn_id: int, adm):
    """Avec la session root@pam, la liste des machines est complète ; avec le jeton (aperçu seulement), elle dépend de ses droits."""
    conn = _get_or_404(db, conn_id)
    return admin_client(db, factory, conn_id, adm) if is_root_session(adm) else factory(**_params(conn))


@router.get("/nodes/{node}/upgrade")
async def upgrade_check(request: Request, conn_id: int, node: str = Path(pattern=NODE), db: Session = Depends(get_db),
                        factory: Factory = Depends(get_client_factory)):
    """Ce qui empêche la mise à jour, et si la session root@pam est ouverte. Lecture seule."""
    found = _session_of(request, db)
    adm = admin_sessions.get(found[1].id if found else "", conn_id)
    client = _client(db, factory, conn_id, adm)
    try:
        kept = get_settings().protected_vmids                        # dont le conteneur de Kaji : migré à part, jamais en groupe
        found = await _blocking(client, node)
        ha = await _ha_guests(client) if found else set()
        found = [{**g, "protected": g["vmid"] in kept, "ha": None if ha is None else g["vmid"] in ha} for g in found]
        return {"node": node, "blockers": found, "root_session": is_root_session(adm)}
    finally:
        await client.aclose()


@router.post("/nodes/{node}/upgrade")
async def upgrade(body: UpgradeBody, request: Request, conn_id: int, node: str = Path(pattern=NODE), db: Session = Depends(get_db),
                  factory: Factory = Depends(get_client_factory), user: AdminUser = Depends(current_user)):
    """Refuse tant qu'une machine n'est pas arrêtée, puis renvoie l'identifiant à usage unique du terminal de mise à jour
    (WebSocket `/api/console/{session}`)."""
    found = _session_of(request, db)
    owner = found[1].id if found else ""

    def fail(code: int, msg: str, detail: str | None = None):
        audit.record(db, username=user.username, connection_id=conn_id, action="node-upgrade", target=f"node/{node}",
                     status="error", detail=detail or msg)
        raise HTTPException(code, msg)

    _get_or_404(db, conn_id)
    adm = admin_sessions.get(owner, conn_id)
    if not body.confirm or body.type_name != node:
        fail(400, "Confirme la mise à jour et retape le nom exact du nœud")
    if not is_root_session(adm):
        fail(403, NEED_ROOT)
    client = _client(db, factory, conn_id, adm)
    try:
        try:
            blocking = await _blocking(client, node)
        except HTTPException as e:
            fail(e.status_code, str(e.detail))
        if blocking:
            fail(409, "Des machines ne sont pas arrêtées sur ce nœud : migre-les ou arrête-les d'abord",
                 "machine(s) non arrêtée(s) : " + ", ".join(str(g["vmid"]) for g in blocking[:40]))
        try:
            reply = await client.post(f"/nodes/{node}/termproxy", cmd="upgrade")
        except httpx.HTTPError as e:
            err = http_error(e)
            fail(err.status_code, str(err.detail))
    finally:
        await client.aclose()
    ok = valid_proxy_reply(reply, "term")
    if ok is None or ok[2] != ROOT:
        fail(502, "Réponse inattendue de Proxmox pour le terminal de mise à jour")
    port, ticket, pve_user = ok
    sid = console.SESSIONS.create(owner, Target(conn_id, node, "node", 0, "term", port, ticket, pve_user, upgrade=True))
    if sid is None:
        fail(429, "Trop de consoles demandées sans être ouvertes : réessaie dans quelques secondes")
    audit.record(db, username=user.username, connection_id=conn_id, action="node-upgrade", target=f"node/{node}", status="started",
                 detail="terminal de mise à jour demandé (toutes les machines arrêtées)")
    return {"node": node, "session": sid, "kind": "term", "expires_in": int(SESSION_TTL)}
