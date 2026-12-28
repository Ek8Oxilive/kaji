"""Migration d'une VM ou d'un LXC vers un autre nœud du cluster."""
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from .. import audit, witness
from ..db import get_db
from ..haspec import SID
from ..deps import get_client_factory
from ..models import AdminUser
from ..vmspec import STORAGE
from .actions import NODE
from .auth import current_user
from .cluster import Factory, _px

router = APIRouter(tags=["migrate"], dependencies=[Depends(current_user)])
BASE = "/api/connections/{conn_id}/guests/{node}/{gtype}/{vmid}/migrate"


class MigrateBody(BaseModel):
    target_node: str
    online: bool = Field(default=False, description="VM en marche : migration à chaud. LXC en marche : arrêt, migration, redémarrage.")
    with_local_disks: bool = Field(default=False, description="VM en marche : copier aussi les disques locaux")
    target_storage: str | None = Field(default=None, description="Stockage de destination pour les disques locaux")
    confirm: bool = False

    @field_validator("target_node")
    @classmethod
    def _node(cls, v):
        if not re.fullmatch(NODE, v):
            raise ValueError("Nom de nœud invalide")
        return v

    @field_validator("target_storage")
    @classmethod
    def _storage(cls, v):
        if v is not None and not STORAGE.fullmatch(v):
            raise ValueError("Nom de stockage invalide")
        return v


def _node_affinity_only(reasons) -> list[str]:
    """Les ressources HA qui bloquent ce nœud, si la SEULE raison est une règle d'affinité de nœud ; sinon `[]` (rien que Kaji puisse lever)."""
    if not isinstance(reasons, dict) or any(v for k, v in reasons.items() if k != "blocking-ha-resources"):
        return []
    blocking = reasons.get("blocking-ha-resources")
    if not isinstance(blocking, list) or not blocking:
        return []
    if any(not isinstance(b, dict) or b.get("cause") != "node-affinity" or not SID.fullmatch(str(b.get("sid"))) for b in blocking):
        return []
    return [b["sid"] for b in blocking]


def shape_preflight(raw: dict | None, source: str, online_nodes: list[str]) -> dict:
    """Vérifications préalables de Proxmox, ou repli (tous les autres nœuds en ligne) si elles sont indisponibles."""
    if isinstance(raw, dict) and "allowed-nodes" in raw:           # conteneurs : mêmes champs que les VM, avec des tirets
        raw = {**raw, "allowed_nodes": raw["allowed-nodes"], "not_allowed_nodes": raw.get("not-allowed-nodes")}
    if not isinstance(raw, dict) or "allowed_nodes" not in raw:
        return {"preflight": False, "ha_blocks": {}, "running": None, "allowed_nodes": [n for n in online_nodes if n != source],
                "not_allowed": [], "local_disks": [], "local_resources": [],
                "local_cdroms": [], "bind_mounts": [], "devices": []}
    def reasons_of(v: dict | None) -> list[str]:
        v = v or {}
        out = [f"stockage indisponible : {st}" for st in v.get("unavailable_storages", []) or []]
        if v.get("unavailable-resources") or v.get("unavailable_resources"):
            out.append("ressources locales non transférables")
        for b in v.get("blocking-ha-resources") or []:
            if isinstance(b, dict):
                rule = "règle d'affinité entre ressources" if b.get("cause") == "resource-affinity" else "règle d'affinité de nœud"
                out.append(f"la HA bloque ce nœud ({b.get('sid')}, {rule})")
        if v.get("guest-identity-unsupported"):
            out.append("identité de la machine non prise en charge par ce nœud")
        known = ("unavailable_storages", "unavailable-resources", "unavailable_resources", "blocking-ha-resources", "guest-identity-unsupported")
        out += [f"{k}" for k, val in v.items() if val and k not in known]
        return out

    allowed = [n for n in raw.get("allowed_nodes", []) if n != source]
    refused = {n: reasons_of(v) for n, v in sorted((raw.get("not_allowed_nodes") or {}).items())}
    ha_blocks = {n: sids for n, v in (raw.get("not_allowed_nodes") or {}).items() if n != source and (sids := _node_affinity_only(v))}
    # Un nœud à la fois autorisé et « refusé » sans aucune raison n'est pas refusé : on ne garde que les refus motivés.
    allowed = sorted(n for n in allowed if not refused.get(n))
    not_allowed = [{"node": n, "reasons": r} for n, r in refused.items() if r and n != source]
    return {"preflight": True, "running": bool(raw.get("running")), "ha_blocks": ha_blocks,
            "allowed_nodes": allowed, "not_allowed": not_allowed,
            "local_disks": [{"volid": d.get("volid"), "size": d.get("size")} for d in raw.get("local_disks", []) if not d.get("cdrom")],
            "local_resources": list(raw.get("local_resources", [])),
            # Comme l'interface de Proxmox : un CD/DVD local (ISO, lecteur physique) empêche la migration, pas un disque cloud-init.
            "local_cdroms": [str(d.get("volid")) for d in raw.get("local_disks", []) if d.get("cdrom") and "cloudinit" not in str(d.get("volid"))],
            "bind_mounts": [], "devices": []}


