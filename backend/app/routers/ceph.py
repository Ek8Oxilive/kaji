"""Ceph en LECTURE SEULE : état et santé, moniteurs, gestionnaires, OSD, pools, CephFS, configuration, journal.

Aucune écriture, aucune route autre que GET. Si Ceph n'est pas installé (Proxmox répond 500 « binary not installed »), la
réponse est un 200 clair `{"installed": false, "message": …}` et non une erreur brute.
"""
import re

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..cephspec import (shape_conf_db, shape_conf_raw, shape_fs, shape_log, shape_mgrs, shape_mons, shape_osds,
                        shape_pools, shape_rules, shape_status)
from ..db import get_db
from ..deps import get_client_factory
from .actions import NODE
from .auth import current_user
from .cluster import Factory, _px, http_error
from .connections import _get_or_404, _params

router = APIRouter(prefix="/api/connections/{conn_id}/ceph", tags=["ceph"], dependencies=[Depends(current_user)])

NOT_INSTALLED = {"installed": False, "message": "Ceph n'est pas installé sur ce cluster."}
_NODE = re.compile(NODE)


NODE_SILENT = "Ce nœud n'a pas pu interroger Ceph : vérifie qu'il atteint le réseau Ceph et que Ceph y est initialisé"
ALL_NODES_SILENT = "Aucun nœud n'a pu interroger Ceph : vérifie que les nœuds atteignent le réseau Ceph et que Ceph y est initialisé"


class _NotInstalled(Exception):
    pass


def _says_not_installed(e: httpx.HTTPStatusError) -> bool:
    """Proxmox répond 500 « binary not installed: /usr/bin/ceph-mon ». On cherche le message dans la phrase de statut ET
    dans le corps : on ne sait pas lequel des deux le porte, et le texte brut n'est jamais renvoyé à l'utilisateur."""
    if e.response.status_code != 500:
        return False
    try:
        body = e.response.text
    except Exception:  # noqa: BLE001 — un corps illisible ne doit pas masquer l'erreur d'origine
        body = ""
    return "not installed" in f"{e.response.reason_phrase} {body}".lower()


async def _get(db: Session, factory: Factory, conn_id: int, path: str, **params):
    client = factory(**_params(_get_or_404(db, conn_id)))
    try:
        return await client.get(path, **params)
    except httpx.HTTPStatusError as e:
        if _says_not_installed(e):
            raise _NotInstalled from e
        err = http_error(e)
        err.node_failed = e.response.status_code >= 500          # 500 « got timeout », 595/596 : ce nœud, pas la demande
        raise err
    except httpx.HTTPError as e:
        err = http_error(e)
        err.node_failed = isinstance(e, httpx.ReadTimeout)       # Proxmox joint, mais ce nœud fait attendre
        raise err
    finally:
        await client.aclose()


async def _candidates(db: Session, factory: Factory, conn_id: int, node: str | None) -> list[str]:
    """`?node=` si fourni ; sinon les nœuds en ligne, par ordre alphabétique (Ceph peut ne pas être sur tous)."""
    if node:
        return [node]
    data = await _px(db, factory, conn_id, "get", "/nodes")
    names = sorted(n["node"] for n in data if isinstance(n, dict) and n.get("status") == "online"
                   and isinstance(n.get("node"), str) and _NODE.fullmatch(n["node"])) if isinstance(data, list) else []
    if not names:
        raise HTTPException(503, "Aucun nœud en ligne pour interroger Ceph")
    return names


async def _on_node(db, factory, conn_id, node, calls: dict[str, str], *, skipped: list[str] | None = None, **params):
    """Interroge les nœuds tour à tour (le premier qui a Ceph répond). `calls` : nom -> chemin sous `/nodes/{n}/ceph/`.
    Un nœud qui n'arrive pas à interroger Ceph (réseau Ceph coupé, par exemple) est passé et noté dans `skipped`, sauf s'il a été
    demandé explicitement. Renvoie `(nœud, {nom: données})` ou lève `_NotInstalled` si aucun nœud n'a Ceph."""
    failure: HTTPException | None = None
    for n in await _candidates(db, factory, conn_id, node):
        try:
            return n, {k: await _get(db, factory, conn_id, f"/nodes/{n}/ceph/{p}", **(params if k == "main" else {}))
                       for k, p in calls.items()}
        except _NotInstalled:
            continue
        except HTTPException as e:
            if not getattr(e, "node_failed", False):
                raise
            failure = e
            if skipped is not None:
                skipped.append(n)
    if failure is not None:
        raise HTTPException(failure.status_code, NODE_SILENT if node else ALL_NODES_SILENT) from failure
    raise _NotInstalled


def _answer(node: str, skipped: list[str], **data) -> dict:
    return {"installed": True, "node": node, **({"skipped": skipped} if skipped else {}), **data}


NodeQ = Query(default=None, pattern=NODE, description="Nœud à interroger ; sinon les nœuds en ligne, tour à tour")


