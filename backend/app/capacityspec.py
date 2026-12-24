"""Prévision de capacité (calculs purs, sans appel à Proxmox) : quand un stockage sera plein, et la RAM qui reste si un nœud tombe.

Stockage : droite des moindres carrés sur la courbe « occupé » du RRD mensuel. Sans au moins `MIN_DAYS` jours et `MIN_POINTS` mesures, aucune estimation
(`insufficient`). Une tendance mal expliquée par la droite, ou une accélération récente, est signalée (`irregular`).
"""
from .metricspec import _num, _time

DAY = 86400
MIN_DAYS = 7
MIN_POINTS = 7
MIN_R2 = 0.5
HORIZON_DAYS = 3650          # au-delà : « pas de remplissage prévisible »
SOON_DAYS = 365              # une accélération récente n'est signalée que si elle remplit le stockage en moins d'un an


def usage_points(rows) -> list[tuple[int, float]]:
    """`[(date, octets occupés)]` triés, sans doublon de date ; les mesures illisibles sont écartées."""
    seen = {}
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and (t := _time(r.get("time"))) is not None and (used := _num(r.get("used"))) is not None:
            seen[t] = used
    return sorted(seen.items())


def _fit(points) -> tuple[float, float]:
    """Pente (octets par jour) et R² de la droite des moindres carrés. Au moins deux dates distinctes."""
    xs = [(t - points[0][0]) / DAY for t, _ in points]
    ys = [y for _, y in points]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    syy = sum((y - my) ** 2 for y in ys)
    return sxy / sxx, (sxy * sxy / (sxx * syy) if syy else 1.0)


def forecast(rows, used: int, total: int) -> dict:
    """`status`, `days_left`, `per_day`, `history_days` pour un stockage dont on connaît l'occupation actuelle."""
    points = usage_points(rows)
    history = (points[-1][0] - points[0][0]) / DAY if points else 0.0
    out = {"status": "insufficient", "days_left": None, "per_day": None, "history_days": round(history, 1)}
    free = total - used
    if free <= 0:
        return {**out, "status": "full", "days_left": 0}
    if len(points) < MIN_POINTS or history < MIN_DAYS:
        return out
    slope, r2 = _fit(points)
    status = "filling" if r2 >= MIN_R2 else "irregular"
    recent = [p for p in points if p[0] >= points[-1][0] - MIN_DAYS * DAY]
    if len(recent) >= 3:
        fast, _ = _fit(recent)          # une purge ancienne ne doit pas cacher un remplissage en cours
        if fast > 0 and free / fast <= SOON_DAYS and fast > 2 * max(slope, 0):
            slope, status = fast, "irregular"
    out["per_day"] = int(slope)
    if slope <= 0 or free / slope > HORIZON_DAYS:
        return {**out, "status": "stable"}
    return {**out, "status": status, "days_left": int(free / slope)}


_ORDER = {"full": 0, "filling": 1, "irregular": 1, "unreadable": 2, "insufficient": 3, "stable": 4, "inactive": 5}


def urgency(row: dict):
    return (_ORDER[row["status"]], row["days_left"] or 0, row["storage"], row["node"] or "")


def _bytes(v) -> int | None:
    n = _num(v)
    return int(n) if n is not None else None


def memory(items, witnesses: set[str]) -> dict:
    """RAM restante si chaque nœud (hors témoin, en ligne) tombe, à partir de `/cluster/resources`.

    On suppose que TOUTES les machines démarrées du nœud perdu sont relancées ailleurs, avec leur RAM allouée. Les témoins ne reçoivent rien.
    """
    items = [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []
    nodes = sorted(({"node": i["node"], "online": i.get("status") == "online", "witness": i["node"] in witnesses,
                     "total": _bytes(i.get("maxmem")) or None, "used": _bytes(i.get("mem"))}
                    for i in items if i.get("type") == "node" and isinstance(i.get("node"), str)), key=lambda n: n["node"])
    running = [g for g in items if g.get("type") in ("qemu", "lxc") and g.get("status") == "running"]
    workers = [n for n in nodes if n["online"] and not n["witness"]]
    failures = []
    for lost in workers:
        others = [n for n in workers if n is not lost]
        guests = [g for g in running if g.get("node") == lost["node"]]
        row = {"node": lost["node"], "status": "unknown", "guests": len(guests), "needed": None, "free": None,
               "remaining": None, "remaining_allocated": None, "unplaced": []}
        failures.append(row)
        sizes = [_bytes(g.get("maxmem")) for g in guests]
        if None not in sizes:
            row["needed"] = sum(sizes)
        if not others:
            row["status"] = "no_survivor"
            continue
        if None in sizes or any(n["total"] is None or n["used"] is None for n in others):
            continue
        room = [max(n["total"] - n["used"], 0) for n in others]
        row["free"] = sum(room)
        row["remaining"] = row["free"] - row["needed"]
        names = {n["node"] for n in others} | {lost["node"]}
        allocated = [_bytes(g.get("maxmem")) for g in running if g.get("node") in names]
        if None not in allocated:
            row["remaining_allocated"] = sum(n["total"] for n in others) - sum(allocated)
        # une machine tient sur UN nœud : placement des plus grosses d'abord, sur le nœud qui a le plus de place
        for g, size in sorted(zip(guests, sizes), key=lambda x: (-x[1], x[0].get("vmid") or 0)):
            best = max(range(len(room)), key=room.__getitem__)
            if size <= room[best]:
                room[best] -= size
            else:
                row["unplaced"].append({"vmid": g.get("vmid"), "name": g.get("name")})
        row["status"] = "short" if row["unplaced"] or row["remaining"] < 0 else "ok"
    return {"nodes": nodes, "failures": failures}