def migrate_params(gtype: str, running: bool, target: str, with_local_disks: bool = False, target_storage: str | None = None) -> dict:
    """Paramètres exacts envoyés à `POST …/migrate` : à chaud pour une VM en marche, avec redémarrage pour un conteneur en marche (partagé avec le mode maintenance)."""
    params: dict = {"target": target}
    if running and gtype == "qemu":
        params["online"] = 1
        if with_local_disks:
            params["with-local-disks"] = 1
    if running and gtype == "lxc":
        params["restart"] = 1
    if target_storage:
        params["targetstorage"] = target_storage
    return params


def without_witnesses(out: dict, witnesses: set[str], source: str, nodes: list[str]) -> dict:
    """Les nœuds témoins ne sont jamais proposés : ils passent parmi les refusés, avec la raison."""
    hit = sorted(witnesses & set(nodes) - {source})
    if not hit:
        return out
    return {**out, "allowed_nodes": [n for n in out["allowed_nodes"] if n not in hit],
            "not_allowed": [x for x in out["not_allowed"] if x["node"] not in hit] + [{"node": n, "reasons": [witness.REASON]} for n in hit]}


def lxc_local(config) -> dict:
    """Ce que la configuration d'un conteneur lie à son nœud : montages de dossiers de l'hôte non partagés, périphériques transmis."""
    cfg = config if isinstance(config, dict) else {}
    binds = [k for k, v in cfg.items() if re.fullmatch(r"mp\d+", k) and str(v).removeprefix("volume=").startswith("/")
             and "shared=1" not in str(v).split(",")]
    return {"bind_mounts": sorted(binds), "devices": sorted(k for k in cfg if re.fullmatch(r"dev\d+", k))}


@router.get(BASE)
async def preflight(conn_id: int, node: str = Path(pattern=NODE), gtype: Literal["qemu", "lxc"] = Path(),
                    vmid: int = Path(ge=100, le=999999999), db: Session = Depends(get_db),
                    factory: Factory = Depends(get_client_factory)):
    """Nœuds possibles, disques locaux et ressources qui bloquent la migration."""
    try:
        raw = await _px(db, factory, conn_id, "get", f"/nodes/{node}/{gtype}/{vmid}/migrate")
    except HTTPException:
        raw = None                                  # vérifications indisponibles (version, droits) : repli
    nodes = await _px(db, factory, conn_id, "get", "/nodes")
    out = shape_preflight(raw, node, [n["node"] for n in nodes if n.get("status") == "online"])
    if gtype == "lxc":
        try:
            out.update(lxc_local(await _px(db, factory, conn_id, "get", f"/nodes/{node}/lxc/{vmid}/config")))
        except HTTPException:
            pass                                    # configuration illisible : Proxmox refusera lui-même à la migration
    return without_witnesses(out, witness.witness_nodes(db, conn_id), node, [n["node"] for n in nodes])


@router.post(BASE, status_code=status.HTTP_202_ACCEPTED)
async def migrate(body: MigrateBody, conn_id: int, node: str = Path(pattern=NODE), gtype: Literal["qemu", "lxc"] = Path(),
                  vmid: int = Path(ge=100, le=999999999), db: Session = Depends(get_db),
                  factory: Factory = Depends(get_client_factory), user: AdminUser = Depends(current_user)):
    """Migre la machine. Une machine en marche exige `confirm` (coupure ou migration à chaud)."""
    target = f"{gtype}/{vmid}@{node}"

    def log(st, detail=None, upid=None):
        audit.record(db, username=user.username, connection_id=conn_id, action="migrate", target=target, status=st, detail=detail, upid=upid)

    def refuse(msg, code):
        log("error", msg)
        raise HTTPException(code, msg)

    async def px(method, path, **kw):
        try:
            return await _px(db, factory, conn_id, method, path, **kw)
        except HTTPException as e:
            log("error", str(e.detail))
            raise

    if body.target_node == node:
        refuse("La machine est déjà sur ce nœud", 422)
    if body.target_storage and gtype == "lxc":
        refuse("Le stockage de destination ne s'applique qu'aux VM", 422)
    if body.with_local_disks and gtype == "lxc":
        refuse("L'option « disques locaux » ne concerne que les VM", 422)
    current = await px("get", f"/nodes/{node}/{gtype}/{vmid}/status/current")
    running = (current or {}).get("status") == "running"
    if running and not body.confirm:
        refuse("La machine est en marche : la migration la coupe (LXC) ou la déplace à chaud (VM). Renvoie la requête avec {\"confirm\": true}", 400)
    if running and gtype == "qemu" and not body.online:
        refuse("Une VM en marche ne peut migrer qu'à chaud (online=true) ; éteins-la pour une migration à froid", 422)

    params = migrate_params(gtype, running, body.target_node, body.with_local_disks, body.target_storage)
    upid = await px("post", f"/nodes/{node}/{gtype}/{vmid}/migrate", **params)
    log("started", f"-> {body.target_node}" + (" · à chaud" if params.get("online") else " · avec redémarrage" if params.get("restart") else "")
        + (f" · stockage {body.target_storage}" if body.target_storage else ""), upid=upid if isinstance(upid, str) else None)
    return {"upid": upid, "node": node, "target_node": body.target_node}
