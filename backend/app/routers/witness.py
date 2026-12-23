"""Désigner des nœuds témoins (vote seulement) pour une connexion. Lecture : tout compte de Kaji sans périmètre ; écriture : administrateurs (`app/roles.py`).

Ne modifie RIEN chez Proxmox : le réglage vit dans la base de Kaji (`app/witness.py` porte la garde). Réversible et audité.
"""
import asyncio

from fastapi import APIRouter, Depends, HTTPException, Path, status
from pydantic import BaseModel
from sqlalchemy import delete
from sqlalchemy.orm import Session

from .. import audit
from ..db import get_db
from ..deps import get_client_factory
from ..models import AdminUser, WitnessNode
from ..witness import witness_nodes
from .actions import NODE
from .auth import current_user
from .cluster import Factory, _px, shape_guests, shape_status
from .connections import _get_or_404

router = APIRouter(prefix="/api/connections/{conn_id}/witness-nodes", tags=["witness"], dependencies=[Depends(current_user)])

_LOCK = asyncio.Lock()          # « il reste un nœud qui n'est pas témoin » : lu puis écrit sans qu'une autre demande s'intercale


class Mark(BaseModel):
    confirm: bool = False


@router.get("")
def list_witnesses(conn_id: int, db: Session = Depends(get_db)):
    _get_or_404(db, conn_id)
    return {"nodes": sorted(witness_nodes(db, conn_id))}


@router.put("/{node}")
async def set_witness(body: Mark, conn_id: int, node: str = Path(pattern=NODE), db: Session = Depends(get_db),
                      factory: Factory = Depends(get_client_factory), user: AdminUser = Depends(current_user)):
    """Désigne le nœud témoin. Refusé s'il ne resterait aucun autre nœud ; s'il porte déjà des machines, `confirm` est exigé (elles restent en place)."""
    _get_or_404(db, conn_id)

    def log(st, detail=None):
        audit.record(db, username=user.username, connection_id=conn_id, action="witness-set", target=f"node/{node}", status=st, detail=detail)

    def refuse(msg, code):
        log("error", msg)
        raise HTTPException(code, msg)

    async with _LOCK:
        try:
            cluster = shape_status(await _px(db, factory, conn_id, "get", "/cluster/status"))
            guests = shape_guests(await _px(db, factory, conn_id, "get", "/cluster/resources", type="vm"), node)
        except HTTPException as e:
            refuse(str(e.detail), e.status_code)
        names = {n["name"] for n in cluster["nodes"]}
        if node not in names:
            refuse("Nœud inconnu du cluster", status.HTTP_404_NOT_FOUND)
        current = witness_nodes(db, conn_id)
        if node in current:
            return {"nodes": sorted(current), "guests": len(guests)}
        if not names - current - {node}:
            refuse("Impossible : au moins un nœud doit rester capable de porter des machines", status.HTTP_409_CONFLICT)
        if guests and not body.confirm:
            refuse("Ce nœud porte déjà des machines : elles y restent. Confirme pour le désigner témoin quand même", status.HTTP_409_CONFLICT)
        db.add(WitnessNode(connection_id=conn_id, node=node))
        db.commit()
    log("started", "désigné témoin" + (f" · {len(guests)} machine(s) déjà présentes" if guests else ""))
    return {"nodes": sorted(witness_nodes(db, conn_id)), "guests": len(guests)}


@router.delete("/{node}")
def unset_witness(conn_id: int, node: str = Path(pattern=NODE), db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Retire le témoin (possible même si le nœud n'existe plus ou si le cluster est injoignable)."""
    _get_or_404(db, conn_id)
    found = node in witness_nodes(db, conn_id)
    if found:
        db.execute(delete(WitnessNode).where(WitnessNode.connection_id == conn_id, WitnessNode.node == node))
        db.commit()
    audit.record(db, username=user.username, connection_id=conn_id, action="witness-unset", target=f"node/{node}",
                 status="started" if found else "error", detail="n'est plus témoin" if found else "n'était pas témoin")
    if not found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ce nœud n'est pas témoin")
    return {"nodes": sorted(witness_nodes(db, conn_id))}
