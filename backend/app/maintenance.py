"""Mode maintenance d'un nœud : le vider (migrer ses machines ailleurs) puis, à la sortie, les remettre à leur place. Base de la mise à jour du cluster.

Utilisable hors d'une requête HTTP : une `Session` et une fabrique de clients Proxmox suffisent (`build_plan`, `start_drain`, `plan_restore`,
`start_restore`, `resume`, `request_stop`, `close_run`, `wait`). L'état est en base ; les migrations tournent dans une tâche de fond, UNE à la fois,
et s'arrêtent au premier échec. Une maintenance « en cours » sans tâche vivante (Kaji a redémarré) devient « interrompue » : la reprendre demande
une nouvelle action (aucun jeton n'est conservé). Une seule maintenance ouverte par connexion. Les écritures passent par `cluster.py::_px`, donc
jamais vers un nœud témoin.
"""
import asyncio
import logging

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import affinity, audit, witness
from . import maintenancespec as spec
from .config import get_settings
from .db import get_engine
from .models import MaintenanceItem, MaintenanceRun
from .routers.actions import UPID
from .routers.cluster import Factory, _px, shape_guests, shape_status
from .routers.migrate import lxc_local, migrate_params, shape_preflight

log = logging.getLogger("kaji.maintenance")

POLL = 1.0                      # secondes entre deux lectures (suivi d'une tâche, arrivée d'une machine)
CRM_ROUND = 12.0                # un tour du CRM de la HA dure 10 s : laissé passer après un changement de règle
TASK_SECONDS = 6 * 3600         # durée maximale suivie pour une migration
ARRIVAL_SECONDS = 300           # délai pour voir la machine sur sa destination (la HA migre après la fin de sa tâche)
READ_ERRORS = 10                # lectures d'état consécutives en échec avant d'abandonner

OFFLINE = "Le nœud est hors ligne"
OPEN_ELSEWHERE = "Une maintenance est déjà ouverte sur ce cluster : termine-la d'abord"
NOT_RUNNING = "Aucune migration en cours pour cette maintenance"
BUSY = "Des migrations sont en cours : arrête-les d'abord"
CLOSED = "Cette maintenance est terminée"
NEED_DOWNTIME = "Des machines en marche vont migrer (à chaud pour les VM, avec redémarrage pour les conteneurs) : confirme-le"
NEED_REMAINING = "Des machines ne peuvent pas migrer et resteront où elles sont : confirme que tu l'as lu"
GONE = "machine introuvable dans le cluster"
ELSEWHERE = "déplacée ailleurs entre-temps"
NEVER_MOVED = "jamais déplacée"
STARTED_SINCE = "machine démarrée depuis la confirmation : reprends pour confirmer la coupure"
TASK_FAILED = "la tâche de migration a échoué"
TASK_LOST = "suivi de la tâche de migration impossible"
NOT_ARRIVED = "la machine n'est pas arrivée sur la destination (ou n'a pas redémarré)"
STOPPED = "arrêtée avant la fin"
FAILED_RETURN = "Certaines machines ne sont pas revenues à leur place"
INTERRUPTED = "Kaji a redémarré pendant les migrations"
UNEXPECTED = "erreur inattendue (voir les journaux de Kaji)"
NEED_RULES = "Des règles d'affinité HA doivent être mises de côté pour migrer : confirme que tu l'as lu"
RULES_LEFT = "Machines revenues, mais des règles d'affinité HA n'ont pas pu être remises : utilise le bouton « Réactiver »"

_tasks: dict[int, asyncio.Task] = {}


# ---------- lecture du cluster et plan ----------

async def _cluster(db: Session, factory: Factory, conn_id: int):
    """`(état, nœuds, machines brutes, stockages)` ; une lecture en échec arrête tout (502)."""
    state = shape_status(await _px(db, factory, conn_id, "get", "/cluster/status"))
    nodes = await _px(db, factory, conn_id, "get", "/nodes")
    resources = await _px(db, factory, conn_id, "get", "/cluster/resources")
    if not isinstance(nodes, list) or not isinstance(resources, list):
        raise HTTPException(502, "Réponse de Proxmox inattendue")
    return state, nodes, resources, spec.storage_state(resources)


