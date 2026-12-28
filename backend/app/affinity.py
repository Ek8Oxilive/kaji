"""Règles HA `node-affinity` qui empêchent de vider un nœud : Kaji les met de côté avant de migrer et les remet après (`app/maintenance.py`).

Deux façons, selon le cluster : `disable` (la règle est désactivée) ou, quand un nœud témoin est déclaré et que la règle ne le nomme pas, `restrict` (la règle
reste active mais stricte, sur tous les nœuds SAUF le témoin, sans priorité : la HA ne peut pas l'y placer, et aucun retour automatique ne se déclenche).
Seules les règles mémorisées ici sont remises (`ha_rule_suspensions`, écrit AVANT d'écrire chez Proxmox). Chez Proxmox 9, `disable=0` est ignoré : réactiver,
c'est `delete=disable`. Les règles `resource-affinity` ne sont jamais touchées.
"""
import logging
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, witness
from . import maintenancespec as spec
from .config import get_settings
from .haspec import shape_ha_resources, shape_ha_rules
from .hawrite import RULE, vmid_of
from .models import HaRuleSuspension, MaintenanceRun
from .routers.cluster import Factory, _px, shape_guests, shape_status

log = logging.getLogger("kaji.affinity")

NOT_APPLIED = "Proxmox n'a pas appliqué le changement de la règle HA"
CHANGED = "la règle a été modifiée entre-temps : Kaji ne l'écrase pas tout seul"
UNSAFE = "la remettre maintenant déplacerait des machines"
NOT_READY = "nœud hors ligne ou cluster sans quorum"


def _nodes_text(nodes: list[dict]) -> str:
    return ",".join(n["node"] if n["priority"] is None else f"{n['node']}:{n['priority']}" for n in nodes)


def _node_set(text: str) -> set[str]:
    return {p.partition(":")[0] for p in text.split(",") if p}


async def _read_rules(db, factory, conn_id) -> list[dict]:
    return shape_ha_rules(await _px(db, factory, conn_id, "get", "/cluster/ha/rules"))


async def _rule(db, factory, conn_id, name: str) -> dict | None:
    return next((r for r in await _read_rules(db, factory, conn_id) if r["rule"] == name), None)


class Rules:
    """Pour un aperçu : lit les règles une fois (seulement si une machine est bloquée) et note celles qu'il faudra mettre de côté."""

    def __init__(self, db: Session, factory: Factory, conn_id: int, cluster_nodes: list[str]):
        self.db, self.factory, self.conn_id, self.cluster_nodes = db, factory, conn_id, cluster_nodes
        self._rules: list[dict] | None = None
        self.used: dict[str, set[int]] = {}

    async def rules(self) -> list[dict]:
        if self._rules is None:
            try:
                self._rules = await _read_rules(self.db, self.factory, self.conn_id)
            except HTTPException:
                self._rules = []                      # illisibles : la machine reste, avec la raison habituelle
        return self._rules

    async def unlockable(self, pre: dict, targets: list[str]) -> tuple[dict[str, list[str]], str | None]:
        """`({nœud: [règles]}, refus)` : les nœuds d'accueil que seules des règles de nœud actives ferment.

        Une règle STRICTE qui nomme un autre nœud en ligne ne s'ouvre qu'aux nœuds qu'elle nomme : la mettre de côté n'envoie pas la machine sur un nœud qu'elle exclut."""
        out, refusal = {}, None
        protected = get_settings().protected_vmids
        for node, sids in (pre.get("ha_blocks") or {}).items():
            if node not in targets:
                continue
            found = []
            for sid in sids:
                rule = next((r for r in await self.rules() if r["type"] == "node-affinity" and not r["disable"] and sid in r["resources"]
                             and RULE.fullmatch(r["rule"])), None)
                if rule is None:
                    break
                named = {n["node"] for n in rule["nodes"]}
                if rule["strict"] and node not in named and named & {*pre.get("ha_blocks", {}), *pre.get("allowed_nodes", [])}:
                    break
                if any(vmid_of(s) in protected for s in rule["resources"]):
                    refusal = spec.PROTECTED_RULE
                    break
                found.append(rule["rule"])
            else:
                out[node] = found
        return out, None if out else refusal

    def use(self, names: list[str], vmid: int) -> None:
        for n in names:
            self.used.setdefault(n, set()).add(vmid)

    def planned(self) -> list[dict]:
        """Les règles à mettre de côté, pour l'aperçu."""
        witnesses = witness.witness_nodes(self.db, self.conn_id)
        out = []
        for rule in self._rules or []:
            if rule["rule"] in self.used:
                mode, nodes = _how(rule, self.cluster_nodes, witnesses)
                out.append({"rule": rule["rule"], "mode": mode, "resources": rule["resources"], "vmids": sorted(self.used[rule["rule"]]),
                            "nodes": sorted(_node_set(nodes)) if nodes else []})
        return out


