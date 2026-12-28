"""Mise à jour du cluster nœud par nœud : vérifications préalables et enchaînement (vider, mettre à jour, redémarrer, contrôler, remettre), arrêt et reprise.

Proxmox n'installe aucun paquet par son API : l'installation se fait dans le terminal `root@pam` de la page « Mises à jour » (`routers/node_upgrade.py`). Kaji
s'arrête donc à cette étape, puis vérifie qu'il ne reste aucun paquet avant de redémarrer. Le déplacement des machines est celui du mode maintenance (`maintenance.py`).

Règles : arrêt au moindre doute (état `failed`, rien n'est rejoué tout seul) ; `stop_requested` est relu juste avant chaque écriture ; la demande de redémarrage
est mémorisée AVANT d'être envoyée, et n'est jamais renvoyée tant qu'on ne sait pas si elle a été reçue.
"""
import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Session

from . import audit, maintenance, pveidentity
from .backupcoverage import blind, collect, problems
from .config import get_settings
from .db import get_engine
from .models import ClusterUpdate
from .routers.cluster import Factory, _px, shape_guests, shape_status
from .routers.connections import _get_or_404, _params
from .upgradespec import blockers, reboot_advised
from .witness import witness_nodes

log = logging.getLogger("kaji.clusterupdate")

POLL = 5.0                        # secondes entre deux lectures pendant une attente
TASK_TIMEOUT = 600.0              # `apt update`
MAINTENANCE_TIMEOUT = 6 * 3600.0  # migrations (disques locaux compris)
REBOOT_TIMEOUT = 1200.0           # redémarrage d'un nœud
HEALTH_TIMEOUT = 1800.0           # quorum, nœuds, Ceph de nouveau sains après le redémarrage
BACKUP_DAYS = 7
NODE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-]{0,62}")          # vient de Proxmox et entre dans des chemins : borné
BUSY_TASKS = ("vzdump", "qmigrate", "vzmigrate", "qmrestore", "vzrestore", "hamigrate")
ACTIVE = ("running", "waiting", "stopped", "failed", "interrupted")

TASKS: dict[int, asyncio.Task] = {}