def _guests(resources: list[dict]) -> dict[int, dict]:
    """Les machines par identifiant, avec `lock` et `hastate` en plus de la forme habituelle."""
    raw = {r.get("vmid"): r for r in resources if r.get("type") in ("qemu", "lxc")}
    return {g["vmid"]: {**g, "lock": raw[g["vmid"]].get("lock"), "hastate": raw[g["vmid"]].get("hastate")} for g in shape_guests(resources)}


async def _preflight(db: Session, factory: Factory, conn_id: int, g: dict, online: list[str]) -> tuple[dict | None, list[dict]]:
    """`(vérifications préalables mises en forme ou None, volumes à copier)` d'une machine."""
    base = f"/nodes/{g['node']}/{g['type']}/{g['vmid']}"
    try:
        raw = await _px(db, factory, conn_id, "get", f"{base}/migrate")
    except HTTPException:
        raw = None
    pre = shape_preflight(raw, g["node"], online)
    if g["type"] == "qemu":
        volumes = [{"storage": s, "size": d.get("size") or 0} for d in pre["local_disks"] if (s := spec.volume_storage(d.get("volid")))]
        return pre, volumes
    try:
        config = await _px(db, factory, conn_id, "get", f"{base}/config")
    except HTTPException:
        return None, []                                     # sans la configuration, ni montages ni périphériques visibles
    if not isinstance(config, dict):
        return None, []
    return {**pre, **lxc_local(config)}, spec.lxc_volumes(config)


async def _assess(db, factory, conn_id, g, online, targets, storages, placement, with_local_disks, rules=None) -> tuple[str | None, str | None, bool]:
    """`(destination, raison, disques locaux)` d'une machine. `rules` (`affinity.Rules`, pour un aperçu) : un nœud que seule une règle de nœud refuse devient
    possible, et la règle est notée. Sans `rules` (juste avant d'écrire), seul ce que Proxmox permet MAINTENANT compte."""
    if g["template"]:
        return None, spec.MODEL, False
    if g["vmid"] in get_settings().protected_vmids:
        return None, spec.PROTECTED, False
    if g["lock"]:
        return None, spec.LOCKED, False
    running = g["status"] != "stopped"
    pre, volumes = await _preflight(db, factory, conn_id, g, online)
    needs = spec.local_needs(volumes, g["node"], storages)
    local = bool(needs)
    if reason := spec.machine_reason(g["type"], running, pre, with_local_disks):
        return None, reason, local
    allowed = [n for n in targets if n in pre["allowed_nodes"] and n != g["node"]]
    unlock = {}
    if not allowed and rules is not None:
        unlock, refusal = await rules.unlockable(pre, [n for n in targets if n != g["node"]])
        if refusal:
            return None, refusal, local
        allowed = list(unlock)
    dest, reason = placement.place(allowed, int(g["maxmem"] or 0) if running else 0, needs)
    if reason == spec.NO_NODE:
        reason = spec.no_node_reason(pre, targets)
    if dest in unlock:
        rules.use(unlock[dest], g["vmid"])
    return dest, reason, local


def _mode(g: dict) -> str:
    return "offline" if g["status"] == "stopped" else "live" if g["type"] == "qemu" else "restart"


def _entry(g: dict, dest, reason, local) -> dict:
    running = g["status"] != "stopped"
    return {"vmid": g["vmid"], "type": g["type"], "name": g["name"], "running": running, "target": dest,
            "mode": _mode(g) if dest and dest != g["node"] else None, "reason": reason, "local_disks": local}


def _order(g: dict):
    return (g["status"] == "stopped", -(g["maxmem"] or 0), g["vmid"])       # les plus grosses en marche d'abord