@router.get("/status")
async def ceph_status(conn_id: int, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """Santé et état du cluster Ceph (`ceph -s`). Lecture seule."""
    try:
        return {"installed": True, **shape_status(await _get(db, factory, conn_id, "/cluster/ceph/status"))}
    except _NotInstalled:
        return NOT_INSTALLED


@router.get("/monitors")
async def ceph_monitors(conn_id: int, node: str | None = NodeQ, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    try:
        skipped: list[str] = []
        n, r = await _on_node(db, factory, conn_id, node, {"main": "mon"}, skipped=skipped)
        return _answer(n, skipped, monitors=shape_mons(r["main"]))
    except _NotInstalled:
        return NOT_INSTALLED


@router.get("/managers")
async def ceph_managers(conn_id: int, node: str | None = NodeQ, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    try:
        skipped: list[str] = []
        n, r = await _on_node(db, factory, conn_id, node, {"main": "mgr"}, skipped=skipped)
        return _answer(n, skipped, managers=shape_mgrs(r["main"]))
    except _NotInstalled:
        return NOT_INSTALLED


@router.get("/osds")
async def ceph_osds(conn_id: int, node: str | None = NodeQ, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """OSD à plat (état, usage, classe de disque) avec leur hôte, les drapeaux du cluster et un résumé."""
    try:
        skipped: list[str] = []
        n, r = await _on_node(db, factory, conn_id, node, {"main": "osd"}, skipped=skipped)
        return _answer(n, skipped, **shape_osds(r["main"]))
    except _NotInstalled:
        return NOT_INSTALLED


@router.get("/pools")
async def ceph_pools(conn_id: int, node: str | None = NodeQ, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """Pools et leurs réglages de redondance. Les avertissements signalent un réglage dangereux, sans rien modifier."""
    try:
        skipped: list[str] = []
        n, r = await _on_node(db, factory, conn_id, node, {"main": "pool"}, skipped=skipped)
        return _answer(n, skipped, pools=shape_pools(r["main"]))
    except _NotInstalled:
        return NOT_INSTALLED


@router.get("/rules")
async def ceph_rules(conn_id: int, node: str | None = NodeQ, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """Règles de placement CRUSH (lecture seule) : proposées, et vérifiées, à la création d'un pool."""
    try:
        skipped: list[str] = []
        n, r = await _on_node(db, factory, conn_id, node, {"main": "rules"}, skipped=skipped)
        return _answer(n, skipped, rules=shape_rules(r["main"]))
    except _NotInstalled:
        return NOT_INSTALLED


@router.get("/filesystems")
async def ceph_filesystems(conn_id: int, node: str | None = NodeQ, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """CephFS et leurs serveurs de métadonnées (MDS)."""
    try:
        skipped: list[str] = []
        n, r = await _on_node(db, factory, conn_id, node, {"fs": "fs", "mds": "mds"}, skipped=skipped)
        return _answer(n, skipped, **shape_fs(r["fs"], r["mds"]))
    except _NotInstalled:
        return NOT_INSTALLED


@router.get("/config")
async def ceph_config(conn_id: int, node: str | None = NodeQ, db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """`ceph.conf` et base de configuration, en lecture seule, secrets masqués. Aucune édition possible."""
    try:
        skipped: list[str] = []
        n, r = await _on_node(db, factory, conn_id, node, {"raw": "cfg/raw"}, skipped=skipped)
        unavailable: list[str] = []
        try:
            entries = shape_conf_db(await _get(db, factory, conn_id, f"/nodes/{n}/ceph/cfg/db"))
        except (_NotInstalled, HTTPException):
            entries, unavailable = [], ["db"]               # la base peut être illisible sans que le reste le soit : on le dit
        return _answer(n, skipped, conf=shape_conf_raw(r["raw"]), entries=entries, unavailable=unavailable)
    except _NotInstalled:
        return NOT_INSTALLED


@router.get("/log")
async def ceph_log(conn_id: int, node: str | None = NodeQ, limit: int = Query(default=100, ge=1, le=500),
                   start: int | None = Query(default=None, ge=0, le=1_000_000_000),
                   db: Session = Depends(get_db), factory: Factory = Depends(get_client_factory)):
    """Journal de Ceph, `limit` lignes à partir de `start` ; sans `start`, les DERNIÈRES lignes (secrets masqués).
    Proxmox lit ce journal depuis son début : on lui demande d'abord le total (une ligne), puis la fin."""
    try:
        skipped: list[str] = []
        n, r = await _on_node(db, factory, conn_id, node, {"main": "log"}, skipped=skipped, start=start or 0, limit=limit if start is not None else 1)
        rows, first = r["main"], start or 0
        if start is None:
            total = await _log_total(db, factory, conn_id, n)
            first = max(0, total - limit) if total is not None else 0
            rows = await _get(db, factory, conn_id, f"/nodes/{n}/ceph/log", start=first, limit=limit)
        return _answer(n, skipped, lines=shape_log(rows), start=first)
    except _NotInstalled:
        return NOT_INSTALLED


async def _log_total(db: Session, factory: Factory, conn_id: int, node: str) -> int | None:
    client = factory(**_params(_get_or_404(db, conn_id)))
    try:
        return (await client.get_with_total(f"/nodes/{node}/ceph/log", start=0, limit=1))[1]
    except httpx.HTTPError as e:
        raise http_error(e)
    finally:
        await client.aclose()