def _how(rule: dict, cluster_nodes: list[str], witnesses: set[str]) -> tuple[str, str | None]:
    named = {n["node"] for n in rule["nodes"]}
    if witnesses & set(cluster_nodes) and not witnesses & named:
        return "restrict", ",".join(sorted(n for n in cluster_nodes if n not in witnesses))
    return "disable", None


# ---------- état en base ----------

def pending(db: Session, conn_id: int | None = None, run_id: int | None = None) -> list[HaRuleSuspension]:
    q = select(HaRuleSuspension).where(HaRuleSuspension.restored_at.is_(None))
    if conn_id is not None:
        q = q.where(HaRuleSuspension.connection_id == conn_id)
    if run_id is not None:
        q = q.where(HaRuleSuspension.run_id == run_id)
    return list(db.scalars(q.order_by(HaRuleSuspension.id)))


def shape(row: HaRuleSuspension) -> dict:
    resources = row.resources.split(",")
    return {"rule": row.rule, "mode": row.mode, "resources": resources, "vmids": [vmid_of(s) for s in resources],
            "nodes": sorted(_node_set(row.applied_nodes or ""))}


def _audit(db, row: HaRuleSuspension, username: str, action: str, status="started", detail=None):
    audit.record(db, username=username, connection_id=row.connection_id, action=f"ha-affinity-{action}", target=row.rule, status=status, detail=detail)


def _done(db, row: HaRuleSuspension, username: str, detail: str):
    row.restored_at, row.error = datetime.now(timezone.utc), None
    db.commit()
    _audit(db, row, username, "restore", detail=detail)


# ---------- écritures ----------

async def suspend(db: Session, factory: Factory, run: MaintenanceRun, name: str, username: str) -> bool:
    """Met UNE règle de côté. Une règle absente, déjà désactivée ou déjà mise de côté n'est ni touchée ni mémorisée."""
    conn_id = run.connection_id
    rule = await _rule(db, factory, conn_id, name)
    for old in (r for r in pending(db, conn_id) if r.rule == name):
        if rule is not None and _applied(old, rule):
            return False                              # toujours de côté : rien à refaire
        _done(db, old, username, "n'était plus de côté")
    if rule is None or rule["type"] != "node-affinity" or rule["disable"]:
        return False
    if any(vmid_of(s) in get_settings().protected_vmids for s in rule["resources"]):
        raise HTTPException(409, spec.PROTECTED_RULE)
    state = shape_status(await _px(db, factory, conn_id, "get", "/cluster/status"))
    mode, nodes = _how(rule, [n["name"] for n in state["nodes"]], witness.witness_nodes(db, conn_id))
    row = HaRuleSuspension(connection_id=conn_id, run_id=run.id, node=run.node, rule=name, mode=mode, resources=",".join(rule["resources"]),
                           previous_nodes=_nodes_text(rule["nodes"]), previous_strict=bool(rule["strict"]), applied_nodes=nodes, created_by=username)
    db.add(row)
    db.commit()                                       # AVANT l'envoi : un arrêt entre les deux ne doit pas faire oublier la règle
    params: dict = {"type": "node-affinity", **({"disable": 1} if mode == "disable" else {"nodes": nodes, "strict": 1})}
    if rule.get("digest"):
        params["digest"] = rule["digest"]
    try:
        await _px(db, factory, conn_id, "put", f"/cluster/ha/rules/{name}", **params)
        after = await _rule(db, factory, conn_id, name)
        if after is None or not _applied(row, after):
            raise HTTPException(502, NOT_APPLIED)
    except HTTPException as e:
        _audit(db, row, username, "suspend", status="error", detail=str(e.detail))
        try:
            after = await _rule(db, factory, conn_id, name)
        except HTTPException:
            after = None                              # doute : la ligne reste, donc signalée
        else:
            if after is None or _original(row, after):
                db.delete(row)
                db.commit()
        raise
    _audit(db, row, username, "suspend", detail="désactivée" if mode == "disable" else f"limitée à {nodes}")
    return True