async def build_plan(db: Session, factory: Factory, conn_id: int, node: str, *, with_local_disks: bool = True, target: str | None = None) -> dict:
    """Aperçu du vidage d'un nœud, sans aucune écriture."""
    state, nodes, resources, storages = await _cluster(db, factory, conn_id)
    me = next((n for n in state["nodes"] if n["name"] == node), None)
    if me is None:
        raise HTTPException(404, "Nœud inconnu du cluster")
    if not me["online"]:
        raise HTTPException(409, OFFLINE)
    online = [n["name"] for n in state["nodes"] if n["online"]]
    targets = [n for n in online if n != node and n not in witness.witness_nodes(db, conn_id)]
    blocked = None if state["quorate"] is not False else spec.NOT_QUORATE
    if target:
        if target not in targets:
            blocked = blocked or spec.BAD_TARGET
        targets = [n for n in targets if n == target]
    mine = sorted((g for g in _guests(resources).values() if g["node"] == node), key=_order)
    if mine and not targets:
        blocked = blocked or spec.NO_TARGET
    placement = spec.Placement(spec.free_ram(nodes), storages)
    machines, rules = [], affinity.Rules(db, factory, conn_id, [n["name"] for n in state["nodes"]])
    for g in mine:
        machines.append(_entry(g, *await _assess(db, factory, conn_id, g, online, targets, storages, placement, with_local_disks, rules)))
    warnings = []
    if any(m["reason"] and m["reason"] != spec.MODEL for m in machines):
        warnings.append(spec.WARN_STAYS)
    if any(m["mode"] == "restart" for m in machines):
        warnings.append(spec.WARN_DOWNTIME)
    if spec.quorum_at_risk(len(state["nodes"]), len(online)):
        warnings.append(spec.WARN_QUORUM)
    if any(g["hastate"] for g in mine):
        warnings.append(spec.WARN_HA)
    ha_rules = rules.planned()
    warnings += [w for mode, w in (("restrict", spec.WARN_RULES_RESTRICT), ("disable", spec.WARN_RULES_OFF)) if any(r["mode"] == mode for r in ha_rules)]
    return {"node": node, "dry_run": True, "blocked": blocked, "warnings": warnings, "machines": machines, "ha_rules": ha_rules}


async def _plan_return(db: Session, factory: Factory, conn_id: int, node: str, items: list[MaintenanceItem], with_local_disks: bool) -> dict:
    """Aperçu du retour des machines `items` sur leur nœud d'origine `node`."""
    state, nodes, resources, storages = await _cluster(db, factory, conn_id)
    online = [n["name"] for n in state["nodes"] if n["online"]]
    blocked = spec.NOT_QUORATE if state["quorate"] is False else None
    if node not in online:
        blocked = blocked or OFFLINE
    if node in witness.witness_nodes(db, conn_id):
        blocked = blocked or witness.REFUSAL
    placement = spec.Placement(spec.free_ram(nodes), storages)
    guests, machines = _guests(resources), []
    for item in items:
        g = guests.get(item.vmid)
        if g is None or g["type"] != item.gtype:
            machines.append({"vmid": item.vmid, "type": item.gtype, "name": item.name, "running": False, "target": None,
                             "mode": None, "reason": GONE, "local_disks": False})
        elif g["node"] == node:
            machines.append(_entry(g, node, None, False))
        else:
            machines.append(_entry(g, *await _assess(db, factory, conn_id, g, online, [node], storages, placement, with_local_disks)))
    warnings = []
    if any(m["reason"] for m in machines):
        warnings.append(spec.WARN_STAYS)
    if any(m["mode"] == "restart" for m in machines):
        warnings.append(spec.WARN_DOWNTIME)
    held = [affinity.shape(r) for r in affinity.pending(db, conn_id, items[0].run_id if items else None)] if items else []
    return {"node": node, "dry_run": True, "blocked": blocked, "warnings": warnings, "machines": machines, "ha_rules": held}


