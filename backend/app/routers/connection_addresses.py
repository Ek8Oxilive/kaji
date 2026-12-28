"""Adresses de secours d'une connexion (#668) : lister, proposer les nœuds, vérifier, ajouter, tester, retirer. Réservé aux administrateurs de Kaji (`roles.py`).

Le jeton ne part que vers une adresse **prouvée** : le certificat qu'elle présente (la poignée de main TLS prouve qu'elle en détient la clé) doit être celui d'un nœud
du cluster, lu par l'API à travers la connexion déjà en place. Il est alors épinglé pour cette adresse. Vérifier une adresse n'envoie ni jeton ni mot de passe.
"""
import asyncio
import re
import ssl

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, StrictBool, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import addresses, audit, failover
from ..db import get_db
from ..deps import get_client_factory
from ..models import AdminUser, Connection, ConnectionAddress
from ..tlspin import FINGERPRINT, describe, fetch_der, pem_of_der
from .actions import NODE
from .auth import current_user
from .cluster import Factory, _px
from .connections import _HOST, _get_or_404, _params, probe

router = APIRouter(prefix="/api/connections/{conn_id}/addresses", tags=["connection-addresses"], dependencies=[Depends(current_user)])

NODE_CERT_FILES = ("pve-ssl.pem", "pveproxy-ssl.pem")            # ceux que pveproxy présente ; jamais l'autorité du cluster


class Address(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=8006, ge=1, le=65535)

    @field_validator("host")
    @classmethod
    def _valid_host(cls, v: str) -> str:
        v = v.strip()
        if not _HOST.fullmatch(v):
            raise ValueError("Hôte invalide : indique seulement une IP ou un nom d'hôte")
        return v


class AddBody(Address):
    fingerprint: str = Field(pattern=FINGERPRINT.pattern, description="Empreinte vue à la vérification")
    confirm: StrictBool = False


async def _presented(host: str, port: int) -> tuple[bytes, dict] | None:
    try:
        der = await asyncio.to_thread(fetch_der, host, port)
        return der, describe(der)
    except (OSError, ssl.SSLError, ValueError):
        return None


async def _node_of(db: Session, factory: Factory, conn_id: int, fingerprint: str) -> str | None:
    """Le nœud du cluster dont pveproxy présente ce certificat, ou `None`. 502 si aucun certificat de nœud n'a pu être lu (rien à comparer)."""
    nodes = await _px(db, factory, conn_id, "get", "/nodes")
    names = [n["node"] for n in nodes if isinstance(n, dict) and isinstance(n.get("node"), str) and n.get("status") != "offline"] if isinstance(nodes, list) else []
    read = False
    for name in names:
        if not _is_node(name):
            continue
        try:
            certs = await _px(db, factory, conn_id, "get", f"/nodes/{name}/certificates/info")
        except HTTPException:
            continue
        for c in certs if isinstance(certs, list) else []:
            if isinstance(c, dict) and c.get("filename") in NODE_CERT_FILES:
                read = True
                if str(c.get("fingerprint", "")).upper() == fingerprint:
                    return name
    if not read:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Impossible de lire les certificats des nœuds : l'adresse ne peut pas être vérifiée")
    return None


def _is_node(name: str) -> bool:
    return re.fullmatch(NODE, name) is not None


def _view(db: Session, c: Connection) -> dict:
    rows = addresses.stored(db, c)
    state = failover.state_of(c.id, c.host, c.port)
    current = state.current if any((a.host, a.port) == state.current for a in rows) else None
    return {
        "max": addresses.MAX_ADDRESSES,
        "primary": {"host": c.host, "port": c.port, "current": current is None, "problem": state.problems.get((c.host, c.port))},
        "addresses": [{"id": a.id, "host": a.host, "port": a.port, "node": a.node, "fingerprint": a.tls_fingerprint,
                       "current": current == (a.host, a.port), "problem": state.problems.get((a.host, a.port))} for a in rows],
    }


@router.get("")
def list_addresses(conn_id: int, db: Session = Depends(get_db)):
    """L'adresse principale, les adresses de secours, celle en cours et le dernier problème vu sur chacune. Aucun appel à Proxmox."""
    return _view(db, _get_or_404(db, conn_id))