def _applied(row: HaRuleSuspension, rule: dict) -> bool:
    if row.mode == "disable":
        return bool(rule["disable"])
    return (not rule["disable"] and bool(rule["strict"]) and {n["node"] for n in rule["nodes"]} == _node_set(row.applied_nodes)
            and all(n["priority"] is None for n in rule["nodes"]))


def _original(row: HaRuleSuspension, rule: dict) -> bool:
    if row.mode == "disable":
        return not rule["disable"]
    return bool(rule["strict"]) == row.previous_strict and sorted(_nodes_text(rule["nodes"]).split(",")) == sorted(row.previous_nodes.split(","))


async def restore(db: Session, factory: Factory, row: HaRuleSuspension, username: str, *, force: bool = False) -> bool:
    """Remet UNE règle mémorisée. `False` : elle reste en attente, avec la raison. `force` : demandé par la personne, même si la règle a changé entre-temps."""
    conn_id = row.connection_id
    try:
        rule = await _rule(db, factory, conn_id, row.rule)
        if rule is None:
            _done(db, row, username, "règle supprimée entre-temps")
            return True
        if _original(row, rule):
            _done(db, row, username, "déjà remise")
            return True
        if not force and not _applied(row, rule):
            raise HTTPException(409, CHANGED)
        params: dict = {"type": "node-affinity"}
        if row.mode == "disable":
            params["delete"] = "disable"
        else:
            params.update(nodes=row.previous_nodes, strict=int(row.previous_strict))
        if rule.get("digest"):
            params["digest"] = rule["digest"]
        await _px(db, factory, conn_id, "put", f"/cluster/ha/rules/{row.rule}", **params)
        after = await _rule(db, factory, conn_id, row.rule)
        if after is None or not _original(row, after):
            raise HTTPException(502, NOT_APPLIED)
    except HTTPException as e:
        row.error = str(e.detail)[:300]
        db.commit()
        _audit(db, row, username, "restore", status="error", detail=row.error)
        return False
    _done(db, row, username, "remise comme avant")
    return True


async def restore_all(db: Session, factory: Factory, rows: list[HaRuleSuspension], username: str) -> bool:
    results = [await restore(db, factory, row, username) for row in rows]
    return all(results)


def moves_nothing(row: HaRuleSuspension, guests: list[dict], resources: list[dict], online: set[str]) -> bool:
    """Remettre la règle déclencherait-il un déplacement par la HA ? (priorité la plus haute en ligne, `failback`, règle stricte)."""
    prio = {}
    for part in row.previous_nodes.split(","):
        name, _, p = part.partition(":")
        prio[name] = int(p) if p else 0
    if not row.previous_strict:
        for n in online:
            prio.setdefault(n, -1)
    open_ = {n: p for n, p in prio.items() if n in online}
    for sid in row.resources.split(","):
        guest = next((g for g in guests if g["vmid"] == vmid_of(sid)), None)
        if guest is None:
            continue
        if not open_:
            return False
        if open_.get(guest["node"]) == max(open_.values()):
            continue
        failback = next((r["failback"] for r in resources if r["sid"] == sid), None)
        if failback is False and guest["node"] in open_:
            continue
        return False
    return True


async def restore_if_safe(db: Session, factory: Factory, conn_id: int, rows: list[HaRuleSuspension], username: str) -> None:
    """Remet les règles dont la remise ne déplace rien, nœud revenu et cluster avec quorum ; les autres restent signalées, avec la raison."""
    for row in rows:
        try:
            state = shape_status(await _px(db, factory, conn_id, "get", "/cluster/status"))
            online = {n["name"] for n in state["nodes"] if n["online"]}
            guests = shape_guests(await _px(db, factory, conn_id, "get", "/cluster/resources", type="vm"))
            resources = shape_ha_resources(await _px(db, factory, conn_id, "get", "/cluster/ha/resources"))
        except HTTPException as e:
            why = str(e.detail)
        else:
            why = NOT_READY if state["quorate"] is False or row.node not in online else None if moves_nothing(row, guests, resources, online) else UNSAFE
        if why is None:
            await restore(db, factory, row, username)
        else:
            row.error = why[:300]
            db.commit()