async def _still_running(db: Session, factory: Factory, conn_id: int, item: MaintenanceItem) -> bool:
    """La tâche lancée pour cette machine tourne-t-elle encore chez Proxmox (Kaji a redémarré pendant qu'elle migrait) ?"""
    if item.status != "migrating" or not item.upid or not item.source:
        return False
    try:
        st = await _px(db, factory, conn_id, "get", f"/nodes/{item.source}/tasks/{item.upid}/status")
    except HTTPException:
        return False
    return isinstance(st, dict) and st.get("status") == "running"


async def _busy(db: Session, factory: Factory, run: MaintenanceRun) -> set[int]:
    return {i.vmid for i in items_of(db, run.id) if await _still_running(db, factory, run.connection_id, i)}


# ---------- état en base ----------

def items_of(db: Session, run_id: int) -> list[MaintenanceItem]:
    return list(db.scalars(select(MaintenanceItem).where(MaintenanceItem.run_id == run_id).order_by(MaintenanceItem.pos)))


def _reconcile(db: Session, run: MaintenanceRun) -> MaintenanceRun:
    """« En cours » sans tâche vivante : Kaji a redémarré (un seul processus, `--workers 1`)."""
    if run.status == "running" and run.id not in _tasks:
        db.refresh(run)                       # la tâche a pu finir entre la lecture et ici
        if run.status == "running":
            run.status, run.error = "interrupted", INTERRUPTED
            db.commit()
    return run


def open_run(db: Session, conn_id: int) -> MaintenanceRun | None:
    run = db.scalars(select(MaintenanceRun).where(MaintenanceRun.connection_id == conn_id, MaintenanceRun.closed.is_(False))).first()
    return _reconcile(db, run) if run else None


def last_closed(db: Session, conn_id: int) -> MaintenanceRun | None:
    return db.scalars(select(MaintenanceRun).where(MaintenanceRun.connection_id == conn_id, MaintenanceRun.closed.is_(True))
                      .order_by(MaintenanceRun.id.desc())).first()


def get_run(db: Session, conn_id: int, run_id: int) -> MaintenanceRun:
    run = db.get(MaintenanceRun, run_id)
    if run is None or run.connection_id != conn_id:
        raise HTTPException(404, "Maintenance introuvable")
    return _reconcile(db, run)


def shape_run(db: Session, run: MaintenanceRun) -> dict:
    keys = ("vmid", "name", "was_running", "origin", "target", "status", "detail")
    return {"id": run.id, "node": run.node, "phase": run.phase, "status": run.status, "error": run.error, "stop_requested": run.stop_requested,
            "closed": run.closed, "with_local_disks": run.with_local_disks, "created_by": run.created_by, "created_at": run.created_at.isoformat(),
            "items": [{**{k: getattr(i, k) for k in keys}, "type": i.gtype} for i in items_of(db, run.id)]}


def _audit(db, run: MaintenanceRun, username: str, action: str, target: str, status="started", detail=None, upid=None):
    audit.record(db, username=username, connection_id=run.connection_id, action=f"maintenance-{action}", target=target, status=status, detail=detail, upid=upid)


def _consent(plan: dict, accept_running: bool, accept_remaining: bool):
    if plan["blocked"]:
        raise HTTPException(409, plan["blocked"])
    if any(m["running"] and m["mode"] for m in plan["machines"]) and not accept_running:
        raise HTTPException(409, NEED_DOWNTIME)
    if any(m["reason"] and m["reason"] != spec.MODEL for m in plan["machines"]) and not accept_remaining:
        raise HTTPException(409, NEED_REMAINING)


def _must_be_idle(run: MaintenanceRun):
    if run.closed:
        raise HTTPException(409, CLOSED)
    if run.status == "running":
        raise HTTPException(409, BUSY)


def _launch(db: Session, run: MaintenanceRun, factory: Factory, username: str, rules: list[str] = ()):
    run.status, run.error, run.stop_requested = "running", None, False
    db.commit()
    _tasks[run.id] = asyncio.create_task(_execute(run.id, factory, username, list(rules)))


def _consent_rules(plan: dict, accept_rules: bool) -> list[str]:
    names = [r["rule"] for r in plan["ha_rules"]]
    if names and not accept_rules:
        raise HTTPException(409, NEED_RULES)
    return names


