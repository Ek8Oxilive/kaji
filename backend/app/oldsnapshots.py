"""Vieux snapshots des VM et des conteneurs (#638) : ceux qui ont plus de X jours, et la place prise quand Proxmox la donne. Lecture seule.

Une requête par machine (`GET /nodes/{node}/{type}/{vmid}/snapshot`, droit `VM.Audit`) : parallélisme et durée bornés. Une machine qui n'a pas pu être lue va dans `unreadable`,
jamais dans « aucun vieux snapshot ». Proxmox ajoute une entrée `current` (l'état actuel, pas un snapshot) : ignorée ; il écrit `snaptime: 0` quand la date manque : `undated`.
La liste des machines est filtrée SANS erreur pour un jeton sans `VM.Audit` : elle n'est sûre que si ce droit est propagé sur `/vms`, sinon `hidden`.
Taille : l'API de Proxmox ne donne JAMAIS la place prise par les disques d'un snapshot. Seul le volume d'état mémoire (VM, snapshot « avec mémoire ») est mesurable (`state_sizes`).
Tout ce qui vient de Proxmox est traité comme non fiable.
"""
import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime

from fastapi import HTTPException, status

from .alertspec import clean
from .backupspec import _int, _iso
from .vmspec import STORAGE

_NODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-]{0,62}")
_SNAP = re.compile(r"[A-Za-z][A-Za-z0-9_\-]{1,39}")
DAY = 86400
PARALLEL = 6                                                    # requêtes simultanées vers Proxmox
MAX_STATES = 30                                                 # volumes d'état mémoire mesurés par lecture (deux requêtes chacun)
UNEXPECTED = "Réponse de Proxmox inattendue"
TOO_LONG = "Délai de lecture dépassé"
Px = Callable[..., Awaitable]                                   # px(chemin, **paramètres) : un GET chez Proxmox


def _shape(rows: list) -> list[dict]:
    """`[{snapshot, time|None, vmstate}]` : sans l'entrée `current` ; date absente, nulle ou illisible : `None`."""
    out = []
    for r in rows[:1000]:
        if not isinstance(r, dict) or r.get("name") == "current":
            continue
        ts = _int(r.get("snaptime"))
        out.append({"snapshot": clean(r.get("name"), 40) or "?", "time": ts if ts and ts > 0 else None, "vmstate": r.get("vmstate") in (1, "1")})
    return out


async def collect(px: Px, resources, budget: float = 40.0) -> dict:
    """`{guests, snaps: {vmid: [...]}, unreadable: [{vmid, type, name, node, message}], hidden}` d'après `/cluster/resources`. `budget` : secondes après lesquelles plus aucune lecture ne démarre."""
    if not isinstance(resources, list):
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, UNEXPECTED)
    guests, offline = [], set()
    for r in resources[:5000]:
        if not isinstance(r, dict):
            continue
        node = r.get("node") if isinstance(r.get("node"), str) and _NODE.fullmatch(r["node"]) else None
        if r.get("type") == "node" and node and r.get("status") == "offline":
            offline.add(node)
        elif r.get("type") in ("qemu", "lxc") and isinstance(r.get("vmid"), int) and not r.get("template"):      # Proxmox refuse un snapshot sur un modèle
            guests.append({"vmid": r["vmid"], "type": r["type"], "name": clean(r.get("name"), 64), "node": node})
    guests.sort(key=lambda g: g["vmid"])

    snaps: dict[int, list[dict]] = {}
    unreadable: list[dict] = []
    silent: set[str] = set()                                    # nœuds qui ne répondent pas : on n'attend pas le délai pour chacune de leurs machines
    gate, deadline = asyncio.Semaphore(PARALLEL), time.monotonic() + budget

    async def read(g: dict) -> None:
        async with gate:
            message = None
            if g["node"] is None:
                message = "Nœud inconnu"
            elif g["node"] in offline:
                message = "Nœud hors ligne"
            elif g["node"] in silent:
                message = "Proxmox ne répond pas"
            elif time.monotonic() >= deadline:
                message = TOO_LONG
            else:
                try:
                    rows = await px(f"/nodes/{g['node']}/{g['type']}/{g['vmid']}/snapshot")
                    if isinstance(rows, list):
                        snaps[g["vmid"]] = _shape(rows)
                    else:
                        message = UNEXPECTED
                except HTTPException as e:
                    message = str(e.detail)
                    if e.status_code == status.HTTP_504_GATEWAY_TIMEOUT:
                        silent.add(g["node"])
            if message:
                unreadable.append({**g, "message": message})

    await asyncio.gather(*(read(g) for g in guests))
    try:
        held = await px("/access/permissions", path="/vms")
        held = held.get("/vms") if isinstance(held, dict) else None         # {privilège: 1 si propagé aux machines, sinon 0}
        hidden = not isinstance(held, dict) or held.get("VM.Audit") != 1
    except HTTPException:
        hidden = True
    return {"guests": guests, "snaps": snaps, "unreadable": sorted(unreadable, key=lambda g: g["vmid"]), "hidden": hidden}


