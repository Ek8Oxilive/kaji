"""Supervision par un outil externe (Zabbix, #639) : mise en forme de la réponse, fonctions pures (sans réseau, sans base, sans horloge).

Règle unique : une valeur n'est donnée que si elle a été LUE et qu'elle est assez récente. Sinon la rubrique porte un état (`pending`, `unreadable`, `stale`…) et ses valeurs
sont à `null` : jamais un « 0 problème » ni un « en ligne » par défaut.
États : `ok` ; `partial` (sauvegardes lues en partie : le compte peut être surévalué) ; `pending` (première lecture en cours) ; `unreadable` ; `stale` (trop vieille) ;
`absent` (Ceph non installé) ; `single` (nœud seul, pas de quorum) ; `no_rules` (aucune règle d'alerte active).
"""
from datetime import datetime, timezone

from .alertspec import clean
from .backupcoverage import blind, problems
from .cephspec import shape_status as shape_ceph
from .clusterspec import NODE
from .clusterspec import shape_status as shape_cluster

SCHEMA = 1
MAX_ITEMS = 50                                             # listes de la réponse : bornées, le compte exact est à côté
NODE_STATUS = ("online", "offline")
EMPTY = {
    "nodes": {"total": None, "online": None, "offline": None},
    "quorum": {"quorate": None},
    "ceph": {"health": None, "checks": None, "osds_total": None, "osds_up": None, "osds_in": None, "mons_total": None, "mons_in_quorum": None},
    "backups": {"machines": None, "missing": None, "missing_ids": None},
    "alerts": {"firing": None, "items": None},
}


def iso(d: datetime | None) -> str | None:
    if d is None:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")


def section(kind: str, state: str, at: datetime | None, now: datetime, **values) -> dict:
    """Une rubrique : son état, l'heure de SA mesure, son âge en secondes et ses valeurs (toutes présentes, `null` si inconnues)."""
    return {"state": state, "measured_at": iso(at), "age": None if at is None else max(0, int((now - at).total_seconds())), **EMPTY[kind], **values}


def read_nodes(raw) -> tuple[str, dict, dict[str, str]]:
    """`(état, valeurs, {nœud: online|offline|unknown})` d'après `GET /nodes`. Une liste vide n'est pas « tout va bien » : illisible."""
    found = {r["node"]: r.get("status") if r.get("status") in NODE_STATUS else "unknown"
             for r in (raw if isinstance(raw, list) else [])[:500] if isinstance(r, dict) and isinstance(r.get("node"), str) and NODE.fullmatch(r["node"])}
    if not found:
        return "unreadable", {}, {}
    online, offline = (sum(1 for s in found.values() if s == want) for want in NODE_STATUS)
    return "ok", {"total": len(found), "online": online, "offline": offline}, dict(sorted(found.items()))


def read_quorum(raw) -> tuple[str, dict]:
    """D'après `GET /cluster/status`. Un nœud seul (pas de cluster) n'a pas de quorum à perdre : `single`."""
    s = shape_cluster(raw)
    if s["clustered"]:
        return ("unreadable", {}) if s["quorate"] is None else ("ok", {"quorate": s["quorate"]})
    return ("single", {}) if s["nodes"] else ("unreadable", {})


def read_ceph(raw) -> tuple[str, dict]:
    """D'après `ceph -s`. Une santé inconnue est illisible, jamais saine ; seuls les codes des avertissements sortent, pas leur détail."""
    s = shape_ceph(raw)
    if s["health"]["status"] == "UNKNOWN":
        return "unreadable", {}
    return "ok", {"health": s["health"]["status"], "checks": [c["code"] for c in s["health"]["checks"] if not c["muted"]][:MAX_ITEMS],
                  "osds_total": s["osds"]["total"], "osds_up": s["osds"]["up"], "osds_in": s["osds"]["in"],
                  "mons_total": s["mons"]["total"], "mons_in_quorum": len(s["mons"]["quorum"])}


def read_backups(data: dict | None, sees_all: bool, days: int, now: datetime) -> tuple[str, dict]:
    """D'après `backupcoverage.collect`. `sees_all` : le jeton voit toutes les machines (`VM.Audit` propagé sur `/vms`) ; sinon Proxmox les masque sans le dire."""
    if data is None or blind(data) or (not data["guests"] and not sees_all):
        return "unreadable", {}
    bad = problems(data, days, now)
    return ("ok" if sees_all and not data["unreadable"] else "partial"), {
        "machines": len(data["guests"]), "missing": len(bad), "missing_ids": [f"{'VM' if p['type'] == 'qemu' else 'CT'} {p['vmid']}" for p in bad[:MAX_ITEMS]]}


def alert_item(rule: str, subject: str, since: datetime | None) -> dict:
    return {"rule": clean(rule, 80), "subject": clean(subject, 80), "since": iso(since)}