async def release(db: Session, factory: Factory, run: MaintenanceRun, username: str) -> None:
    """Après une clôture ou un échec : remet les règles HA de cette maintenance si cela ne déplace aucune machine ; sinon elles restent signalées."""
    await affinity.restore_if_safe(db, factory, run.connection_id, affinity.pending(db, run.connection_id, run.id), username)


async def wait(run_id: int) -> None:
    """Attend la fin des migrations en cours (sans effet s'il n'y en a pas)."""
    if task := _tasks.get(run_id):
        await asyncio.shield(task)


async def start_drain(db: Session, factory: Factory, conn_id: int, node: str, username: str, *, with_local_disks: bool = True,
                      target: str | None = None, accept_running: bool = False, accept_remaining: bool = False, accept_rules: bool = False) -> MaintenanceRun:
    """Ouvre la maintenance et lance le vidage en tâche de fond (ne bloque pas)."""
    if open_run(db, conn_id):
        raise HTTPException(409, OPEN_ELSEWHERE)
    plan = await build_plan(db, factory, conn_id, node, with_local_disks=with_local_disks, target=target)
    _consent(plan, accept_running, accept_remaining)
    rules = _consent_rules(plan, accept_rules)
    if open_run(db, conn_id):                       # revérifié APRÈS les lectures : aucune attente entre ceci et l'insertion
        raise HTTPException(409, OPEN_ELSEWHERE)
    run = MaintenanceRun(connection_id=conn_id, node=node, created_by=username, with_local_disks=with_local_disks, status="running")
    db.add(run)
    db.flush()
    for pos, m in enumerate(plan["machines"]):
        db.add(MaintenanceItem(run_id=run.id, pos=pos, vmid=m["vmid"], gtype=m["type"], name=m["name"], was_running=m["running"],
                               live_ok=m["running"], origin=node, target=m["target"],
                               status="pending" if m["target"] else "stayed", detail=m["reason"]))
    _launch(db, run, factory, username, rules)
    _audit(db, run, username, "enter", f"node/{node}", detail=f"{sum(1 for m in plan['machines'] if m['target'])} machine(s) à déplacer")
    return run


def _to_return(db: Session, run: MaintenanceRun) -> list[MaintenanceItem]:
    """Les machines qui ont (peut-être) quitté le nœud."""
    wanted = ("moved", "failed", "migrating")
    return [i for i in items_of(db, run.id) if i.status in wanted]


async def plan_restore(db: Session, factory: Factory, run: MaintenanceRun) -> dict:
    """Aperçu du retour ; une machine dont la migration tourne encore n'y figure pas (la tâche de fond la reprend)."""
    if run.closed:
        raise HTTPException(409, CLOSED)
    busy = await _busy(db, factory, run)
    return await _plan_return(db, factory, run.connection_id, run.node, [i for i in _to_return(db, run) if i.vmid not in busy], run.with_local_disks)


def _queue_return(db: Session, run: MaintenanceRun, plan: dict):
    """Met les machines du plan dans la file du retour ; celles qui ne peuvent pas revenir sont notées « en échec » avec la raison (et restent à reprendre)."""
    by_vmid = {m["vmid"]: m for m in plan["machines"]}
    for item in items_of(db, run.id):
        if m := by_vmid.get(item.vmid):
            if m["reason"]:
                item.status, item.detail = "failed", m["reason"]
            else:
                item.status, item.detail, item.live_ok, item.upid = "moved", None, m["running"], None
        elif item.status == "pending":
            item.status, item.detail = "stayed", NEVER_MOVED


async def start_restore(db: Session, factory: Factory, run: MaintenanceRun, username: str, *, accept_running: bool = False,
                        accept_remaining: bool = False) -> MaintenanceRun:
    """Sortie de maintenance : remet chaque machine sur son nœud d'origine, en tâche de fond."""
    _must_be_idle(run)
    plan = await plan_restore(db, factory, run)                   # sans les machines encore en cours de migration : suivies telles quelles
    _consent(plan, accept_running, accept_remaining)
    db.refresh(run)
    _must_be_idle(run)
    _queue_return(db, run, plan)
    run.phase = "restore"
    _launch(db, run, factory, username)
    _audit(db, run, username, "exit", f"node/{run.node}")
    return run


