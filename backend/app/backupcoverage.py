"""VM et conteneurs sans sauvegarde récente (#625) : lit les stockages de sauvegarde et donne, par machine, l'âge de la dernière sauvegarde. Lecture seule.

L'âge réel vient du CONTENU des stockages (`content=backup`), pas des jobs. Un stockage partagé n'est lu qu'une fois ; ce qui n'a pas pu être lu est
signalé (`unreadable`) : des machines peuvent alors paraître sans sauvegarde à tort.
La liste des stockages est elle aussi filtrée sans erreur : vide, elle ne vaut « aucun stockage de sauvegarde » (`no_storage`) que si le jeton a `Datastore.Audit` ou
`Datastore.AllocateSpace` PROPAGÉ sur `/storage` ; sinon (`hidden`) on ne conclut rien.
Proxmox ne montre une sauvegarde qu'à un jeton ayant `Datastore.Allocate` sur le stockage, ou `Datastore.AllocateSpace` ET `VM.Backup` : sinon `limited`. Tout ce qui vient de Proxmox est traité comme non fiable.
"""
import re
from collections.abc import Awaitable, Callable
from datetime import datetime

from fastapi import HTTPException

from .alertspec import clean
from .backupspec import _int, _iso, shape_backups
from .vmspec import STORAGE

_NODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-]{0,62}")
DAY = 86400
NO_RIGHTS = "Droits insuffisants pour voir toutes les sauvegardes"
Px = Callable[..., Awaitable]                                   # px(chemin, **paramètres) : un GET chez Proxmox


def _kind(entry: dict) -> str | None:
    """qemu | lxc quand la sauvegarde le dit (nom vzdump, ou chemin Proxmox Backup Server `backup/vm/…`, `backup/ct/…`)."""
    if entry["type"]:
        return entry["type"]
    volid = entry["volid"]
    return "qemu" if ":backup/vm/" in volid else "lxc" if ":backup/ct/" in volid else None


async def collect(px: Px, resources) -> dict:
    """`{guests, last: {(vmid, type|None): epoch}, unreadable: [{node, storage, message}], read, limited, hidden, no_storage}` d'après `/cluster/resources` et les stockages de sauvegarde."""
    guests, online, unreadable = [], [], []
    for r in (resources if isinstance(resources, list) else [])[:5000]:
        if not isinstance(r, dict):
            continue
        node = r.get("node") if isinstance(r.get("node"), str) and _NODE.fullmatch(r["node"]) else None
        if r.get("type") == "node" and node:
            if r.get("status") == "online":
                online.append(node)
            else:
                unreadable.append({"node": node, "storage": None, "message": "Nœud hors ligne"})
        elif r.get("type") in ("qemu", "lxc") and isinstance(r.get("vmid"), int) and not r.get("template"):
            guests.append({"vmid": r["vmid"], "type": r["type"], "name": clean(r.get("name"), 64), "node": node})

    places: dict[tuple, list[str]] = {}                          # stockage → nœuds qui peuvent le lire (un seul suffit s'il est partagé)
    down: dict[tuple, str] = {}
    for node in sorted(online):
        try:
            storages = await px(f"/nodes/{node}/storage", content="backup")
        except HTTPException as e:
            unreadable.append({"node": node, "storage": None, "message": str(e.detail)})
            continue
        for s in storages if isinstance(storages, list) else []:
            if not isinstance(s, dict) or not isinstance(s.get("storage"), str) or not STORAGE.fullmatch(s["storage"]) or _int(s.get("enabled")) == 0:
                continue
            key = (s["storage"], None if _int(s.get("shared")) == 1 else node)
            if _int(s.get("active")) == 0:
                down[key] = node
            else:
                places.setdefault(key, []).append(node)
    for key, node in down.items():
        if key not in places:
            unreadable.append({"node": node, "storage": key[0], "message": "Stockage inactif"})

    async def rights(path: str, propagated: bool = False) -> set:
        try:
            r = await px("/access/permissions", path=path)
        except HTTPException:
            return set()
        held = r.get(path) if isinstance(r, dict) else None                    # {privilège: 1 si propagé aux chemins enfants, sinon 0}
        return {k for k, v in held.items() if not propagated or v == 1} if isinstance(held, dict) else set()

    hidden = no_storage = False
    if not places and not unreadable:                           # aucun stockage listé, sans panne pour l'expliquer : absent, ou caché au jeton ?
        no_storage = bool({"Datastore.Audit", "Datastore.AllocateSpace"} & await rights("/storage", propagated=True))
        hidden = not no_storage

    last: dict[tuple, int] = {}
    read, limited = 0, False
    may_backup = bool(places) and "VM.Backup" in await rights("/vms")
    for (storage, _), nodes in places.items():
        error = None
        for node in nodes:
            try:
                data = await px(f"/nodes/{node}/storage/{storage}/content", content="backup")
            except HTTPException as e:
                error = {"node": node, "storage": storage, "message": str(e.detail)}
                continue
            read += 1
            error = None
            held = await rights(f"/storage/{storage}")           # sans ces droits Proxmox MASQUE les sauvegardes au lieu de refuser
            if "Datastore.Allocate" not in held and not (may_backup and "Datastore.AllocateSpace" in held):
                limited = True
                unreadable.append({"node": node, "storage": storage, "message": NO_RIGHTS})
            for b in shape_backups(data):
                if b["vmid"] is None or not b["ctime"] or b["ctime"] < 0:
                    continue
                k = (b["vmid"], _kind(b))
                last[k] = max(last.get(k, 0), b["ctime"])
            break
        if error:
            unreadable.append(error)
    return {"guests": sorted(guests, key=lambda g: g["vmid"]), "last": last, "unreadable": unreadable, "read": read, "limited": limited,
            "hidden": hidden, "no_storage": no_storage}


def blind(data: dict) -> bool:
    """Rien n'a pu être lu alors qu'il y avait quelque chose à lire, ou des stockages ou des sauvegardes sont peut-être masqués au jeton : on ne peut rien conclure."""
    return data["hidden"] or data["limited"] or (data["read"] == 0 and bool(data["unreadable"]))


def problems(data: dict, days: int, now: datetime) -> list[dict]:
    """Machines sans sauvegarde (`none`) ou dont la dernière a plus de `days` jours (`old`). Une sauvegarde d'un autre type (vmid réutilisé) ne compte pas."""
    out = []
    for g in data["guests"]:
        ts = max(data["last"].get((g["vmid"], g["type"]), 0), data["last"].get((g["vmid"], None), 0)) or None
        age = None if ts is None else max(0.0, now.timestamp() - ts)
        if age is not None and age <= days * DAY:
            continue
        out.append({**g, "status": "none" if ts is None else "old", "last_backup": _iso(ts), "age_days": None if age is None else int(age // DAY)})
    return out
