"""Nœud « témoin » (vote seulement) : un réglage de Kaji, par connexion, qui interdit d'y PLACER une machine depuis Kaji.

La garde est posée au point de passage unique des écritures vers Proxmox (`routers/cluster.py::_px`) : elle reconnaît, à la méthode, au chemin et aux
paramètres, les appels qui mettent une machine (ou sa copie répliquée, ou une règle HA) sur un nœud. Ce réglage ne concerne QUE Kaji : Proxmox, la HA et
les autres outils peuvent toujours y placer des machines.
"""
import re

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import WitnessNode

REASON = "nœud témoin (vote seulement)"
REFUSAL = "Nœud témoin (vote seulement) : Kaji n'y place aucune machine"

_N = r"[^/]+"
_CREATE = re.compile(rf"/nodes/({_N})/(?:qemu|lxc)")                                   # création et restauration
_CLONE = re.compile(rf"/nodes/({_N})/(?:qemu|lxc)/\d+/clone")
_TARGET = re.compile(rf"/nodes/{_N}/(?:(?:qemu|lxc)/\d+/migrate|migrateall)|/cluster/replication")
_HA_MOVE = re.compile(rf"/cluster/ha/resources/{_N}/(?:migrate|relocate)")
_HA_RULE = re.compile(rf"/cluster/ha/rules(?:/{_N})?")


def placed_on(method: str, path: str, params: dict) -> list[str]:
    """Nœuds sur lesquels cet appel Proxmox placerait une machine (liste vide : l'appel ne place rien)."""
    if method not in ("post", "put"):
        return []
    if _HA_RULE.fullmatch(path):
        return [n.partition(":")[0] for n in str(params.get("nodes") or "").split(",") if n]
    if method != "post":
        return []
    if m := _CREATE.fullmatch(path):
        return [m[1]]
    if m := _CLONE.fullmatch(path):
        return [str(params.get("target") or m[1])]
    if _TARGET.fullmatch(path):
        return [str(params.get("target") or "")]
    if _HA_MOVE.fullmatch(path):
        return [str(params.get("node") or "")]
    return []


def witness_nodes(db: Session, conn_id: int) -> set[str]:
    return set(db.scalars(select(WitnessNode.node).where(WitnessNode.connection_id == conn_id)).all())


def refuse_if_witness(db: Session, conn_id: int, nodes) -> None:
    """409 si l'un des nœuds est un témoin de cette connexion."""
    nodes = {n for n in nodes if n}
    if nodes and nodes & witness_nodes(db, conn_id):
        raise HTTPException(status.HTTP_409_CONFLICT, REFUSAL)     # message exact : l'interface le traduit