async def resume(db: Session, factory: Factory, run: MaintenanceRun, username: str, *, accept_running: bool = False,
                 accept_remaining: bool = False, accept_rules: bool = False) -> MaintenanceRun:
    """Reprend la phase en cours après un arrêt, un échec ou un redémarrage : tout est revérifié."""
    _must_be_idle(run)
    if run.phase == "restore":
        return await start_restore(db, factory, run, username, accept_running=accept_running, accept_remaining=accept_remaining)
    busy = await _busy(db, factory, run)
    plan = await build_plan(db, factory, run.connection_id, run.node, with_local_disks=run.with_local_disks)
    plan["machines"] = [m for m in plan["machines"] if m["vmid"] not in busy]
    _consent(plan, accept_running, accept_remaining)
    rules = _consent_rules(plan, accept_rules)
    db.refresh(run)
    _must_be_idle(run)
    known = {i.vmid: i for i in items_of(db, run.id)}
    by_vmid = {m["vmid"]: m for m in plan["machines"]}       # ce qui est ENCORE sur le nœud
    for item in known.values():
        m = by_vmid.get(item.vmid)
        if m:
            item.status, item.target, item.detail = "pending" if m["target"] else "stayed", m["target"], m["reason"]
            item.live_ok, item.upid = m["running"], None
        elif item.status in ("pending", "failed", "migrating"):
            item.status = "migrating"                             # partie entre-temps : la tâche de fond vérifie où elle est
    for pos, m in enumerate((m for m in plan["machines"] if m["vmid"] not in known), start=len(known)):
        db.add(MaintenanceItem(run_id=run.id, pos=pos, vmid=m["vmid"], gtype=m["type"], name=m["name"], was_running=m["running"], live_ok=m["running"],
                               origin=run.node, target=m["target"], status="pending" if m["target"] else "stayed", detail=m["reason"]))
    _launch(db, run, factory, username, rules)
    _audit(db, run, username, "resume", f"node/{run.node}")
    return run


def request_stop(db: Session, run: MaintenanceRun, username: str, *, cancel_task: bool = True) -> MaintenanceRun:
    """Arrêt immédiat : la tâche de fond ne lance plus rien et annule la migration Proxmox en cours.
    `cancel_task=False` : plus AUCUNE écriture sur le cluster, la migration déjà partie se termine seule (et reste suivie)."""
    if run.closed or run.status != "running":
        raise HTTPException(409, NOT_RUNNING)
    run.stop_requested, run.cancel_task = True, cancel_task
    db.commit()
    _audit(db, run, username, "stop", f"node/{run.node}")
    return run


def close_run(db: Session, run: MaintenanceRun, username: str) -> MaintenanceRun:
    """Quitte la maintenance SANS rien remettre : l'origine des machines n'est plus suivie."""
    _must_be_idle(run)
    run.closed = True
    db.commit()
    _audit(db, run, username, "close", f"node/{run.node}", detail="sans remettre les machines")
    return run


# ---------- exécution ----------

class _Stop(Exception):
    """Arrêt demandé par l'utilisateur."""


class _Fail(Exception):
    """Échec d'une machine : tout s'arrête là."""


def _check_stop(db: Session, run: MaintenanceRun):
    db.refresh(run)
    if run.stop_requested:
        raise _Stop


async def _find(db, factory, conn_id, vmid) -> dict | None:
    return _guests(await _px(db, factory, conn_id, "get", "/cluster/resources", type="vm")).get(vmid)