class Halt(Exception):
    """Un contrôle ne passe pas : la mise à jour s'arrête là. `code` est traduit par l'interface."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code, self.detail = code, detail[:400]


class Stopped(Exception):
    """Arrêt demandé : plus aucune écriture."""


# ------------------------------------------------------------------ lectures

async def _read(db: Session, factory: Factory, conn_id: int, url: str, /, **params):
    """Lecture Proxmox ; toute erreur arrête la mise à jour (jamais d'état deviné)."""
    try:
        return await _px(db, factory, conn_id, "get", url, **params)
    except HTTPException as e:
        raise Halt("unreadable", f"{url} : {e.detail}") from None


async def cluster_state(db, factory, conn_id: int) -> dict:
    data = await _read(db, factory, conn_id, "/cluster/status")
    state = shape_status(data if isinstance(data, list) else [])
    state["nodes"] = sorted((n for n in state["nodes"] if isinstance(n.get("name"), str) and NODE_NAME.fullmatch(n["name"])), key=lambda n: n["name"])
    if not state["nodes"]:
        raise Halt("unreadable", "/cluster/status")
    return state


async def ceph_health(db, factory, conn_id: int, online: list[str]) -> str | None:
    """`None` : pas de Ceph. Sinon `HEALTH_OK`, `HEALTH_WARN`, `HEALTH_ERR` ou `UNREADABLE`."""
    conn = _get_or_404(db, conn_id)
    failed = False
    for node in online:
        client = factory(**_params(conn))
        try:
            data = await client.get(f"/nodes/{node}/ceph/status")
        except httpx.HTTPStatusError as e:
            text = f"{e.response.reason_phrase} {e.response.text}".lower()
            if e.response.status_code != 500 or not ("not installed" in text or "not initialized" in text):
                failed = True
            continue
        except httpx.HTTPError:
            failed = True
            continue
        finally:
            await client.aclose()
        health = data.get("health") if isinstance(data, dict) else None
        value = health.get("status") if isinstance(health, dict) else None
        return value if value in ("HEALTH_OK", "HEALTH_WARN", "HEALTH_ERR") else "UNREADABLE"
    return "UNREADABLE" if failed else None


async def ha_errors(db, factory, conn_id: int) -> tuple[list[str], int]:
    """`(services HA en erreur, nombre de ressources HA)`."""
    status = await _read(db, factory, conn_id, "/cluster/ha/status/current")
    resources = await _read(db, factory, conn_id, "/cluster/ha/resources")
    rows = [r for r in status if isinstance(r, dict)] if isinstance(status, list) else []
    bad = [str(r.get("sid") or r.get("id"))[:40] for r in rows if r.get("type") == "service" and r.get("state") in ("error", "fence", "recovery")]
    return bad, len(resources) if isinstance(resources, list) else 0


async def health_problem(db, factory, conn_id: int) -> tuple[str, str] | None:
    """Le premier problème de santé du cluster, ou `None` : quorum, tous les nœuds en ligne, HA sans erreur, Ceph `HEALTH_OK`."""
    state = await cluster_state(db, factory, conn_id)
    if state["quorate"] is False:
        return "quorum", ""
    offline = [n["name"] for n in state["nodes"] if not n["online"]]
    if offline:
        return "node_offline", ", ".join(offline)
    bad, _ = await ha_errors(db, factory, conn_id)
    if bad:
        return "ha_error", ", ".join(bad)
    ceph = await ceph_health(db, factory, conn_id, [n["name"] for n in state["nodes"]])
    if ceph not in (None, "HEALTH_OK"):
        return "ceph", ceph
    return None


async def guests_of(db, factory, conn_id: int) -> list[dict]:
    data = await _read(db, factory, conn_id, "/cluster/resources", type="vm")
    return shape_guests(data if isinstance(data, list) else [])


async def node_packages(db, factory, conn_id: int, node: str) -> tuple[int, bool]:
    """`(paquets à installer, redémarrage conseillé)` d'après le dernier `apt update`."""
    updates = await _read(db, factory, conn_id, f"/nodes/{node}/apt/update")
    if not isinstance(updates, list):
        raise Halt("unreadable", f"/nodes/{node}/apt/update")
    versions = await _read(db, factory, conn_id, f"/nodes/{node}/apt/versions")
    return len(updates), bool(reboot_advised(versions))


# ------------------------------------------------------------------ vérifications préalables

def _check(out: list, code: str, level: str, node: str | None = None, detail: str = "", accept: str | None = None):
    out.append({"code": code, "level": level, "node": node, "detail": detail[:400], "accept": accept})


async def preflight(db: Session, factory: Factory, conn_id: int, *, backup_days: int = BACKUP_DAYS) -> dict:
    """Tout ce qu'il faut savoir avant de lancer, sans aucune écriture. `level` : `ok`, `warn`, `block` ; un `block` avec `accept` se lève en l'acceptant."""
    checks: list[dict] = []
    conn = _get_or_404(db, conn_id)
    state = await cluster_state(db, factory, conn_id)
    names = [n["name"] for n in state["nodes"]]
    online = [n["name"] for n in state["nodes"] if n["online"]]
    offline = [n for n in names if n not in online]
    _check(checks, "quorum", "block" if state["quorate"] is False else "ok")
    _check(checks, "node_offline", "block" if offline else "ok", detail=", ".join(offline))

    ceph = await ceph_health(db, factory, conn_id, online)
    if ceph is not None:
        _check(checks, "ceph", "ok" if ceph == "HEALTH_OK" else "block", detail=ceph)
    bad, ha_count = await ha_errors(db, factory, conn_id)
    _check(checks, "ha_error", "block" if bad else "ok", detail=", ".join(bad))

    if len(names) < 2:
        _check(checks, "single_node", "block")
    elif (len(names) - 1) * 2 <= len(names):
        # avec la HA, un nœud qui perd le quorum est redémarré par son watchdog : jamais acceptable
        _check(checks, "quorum_loss_ha" if ha_count else "quorum_loss", "block", accept=None if ha_count else "quorum_loss")

    tasks = await _read(db, factory, conn_id, "/cluster/tasks")
    busy = sorted({f"{t.get('type')} {t.get('id') or ''}".strip()[:40] for t in (tasks if isinstance(tasks, list) else [])
                   if isinstance(t, dict) and t.get("type") in BUSY_TASKS and not t.get("endtime")})
    _check(checks, "busy", "block" if busy else "ok", detail=", ".join(busy[:10]))

    async def px(url: str, /, **params):                      # `path` est aussi un paramètre de Proxmox
        return await _px(db, factory, conn_id, "get", url, **params)

    try:
        data = await collect(px,
                             await _read(db, factory, conn_id, "/cluster/resources"))
        if blind(data):
            _check(checks, "backups_unknown", "block", accept="backups")
        else:
            late = problems(data, backup_days, datetime.now(timezone.utc))
            if late and data["unreadable"]:                 # lecture partielle : « pas vue » ne veut pas dire « aucune sauvegarde »
                _check(checks, "backups_unknown", "block", detail=", ".join(sorted({u["message"] for u in data["unreadable"]})), accept="backups")
                late = None
            if late is not None:
                _check(checks, "backups", "block" if late else "ok", detail=", ".join(str(g["vmid"]) for g in late[:40]), accept="backups" if late else None)
    except HTTPException as e:
        _check(checks, "backups_unknown", "block", detail=str(e.detail), accept="backups")

    if maintenance.open_run(db, conn_id) is not None:
        _check(checks, "maintenance_open", "block")

    protected = get_settings().protected_vmids
    guests = await guests_of(db, factory, conn_id)
    kaji_nodes = {g["node"] for g in guests if g.get("vmid") in protected and g.get("status") == "running"}
    if not protected:
        _check(checks, "kaji_unknown", "block", accept="kaji_outside")

    witnesses = witness_nodes(db, conn_id)
    nodes = []
    for n in state["nodes"]:
        name = n["name"]
        item = {"node": name, "online": n["online"], "witness": name in witnesses, "kaji": name in kaji_nodes,
                "packages": None, "reboot_advised": None, "machines": []}
        nodes.append(item)
        if str(conn.host) in (name, n.get("ip")):
            _check(checks, "connection_node", "warn", node=name)
        if not n["online"]:
            continue
        try:
            item["packages"], item["reboot_advised"] = await node_packages(db, factory, conn_id, name)
        except Halt as e:
            _check(checks, "packages_unreadable", "block", node=name, detail=e.detail)
        try:
            perms = await _read(db, factory, conn_id, "/access/permissions", path=f"/nodes/{name}")
            held = perms.get(f"/nodes/{name}") if isinstance(perms, dict) else None
            missing = [p for p in ("Sys.Modify", "Sys.PowerMgmt") if p not in (held or {})]
            if missing:
                _check(checks, "rights", "block", node=name, detail=", ".join(missing))
        except Halt as e:
            _check(checks, "rights", "block", node=name, detail=e.detail)
        if name in witnesses:
            if any(g["node"] == name and g.get("status") != "stopped" and not g.get("template") for g in guests):
                _check(checks, "witness_busy", "block", node=name)
            continue
        try:
            plan = await maintenance.build_plan(db, factory, conn_id, name)
        except HTTPException as e:
            _check(checks, "drain_blocked", "block", node=name, detail=str(e.detail))
            continue
        item["machines"] = plan["machines"]
        if rules := plan.get("ha_rules"):
            code = "ha_rules_off" if any(r["mode"] == "disable" for r in rules) else "ha_rules_restrict"
            _check(checks, code, "warn", node=name, detail=", ".join(f"{r['rule']} ({', '.join(r['resources'])})" for r in rules))
        if plan.get("blocked"):
            _check(checks, "drain_blocked", "block", node=name, detail=plan["blocked"])
        stuck = [m for m in plan["machines"] if m.get("reason") and m.get("running") and m["vmid"] not in protected]
        if stuck:
            _check(checks, "unmovable", "block", node=name, detail=", ".join(str(m["vmid"]) for m in stuck))
    if not any(i["packages"] or i["reboot_advised"] for i in nodes):
        _check(checks, "nothing", "warn")
    _check(checks, "manual_upgrade", "warn")
    return {"name": conn.name, "nodes": nodes, "checks": checks}


def blocking(plan: dict, accept: set[str]) -> list[dict]:
    return [c for c in plan["checks"] if c["level"] == "block" and not (c["accept"] and c["accept"] in accept)]


def order(nodes: list[dict]) -> list[dict]:
    """Témoin d'abord (rien à déplacer), puis les autres par nom ; le nœud qui porte Kaji en dernier."""
    return sorted(nodes, key=lambda n: (n["kaji"], not n["witness"], n["node"]))


# ------------------------------------------------------------------ état

def nodes_of(run: ClusterUpdate) -> list[dict]:
    return json.loads(run.nodes_json)


def save(db: Session, run: ClusterUpdate, nodes: list[dict]) -> None:
    run.nodes_json = json.dumps(nodes)
    db.commit()


def latest(db: Session, conn_id: int) -> ClusterUpdate | None:
    run = db.scalars(select(ClusterUpdate).where(ClusterUpdate.connection_id == conn_id).order_by(ClusterUpdate.id.desc()).limit(1)).first()
    if run is None:
        return None
    task = TASKS.get(run.id)
    if run.status == "running" and (task is None or task.done()):       # Kaji a redémarré : rien ne tourne plus, et rien ne repart tout seul
        run.status = "interrupted"
        db.commit()
    return run


def is_open(run: ClusterUpdate | None) -> bool:
    return run is not None and not run.closed and run.status in ACTIVE


def create(db: Session, conn_id: int, username: str, chosen: list[dict]) -> ClusterUpdate:
    nodes = [{"node": n["node"], "witness": n["witness"], "step": "todo", "packages": n["packages"]} for n in order(chosen)]
    run = ClusterUpdate(connection_id=conn_id, status="running", created_by=username, nodes_json=json.dumps(nodes), current=0,
                        stop_requested=False, closed=False)
    db.add(run)
    db.commit()
    return run


# ------------------------------------------------------------------ enchaînement

class Engine:
    def __init__(self, db: Session, factory: Factory, run: ClusterUpdate, username: str):
        self.db, self.factory, self.run, self.username = db, factory, run, username
        self.conn_id = run.connection_id
        self.nodes = nodes_of(run)

    def guard(self) -> None:
        """Juste avant toute écriture, sans attente entre cette lecture et l'envoi."""
        try:
            self.db.refresh(self.run)
        except InvalidRequestError:                            # la connexion (et cette ligne) ont été supprimées
            raise Stopped() from None
        if self.run.stop_requested or self.run.closed:
            raise Stopped()

    def step(self, node: dict, value: str) -> None:
        self.guard()
        node["step"] = value
        save(self.db, self.run, self.nodes)

    def log(self, action: str, node: str, status: str, detail: str | None = None, upid: str | None = None) -> None:
        audit.record(self.db, username=self.username, connection_id=self.conn_id, action=action, target=f"node/{node}", status=status,
                     detail=detail, upid=upid)

    async def pause(self) -> None:
        await asyncio.sleep(POLL)
        self.guard()

    async def write(self, method: str, path: str, action: str, node: str, **params):
        self.guard()
        try:
            reply = await _px(self.db, self.factory, self.conn_id, method, path, **params)
        except HTTPException as e:
            self.log(action, node, "error", str(e.detail))
            raise Halt("write_failed", f"{path} : {e.detail}") from None
        self.log(action, node, "started", upid=reply if isinstance(reply, str) and reply.startswith("UPID:") else None)
        return reply

    async def require_healthy(self) -> None:
        problem = await health_problem(self.db, self.factory, self.conn_id)
        if problem:
            raise Halt(*problem)

    async def refresh_packages(self, node: str) -> tuple[int, bool]:
        upid = await self.write("post", f"/nodes/{node}/apt/update", "cluster-update-apt", node)
        if not isinstance(upid, str) or not upid.startswith("UPID:"):
            raise Halt("apt_failed", "pas de tâche")
        deadline = time.monotonic() + TASK_TIMEOUT
        while True:
            task = await _read(self.db, self.factory, self.conn_id, f"/nodes/{node}/tasks/{upid}/status")
            if isinstance(task, dict) and task.get("status") == "stopped":
                status = str(task.get("exitstatus", ""))
                if status != "OK" and not status.startswith("WARNINGS"):
                    raise Halt("apt_failed", status)
                return await node_packages(self.db, self.factory, self.conn_id, node)
            if time.monotonic() >= deadline:
                raise Halt("apt_failed", "délai dépassé")
            await self.pause()

    async def require_empty(self, node: str) -> None:
        try:
            found = blockers(await _read(self.db, self.factory, self.conn_id, f"/nodes/{node}/qemu"),
                             await _read(self.db, self.factory, self.conn_id, f"/nodes/{node}/lxc"))
        except (TypeError, ValueError):
            found = None
        if found is None:
            raise Halt("unreadable", f"/nodes/{node}")
        if found:
            raise Halt("not_empty", ", ".join(str(g["vmid"]) for g in found[:40]))

    async def follow_maintenance(self, run) -> None:
        """Attend la fin du travail du mode maintenance (relu en base : l'attendre directement l'annulerait avec nous)."""
        deadline = time.monotonic() + MAINTENANCE_TIMEOUT
        while True:
            self.db.refresh(run)
            if run.status != "running":
                break
            if time.monotonic() >= deadline:
                raise Halt("maintenance", "délai dépassé")
            await self.pause()
        if run.status != "ok":
            raise Halt("maintenance", run.error or run.status)

    def maintenance_run(self, node: str, phase: str):
        run = maintenance.open_run(self.db, self.conn_id)
        if run is None:
            return None
        if run.node != node or (phase == "drain" and run.phase != "drain"):
            raise Halt("maintenance_open", run.node)
        return run

    async def drain(self, node: dict) -> None:
        name = node["node"]
        run = self.maintenance_run(name, "drain")
        self.guard()
        try:
            if run is None:
                plan = await maintenance.build_plan(self.db, self.factory, self.conn_id, name)
                if plan.get("blocked"):
                    raise Halt("maintenance", plan["blocked"])
                if not plan["machines"]:
                    return
                self.guard()
                run = await maintenance.start_drain(self.db, self.factory, self.conn_id, name, self.username,
                                                    accept_running=True, accept_remaining=True, accept_rules=True)
            elif run.status in ("failed", "stopped", "interrupted"):
                run = await maintenance.resume(self.db, self.factory, run, self.username, accept_running=True, accept_remaining=True, accept_rules=True)
        except HTTPException as e:
            raise Halt("maintenance", str(e.detail)) from None
        node["maintenance"] = run.id
        save(self.db, self.run, self.nodes)
        await self.follow_maintenance(run)

    async def restore(self, node: dict) -> None:
        name = node["node"]
        run = self.maintenance_run(name, "restore")
        if run is None:                                        # rien n'avait été vidé, ou les machines ont déjà été remises
            return
        self.guard()
        try:
            if run.phase == "drain":
                moved = any(i["status"] in ("moved", "failed", "migrating") for i in maintenance.shape_run(self.db, run)["items"])
                if not moved:
                    maintenance.close_run(self.db, run, self.username)
                    await maintenance.release(self.db, self.factory, run, self.username)
                    return
                run = await maintenance.start_restore(self.db, self.factory, run, self.username, accept_running=True)
            elif run.status in ("failed", "stopped", "interrupted"):
                run = await maintenance.resume(self.db, self.factory, run, self.username, accept_running=True)
        except HTTPException as e:
            raise Halt("maintenance", str(e.detail)) from None
        await self.follow_maintenance(run)

    async def uptime(self, node: str) -> int | None:
        """Secondes depuis le démarrage du nœud, ou `None` s'il ne répond pas (redémarrage en cours)."""
        try:
            data = await _px(self.db, self.factory, self.conn_id, "get", f"/nodes/{node}/status")
        except HTTPException:
            return None
        value = data.get("uptime") if isinstance(data, dict) else None
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

    async def reboot(self, node: dict) -> None:
        name = node["node"]
        if not node.get("reboot_at"):
            await self.require_healthy()
            await self.require_empty(name)
            if await self.uptime(name) is None:
                raise Halt("unreadable", f"/nodes/{name}/status")
            self.guard()
            node["reboot_at"] = time.time()                    # AVANT l'envoi : on ne redémarre jamais deux fois sur un doute
            save(self.db, self.run, self.nodes)
            try:
                await self.write("post", f"/nodes/{name}/status", "cluster-update-reboot", name, command="reboot")
            except Halt:
                node["reboot_at"] = None                       # refusé par Proxmox : rien n'a été lancé
                save(self.db, self.run, self.nodes)
                raise
        deadline = time.monotonic() + REBOOT_TIMEOUT
        while True:
            up = await self.uptime(name)
            if up is not None and time.time() - up >= node["reboot_at"] - 30:      # démarré après notre demande
                return
            if time.monotonic() >= deadline:
                raise Halt("reboot_timeout", name)
            await self.pause()

    async def wait_healthy(self) -> None:
        deadline = time.monotonic() + HEALTH_TIMEOUT
        while True:
            try:
                problem = await health_problem(self.db, self.factory, self.conn_id)
            except Halt as e:
                problem = (e.code, e.detail)
            if problem is None:
                return
            if time.monotonic() >= deadline:
                raise Halt(*problem)
            await self.pause()

    async def node(self, node: dict) -> str | None:
        """Fait avancer un nœud. Renvoie la raison d'une pause (`upgrade`, `kaji`) ou `None` quand il est terminé."""
        name = node["node"]
        if node["step"] in ("todo", "kaji"):
            await self.require_healthy()
            count, advised = await self.refresh_packages(name)
            node["packages"] = count
            if not count and not advised:
                self.step(node, "skipped")
                return None
            protected = get_settings().protected_vmids
            if any(g["node"] == name and g.get("vmid") in protected and g.get("status") != "stopped" for g in await guests_of(self.db, self.factory, self.conn_id)):
                self.step(node, "kaji")
                return "kaji"
            self.step(node, "drain")
        if node["step"] == "drain":
            if not node["witness"]:
                await self.drain(node)
            await self.require_empty(name)
            if node["packages"]:
                self.step(node, "upgrade")
                return "upgrade"
            self.step(node, "reboot")
        if node["step"] == "upgrade":
            return "upgrade"
        if node["step"] == "verify":
            count, _ = await self.refresh_packages(name)
            if count:
                node["packages"] = count
                self.step(node, "upgrade")
                raise Halt("packages_left", str(count))
            node["packages"] = 0
            self.step(node, "reboot")
        if node["step"] == "reboot":
            await self.reboot(node)
            self.step(node, "check")
        if node["step"] == "check":
            await self.wait_healthy()
            self.step(node, "restore")
        if node["step"] == "restore":
            if not node["witness"]:
                await self.restore(node)
            self.step(node, "done")
        return None

    async def drive(self) -> None:
        while self.run.current < len(self.nodes):
            reason = await self.node(self.nodes[self.run.current])
            self.guard()
            if reason:
                self.run.status, self.run.wait = "waiting", reason
                self.db.commit()
                return
            self.run.current += 1
            self.db.commit()
        self.run.status = "ok"
        self.db.commit()
        audit.record(self.db, username=self.username, connection_id=self.conn_id, action="cluster-update", target="cluster", status="started",
                     detail=f"#{self.run.id} terminée ({len(self.nodes)} nœud(s))")


async def drive(run_id: int, factory: Factory, username: str) -> None:
    get_engine()
    with Session(get_engine()) as db, pveidentity.scope():
        run = db.get(ClusterUpdate, run_id)
        if run is None or run.status != "running":
            return
        engine = Engine(db, factory, run, username)
        try:
            await engine.drive()
            return
        except Stopped:
            return
        except Halt as e:
            code, detail = e.code, e.detail
        except Exception:                                      # jamais de plantage silencieux : la mise à jour s'arrête
            log.exception("mise à jour du cluster #%s", run_id)
            code, detail = "internal", ""
        db.rollback()
        db.refresh(run)
        if run.stop_requested:
            return
        run.status, run.error_code, run.error_detail = "failed", code, detail
        db.commit()
        node = engine.nodes[run.current]["node"] if run.current < len(engine.nodes) else "?"
        engine.log("cluster-update", node, "error", f"#{run.id} arrêtée : {code} {detail}")


def spawn(run_id: int, factory: Factory, username: str) -> None:
    TASKS[run_id] = asyncio.create_task(drive(run_id, factory, username))


def start(db: Session, factory: Factory, run: ClusterUpdate, username: str) -> None:
    """(Re)lance l'enchaînement là où il en est."""
    run.status, run.wait, run.error_code, run.error_detail, run.stop_requested = "running", None, None, None, False
    db.commit()
    spawn(run.id, factory, username)


def request_stop(db: Session, run: ClusterUpdate, username: str) -> None:
    """Arrêt immédiat : plus rien n'est envoyé à Proxmox. Une tâche déjà partie (migration, redémarrage) se termine seule."""
    run.stop_requested, run.status, run.wait = True, "stopped", None
    db.commit()
    task = TASKS.pop(run.id, None)
    if task is not None:
        task.cancel()
    mrun = maintenance.open_run(db, run.connection_id)
    if mrun is not None and mrun.status == "running" and any(n.get("maintenance") == mrun.id for n in nodes_of(run)):
        maintenance.request_stop(db, mrun, username, cancel_task=False)