@router.get("/suggestions")
async def suggestions(conn_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """Les adresses des nœuds vues par le cluster (`/cluster/status`, réseau corosync) : une proposition, rien n'est ajouté."""
    c = _get_or_404(db, conn_id)
    items = await _px(db, factory, conn_id, "get", "/cluster/status")
    taken = {c.host, *(a.host for a in addresses.stored(db, c))}
    out = []
    for n in items if isinstance(items, list) else []:
        ip = n.get("ip") if isinstance(n, dict) and n.get("type") == "node" else None
        if isinstance(ip, str) and _HOST.fullmatch(ip) and ip not in taken:
            out.append({"node": str(n.get("name", ""))[:100], "host": ip, "port": c.port})
    return out


@router.post("/check")
async def check(body: Address, conn_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """Ce que l'adresse présente et le nœud auquel cela correspond. Rien n'est écrit, aucun jeton n'est envoyé à cette adresse."""
    _get_or_404(db, conn_id)
    got = await _presented(body.host, body.port)
    if got is None:
        return {"reachable": False, "node": None}
    shown = got[1]
    return {"reachable": True, "node": await _node_of(db, factory, conn_id, shown["fingerprint"]), **shown}


@router.post("", status_code=status.HTTP_201_CREATED)
async def add(body: AddBody, conn_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory), user: AdminUser = Depends(current_user)):
    """Ajoute l'adresse (ou renouvelle son certificat épinglé) après confirmation, si son certificat est toujours celui vu et celui d'un nœud du cluster."""
    c = _get_or_404(db, conn_id)
    target = f"connexion/{c.name} {failover.netloc(body.host, body.port)}"

    def refuse(code: int, msg: str):
        audit.record(db, username=user.username, connection_id=c.id, action="connection-address-add", target=target, status="error", detail=msg)
        raise HTTPException(code, msg)

    if not body.confirm:
        refuse(400, "Confirmation requise (renvoie la requête avec confirm=true) : le jeton de la connexion pourra être envoyé à cette adresse")
    if (body.host.lower(), body.port) == (c.host.lower(), c.port):
        refuse(409, "C'est déjà l'adresse principale de la connexion")
    rows = addresses.stored(db, c)
    existing = next((a for a in rows if (a.host.lower(), a.port) == (body.host.lower(), body.port)), None)
    if existing is None and len(rows) >= addresses.MAX_ADDRESSES:
        refuse(409, "Nombre maximal d'adresses de secours atteint")
    got = await _presented(body.host, body.port)
    if got is None:
        refuse(502, "Adresse injoignable : impossible de lire son certificat")
    der, shown = got
    if shown["fingerprint"] != body.fingerprint:
        refuse(409, "Le certificat présenté n'est plus celui que tu as vu : vérifie de nouveau l'adresse")
    node = await _node_of(db, factory, conn_id, shown["fingerprint"])
    if node is None:
        refuse(409, "Ce certificat n'est celui d'aucun nœud de ce cluster : adresse refusée")
    row = existing or db.scalars(select(ConnectionAddress).where(ConnectionAddress.conn_id == c.id, ConnectionAddress.host == body.host,
                                                                 ConnectionAddress.port == body.port)).first() or ConnectionAddress(conn_id=c.id, host=body.host, port=body.port)
    row.for_host, row.for_port, row.node, row.tls_cert_pem = c.host, c.port, node, pem_of_der(der)
    db.add(row)
    db.commit()
    failover.state_of(c.id, c.host, c.port).problems.pop((row.host, row.port), None)
    audit.record(db, username=user.username, connection_id=c.id, action="connection-address-add", target=target, status="started",
                 detail=f"nœud {node}, empreinte {shown['fingerprint']}")
    return _view(db, c)


def _row(db: Session, c: Connection, address_id: int) -> ConnectionAddress:
    row = next((a for a in addresses.stored(db, c) if a.id == address_id), None)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Adresse introuvable")
    return row


@router.delete("/{address_id}")
def remove(conn_id: int, address_id: int, confirm: bool = Query(default=False), db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    c = _get_or_404(db, conn_id)
    row = _row(db, c, address_id)
    target = f"connexion/{c.name} {failover.netloc(row.host, row.port)}"
    if not confirm:
        audit.record(db, username=user.username, connection_id=c.id, action="connection-address-remove", target=target, status="error", detail="confirmation absente")
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Confirmation requise (renvoie la requête avec confirm=true)")
    db.delete(row)
    db.commit()
    failover.forget(c.id)
    audit.record(db, username=user.username, connection_id=c.id, action="connection-address-remove", target=target, status="started")
    return _view(db, c)


@router.post("/{address_id}/test")
async def test_address(conn_id: int, address_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """Appelle `/version` sur CETTE adresse seulement, avec le jeton de la connexion et le certificat épinglé de l'adresse."""
    c = _get_or_404(db, conn_id)
    row = _row(db, c, address_id)
    params = _params(c)
    params.pop("failover", None)
    result = await probe(factory, **{**params, "host": row.host, "port": row.port, "pinned_cert": row.tls_cert_pem})
    if not result["ok"]:
        got = await _presented(row.host, row.port)
        if got is not None and got[1]["fingerprint"] != row.tls_fingerprint:
            result["error"] = "Le certificat présenté n'est plus celui épinglé pour cette adresse : retire-la et vérifie-la de nouveau"
    return result