async def _follow(db: Session, factory: Factory, run: MaintenanceRun, item: MaintenanceItem) -> None:
    """Attend la fin de la tâche Proxmox de la machine ; sur demande d'arrêt, l'annule (une fois) puis attend qu'elle finisse."""
    path = f"/nodes/{item.source}/tasks/{item.upid}"
    loop = asyncio.get_running_loop()
    deadline, errors, cancelled = loop.time() + TASK_SECONDS, 0, False
    while True:
        db.refresh(run)
        if run.stop_requested and run.cancel_task and not cancelled:
            cancelled = True
            try:
                await _px(db, factory, run.connection_id, "delete", path)
            except HTTPException as e:
                _audit(db, run, run.created_by, "stop", path[:200], status="error", detail=str(e.detail))
        try:
            st = await _px(db, factory, run.connection_id, "get", f"{path}/status")
            errors = 0
        except HTTPException:
            st, errors = None, errors + 1
        if isinstance(st, dict) and st.get("status") != "running":
            exit_status = str(st.get("exitstatus") or "")
            if cancelled:
                raise _Stop
            if exit_status != "OK" and not exit_status.startswith("WARNINGS"):
                raise _Fail(f"{TASK_FAILED} ({exit_status[:120]})")
            return
        if errors >= READ_ERRORS or loop.time() > deadline:
            raise _Stop if cancelled else _Fail(TASK_LOST)
        await asyncio.sleep(POLL)