def blind(data: dict) -> bool:
    """Rien n'a pu être lu, ou aucune machine n'est visible sans preuve qu'il n'y en a pas : on ne peut rien conclure."""
    return not data["snaps"] and (bool(data["unreadable"]) or data["hidden"])


def old(data: dict, days: int, now: datetime) -> list[dict]:
    """Snapshots de plus de `days` jours, du plus vieux au plus récent."""
    out = []
    for g in data["guests"]:
        for s in data["snaps"].get(g["vmid"], []):
            age = None if s["time"] is None else now.timestamp() - s["time"]
            if age is not None and age > days * DAY:
                out.append({**g, "snapshot": s["snapshot"], "time": s["time"], "date": _iso(s["time"]), "age_days": int(age // DAY), "vmstate": s["vmstate"]})
    return sorted(out, key=lambda i: (i["time"], i["vmid"]))


def undated(data: dict) -> list[dict]:
    """Snapshots dont Proxmox ne donne pas la date : signalés à part, jamais comptés comme vieux."""
    return [{**g, "snapshot": s["snapshot"]} for g in data["guests"] for s in data["snaps"].get(g["vmid"], []) if s["time"] is None]


async def state_sizes(px: Px, items: list[dict], budget: float = 15.0) -> None:
    """Ajoute `state` à chaque snapshot : `{bytes, kind: used|allocated}` du volume d'état mémoire, ou `None` (sans mémoire, refusé, introuvable : taille inconnue).
    `used` : place réellement occupée (stockages en fichiers) ; `allocated` : taille du volume (les autres). Proxmox masque ces volumes à un jeton sans
    `Datastore.Allocate`, ou `Datastore.Audit` + `VM.Config.Disk`."""
    gate, deadline = asyncio.Semaphore(PARALLEL), time.monotonic() + budget

    async def read(i: dict) -> None:
        async with gate:
            if time.monotonic() >= deadline:
                return
            try:
                conf = await px(f"/nodes/{i['node']}/qemu/{i['vmid']}/config", snapshot=i["snapshot"])
                volid = conf.get("vmstate") if isinstance(conf, dict) else None
                storage = volid.split(":", 1)[0] if isinstance(volid, str) else ""
                if not STORAGE.fullmatch(storage):
                    return
                rows = await px(f"/nodes/{i['node']}/storage/{storage}/content", content="images", vmid=i["vmid"])
            except HTTPException:
                return
            for v in rows if isinstance(rows, list) else []:
                if isinstance(v, dict) and v.get("volid") == volid:
                    used, size = _int(v.get("used")), _int(v.get("size"))
                    if used and used > 0:
                        i["state"] = {"bytes": used, "kind": "used"}
                    elif size and size > 0:
                        i["state"] = {"bytes": size, "kind": "allocated"}

    for i in items:
        i["state"] = None
    targets = [i for i in items if i["vmstate"] and i["type"] == "qemu" and _SNAP.fullmatch(i["snapshot"])][:MAX_STATES]
    await asyncio.gather(*(read(i) for i in targets))