async def _arrive(db, factory, run, item, dest: str) -> None:
    """La tâche finie ne suffit pas (la HA migre ensuite) : la machine doit ÊTRE sur la destination, et en marche si elle l'était."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + ARRIVAL_SECONDS
    while True:
        g = await _find(db, factory, run.connection_id, item.vmid)
        if g and g["node"] == dest and not g["lock"] and (not item.live_ok or g["status"] == "running"):
            return
        _check_stop(db, run)
        if loop.time() > deadline:
            raise _Fail(NOT_ARRIVED)
        await asyncio.sleep(POLL)


async def _move(db: Session, factory: Factory, run: MaintenanceRun, item: MaintenanceItem, username: str) -> None:
    """Migre UNE machine vers sa destination (ou constate qu'elle y est déjà), après avoir tout revérifié."""
    conn_id = run.connection_id
    drain = run.phase == "drain"
    dest, done = (item.target, "moved") if drain else (item.origin, "returned")

    def finish(status, detail=None):
        item.status, item.detail = status, detail
        db.commit()

    _check_stop(db, run)
    if await _still_running(db, factory, conn_id, item):                   # reprise : on suit la tâche lancée avant, sans en relancer une
        await _follow(db, factory, run, item)
        await _arrive(db, factory, run, item, dest)
        return finish(done)
    state, nodes, resources, storages = await _cluster(db, factory, conn_id)
    g = _guests(resources).get(item.vmid)
    if g is None or g["type"] != item.gtype:
        raise _Fail(GONE)
    if g["node"] == dest:
        return finish(done)
    if drain and g["node"] != item.origin:
        return finish("stayed", ELSEWHERE)
    if state["quorate"] is False:
        raise _Fail(spec.NOT_QUORATE)
    online = [n["name"] for n in state["nodes"] if n["online"]]
    dest_now, reason, _ = await _assess(db, factory, conn_id, g, online, [dest] if dest in online else [], storages,
                                        spec.Placement(spec.free_ram(nodes), storages), run.with_local_disks)
    if reason or dest_now != dest:
        raise _Fail(reason or spec.NO_NODE)
    running = g["status"] != "stopped"
    if running and not item.live_ok:
        raise _Fail(STARTED_SINCE)
    item.live_ok = running
    _check_stop(db, run)                                                   # dernier contrôle avant d'écrire
    params = migrate_params(item.gtype, running, dest, run.with_local_disks)
    name = f"{item.gtype}/{item.vmid}@{g['node']}"
    try:
        upid = await _px(db, factory, conn_id, "post", f"/nodes/{g['node']}/{item.gtype}/{item.vmid}/migrate", **params)
    except HTTPException as e:
        _audit(db, run, username, "migrate", name, status="error", detail=str(e.detail))
        raise _Fail(str(e.detail)) from None
    ok = isinstance(upid, str) and UPID.fullmatch(upid) is not None
    item.status, item.source, item.upid = "migrating", g["node"], upid if ok else None
    db.commit()
    _audit(db, run, username, "migrate", name, detail=f"-> {dest}", upid=item.upid)
    if not ok:
        raise _Fail(TASK_LOST)
    await _follow(db, factory, run, item)
    await _arrive(db, factory, run, item, dest)
    finish(done)


async def _settle(db: Session, factory: Factory, run: MaintenanceRun, item: MaintenanceItem, status: str, detail: str) -> None:
    """Après un arrêt ou un échec : note où la machine est VRAIMENT (la migration a pu aboutir malgré tout)."""
    dest = item.target if run.phase == "drain" else item.origin
    try:
        g = await _find(db, factory, run.connection_id, item.vmid)
    except HTTPException:
        g = None
    if g and g["node"] == dest and status == "stopped":
        item.status, item.detail = ("moved" if run.phase == "drain" else "returned"), None
    else:
        if status == "failed":
            item.status = "failed"
        elif item.status == "migrating":
            item.status = "pending" if run.phase == "drain" else "moved"
        item.detail = detail[:300]
    db.commit()


async def _suspend_rules(db: Session, factory: Factory, run: MaintenanceRun, names: list[str], username: str) -> None:
    """Met les règles confirmées de côté (stop relu avant chaque écriture), puis laisse un tour au CRM. Chaque machine est ensuite revérifiée avant de partir."""
    changed = False
    for name in names:
        _check_stop(db, run)
        changed = await affinity.suspend(db, factory, run, name, username) or changed
    if changed:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + CRM_ROUND
        while loop.time() < deadline:
            _check_stop(db, run)
            await asyncio.sleep(min(POLL, CRM_ROUND))


async def _execute(run_id: int, factory: Factory, username: str, rules: list[str]) -> None:
    """La tâche de fond : une machine à la fois, arrêt au premier échec."""
    with Session(get_engine(), expire_on_commit=False) as db:
        run = db.get(MaintenanceRun, run_id)
        item = None
        try:
            if run.phase == "drain":
                await _suspend_rules(db, factory, run, rules, username)
            queue = ("pending", "migrating") if run.phase == "drain" else ("moved", "migrating")
            for item in [i for i in items_of(db, run_id) if i.status in queue]:
                await _move(db, factory, run, item, username)
                item = None
            left = run.phase == "restore" and any(i.status == "failed" for i in items_of(db, run_id))
            error = FAILED_RETURN if left else None
            if run.phase == "restore" and not left:               # nœud en ligne et machines revenues : les règles reviennent, puis seulement la clôture
                _check_stop(db, run)
                if not await affinity.restore_all(db, factory, affinity.pending(db, run.connection_id, run.id), username):
                    error, left = RULES_LEFT, True
                else:                                             # celles qu'une maintenance précédente avait laissées
                    await affinity.restore_if_safe(db, factory, run.connection_id, affinity.pending(db, run.connection_id), username)
            run.status, run.error = ("failed", error) if left else ("ok", None)
            run.closed = run.phase == "restore" and not left
            db.commit()
        except _Stop:
            if item is not None:
                await _settle(db, factory, run, item, "stopped", STOPPED)
            run.status, run.error = "stopped", None
            db.commit()
        except asyncio.CancelledError:                     # arrêt de Kaji : la ligne reste « running », elle sera vue « interrompue »
            raise
        except Exception as e:
            if isinstance(e, (_Fail, HTTPException)):
                reason = str(e.detail if isinstance(e, HTTPException) else e)
            else:
                log.exception("maintenance %s", run_id)
                reason = UNEXPECTED
            db.rollback()
            if item is not None:
                await _settle(db, factory, run, item, "failed", reason)
            run.status, run.error = "failed", reason[:300]
            db.commit()
            _audit(db, run, username, "enter" if run.phase == "drain" else "exit", f"node/{run.node}", status="error", detail=reason)
            if run.phase == "drain":
                await release(db, factory, run, username)
        finally:
            _tasks.pop(run_id, None)
