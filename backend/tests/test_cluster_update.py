"""Mise à jour du cluster nœud par nœud : vérifications préalables, ordre des écritures, arrêt, reprise, jamais deux redémarrages. Faux Proxmox à état."""
import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app import clusterupdate as cu
from app.config import get_settings
from app.db import get_engine
from app.deps import get_client_factory
from app.main import app
from app.models import AuditLog, ClusterUpdate
from app.proxmox import ProxmoxClient

PWD = "un-mot-de-passe-solide"
BODY = {"name": "lab", "host": "10.0.0.9", "user": "kaji@pve", "token_id": "kaji", "token_secret": "s3cr3t-value-xyz"}
ALL = ["n1", "n2", "n3"]
STATE: dict = {}
WRITES: list[tuple[str, str]] = []


def reset():
    WRITES.clear()
    STATE.clear()
    STATE.update(quorate=1, nodes={n: {"online": 1, "uptime": 100000, "packages": 2, "down_polls": 0} for n in ALL}, guests=[], ceph=None,
                 ha_status=[], ha_resources=[], tasks=[], fail={}, perms={"Sys.Modify": 1, "Sys.PowerMgmt": 1}, backup_age=3600, apt_exit="OK",
                 reboot_stays_down=False, on=None)


def handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path.removeprefix("/api2/json")
    ok = lambda data: httpx.Response(200, json={"data": data})
    if STATE["on"]:
        STATE["on"](request.method, path)
    if (request.method, path) in STATE["fail"]:
        return httpx.Response(STATE["fail"][(request.method, path)], json={"data": None})
    parts = path.strip("/").split("/")
    if request.method == "POST":
        WRITES.append((path, request.content.decode()))
        node = parts[1]
        if path.endswith("/apt/update"):
            return ok(f"UPID:{node}:0001:0002:0003:aptupdate::kaji@pve!kaji:")
        if path == f"/nodes/{node}/status" and request.content == b"command=reboot":
            STATE["nodes"][node].update(down_polls=2, rebooted=True)
            return ok(None)
        return httpx.Response(400, json={"data": None})
    if path == "/cluster/status":
        return ok([{"type": "cluster", "name": "c", "quorate": STATE["quorate"]},
                   *[{"type": "node", "name": n, "online": d["online"], "ip": f"10.0.0.{i + 1}"} for i, (n, d) in enumerate(STATE["nodes"].items())]])
    if path == "/cluster/resources":
        return ok([*[{"type": "node", "node": n, "status": "online" if STATE["nodes"][n]["online"] else "offline"} for n in STATE["nodes"]], *STATE["guests"]])
    if path == "/cluster/tasks":
        return ok(STATE["tasks"])
    if path == "/cluster/ha/status/current":
        return ok(STATE["ha_status"])
    if path == "/cluster/ha/resources":
        return ok(STATE["ha_resources"])
    if path == "/access/permissions":
        p = request.url.params.get("path", "/")
        return ok({p: dict(STATE["perms"], **{"Datastore.Allocate": 1, "VM.Backup": 1})})
    node = parts[1]
    d = STATE["nodes"][node]
    rest = "/".join(parts[2:])
    if rest == "ceph/status":
        if STATE["ceph"] is None:
            return httpx.Response(500, json={"data": None}, extensions={"reason_phrase": b"binary not installed: /usr/bin/ceph-mon"})
        return ok({"health": {"status": STATE["ceph"]}})
    if rest == "status":
        if d["down_polls"] > 0:
            d["down_polls"] -= 1
            return httpx.Response(595, json={"data": None})
        if d.get("rebooted") and not STATE["reboot_stays_down"]:
            return ok({"uptime": 5})
        return ok({"uptime": d["uptime"]})
    if rest == "apt/update":
        return ok([{"Package": f"p{i}", "Version": "2", "OldVersion": "1"} for i in range(d["packages"])])
    if rest == "apt/versions":
        return ok([])
    if rest.startswith("tasks/"):
        return ok({"status": "stopped", "exitstatus": STATE["apt_exit"]})
    if rest in ("qemu", "lxc"):
        return ok([g for g in STATE["guests"] if g["node"] == node and g["type"] == rest])
    if rest == "storage":
        return ok([{"storage": "bk", "shared": 1, "active": 1, "enabled": 1}])
    if rest == "storage/bk/content":
        return ok([{"volid": f"bk:backup/vzdump-{g['type']}-{g['vmid']}-x.zst", "vmid": g["vmid"], "subtype": g["type"],
                    "ctime": int(time.time()) - STATE["backup_age"], "content": "backup"} for g in STATE["guests"]])
    return httpx.Response(404, json={"data": None})


class FakeMaintenance:
    """Le mode maintenance vu de l'orchestration : vider, remettre, arrêter. Les machines changent de nœud dans le faux Proxmox."""

    def __init__(self):
        self.run, self.calls, self.fail_drain, self.stuck, self.planned = None, [], None, {}, []

    def open_run(self, db, conn_id):
        return self.run if self.run and not self.run.closed else None

    async def build_plan(self, db, factory, conn_id, node, **kw):
        self.planned.append(node)
        machines = [{"vmid": g["vmid"], "type": g["type"], "name": g.get("name"), "running": g["status"] == "running", "target": "n2",
                     "mode": None if g["vmid"] in self.stuck else "live", "reason": self.stuck.get(g["vmid"])}
                    for g in STATE["guests"] if g["node"] == node]
        return {"node": node, "blocked": None, "warnings": [], "machines": machines}

    async def start_drain(self, db, factory, conn_id, node, username, **kw):
        self.calls.append(("drain", node, kw))
        moved = [g for g in STATE["guests"] if g["node"] == node and g["vmid"] not in self.stuck]
        for g in moved:
            g.update(node="n2" if node != "n2" else "n3", origin=node)
        self.run = SimpleNamespace(id=len(self.calls), node=node, phase="drain", status="failed" if self.fail_drain else "ok",
                                   error=self.fail_drain, closed=False, moved=moved)
        return self.run

    async def start_restore(self, db, factory, run, username, **kw):
        self.calls.append(("restore", run.node, kw))
        for g in run.moved:
            g["node"] = run.node
        run.phase, run.status, run.closed = "restore", "ok", True
        return run

    async def resume(self, db, factory, run, username, **kw):
        self.calls.append(("resume", run.node, kw))
        run.status, run.error = "ok", None
        return run

    def shape_run(self, db, run):
        return {"items": [{"status": "moved"} for _ in run.moved]}

    def close_run(self, db, run, username):
        self.calls.append(("close", run.node, {}))
        run.closed = True

    def request_stop(self, db, run, username, **kw):
        self.calls.append(("stop", run.node, kw))
        run.status = "stopped"


def factory():
    return lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(handler))


@pytest.fixture
def env(client, monkeypatch):
    reset()
    m = FakeMaintenance()
    spawned = []
    monkeypatch.setattr(cu, "maintenance", m)
    monkeypatch.setattr(cu, "spawn", lambda run_id, f, user: spawned.append(run_id))
    monkeypatch.setattr(cu, "POLL", 0)
    for name, value in (("HEALTH_TIMEOUT", 0), ("REBOOT_TIMEOUT", 5), ("TASK_TIMEOUT", 5), ("MAINTENANCE_TIMEOUT", 5)):
        monkeypatch.setattr(cu, name, value)                # une protection cassée doit faire échouer le test, pas le bloquer
    refresh = Session.refresh
    monkeypatch.setattr(Session, "refresh", lambda self, obj, *a, **k: None if isinstance(obj, SimpleNamespace) else refresh(self, obj, *a, **k))
    app.dependency_overrides[get_client_factory] = factory
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    cid = client.post("/api/connections", json=BODY).json()["id"]
    yield SimpleNamespace(c=client, cid=cid, m=m, spawned=spawned, url=f"/api/connections/{cid}/cluster-update")
    app.dependency_overrides.clear()


def guest(vmid=200, node="n1", gtype="qemu", status="running"):
    return {"type": gtype, "vmid": vmid, "name": f"g{vmid}", "node": node, "status": status}


def checks(env, **params):
    r = env.c.get(env.url + "/checks", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def codes(plan, level="block"):
    return {c["code"] for c in plan["checks"] if c["level"] == level}


def start(env, nodes=ALL, accept=("kaji_outside",), **body):
    return env.c.post(env.url, json={"nodes": nodes, "accept": list(accept), "confirm": True, "type_name": "lab", **body})


def run_engine(env):
    """Joue l'enchaînement jusqu'à sa prochaine pause, comme le ferait la tâche de fond."""
    asyncio.run(cu.drive(env.spawned[-1], factory(), "admin"))
    return env.c.get(env.url).json()["run"]


def go(env, action="continue"):
    return env.c.post(f"{env.url}/{env.spawned[-1]}/{action}", json={"confirm": True})


def upgraded(env, node):
    STATE["nodes"][node]["packages"] = 0


def reboots():
    return [p.split("/")[2] for p, body in WRITES if body == "command=reboot"]


# ------------------------------------------------------------------ vérifications préalables

def test_checks_pass_on_a_healthy_cluster_and_write_nothing(env):
    STATE["guests"] = [guest()]
    plan = checks(env)
    assert codes(plan) == {"kaji_unknown"} and WRITES == []
    assert [n["node"] for n in plan["nodes"]] == ALL and plan["nodes"][0]["packages"] == 2


@pytest.mark.parametrize("change,code", [
    (lambda: STATE.update(quorate=0), "quorum"),
    (lambda: STATE["nodes"]["n3"].update(online=0), "node_offline"),
    (lambda: STATE.update(ceph="HEALTH_WARN"), "ceph"),
    (lambda: STATE.update(ha_status=[{"type": "service", "sid": "vm:200", "state": "error"}]), "ha_error"),
    (lambda: STATE.update(tasks=[{"type": "vzdump", "starttime": 1}]), "busy"),
    (lambda: STATE.update(perms={"Sys.Modify": 1}), "rights"),
])
def test_each_problem_blocks_and_cannot_be_accepted(env, change, code):
    change()
    assert code in codes(checks(env))
    r = start(env, accept=("kaji_outside", "backups", "quorum_loss", code))
    assert r.status_code == 409 and env.spawned == [] and WRITES == []


def test_ceph_unreadable_blocks(env):
    STATE["fail"] = {("GET", f"/nodes/{n}/ceph/status"): 500 for n in ALL}
    assert "ceph" in codes(checks(env))


def test_old_backup_blocks_unless_accepted(env):
    STATE["guests"], STATE["backup_age"] = [guest()], 30 * 86400
    assert "backups" in codes(checks(env))
    assert start(env).status_code == 409
    assert start(env, accept=("kaji_outside", "backups")).status_code == 202


@pytest.mark.parametrize("break_it", [
    lambda: STATE.update(perms={**STATE["perms"]}, fail={("GET", "/nodes/n3/storage"): 500}),
    lambda: STATE["nodes"]["n3"].update(online=0),
])
def test_partly_unreadable_backups_are_unknown_not_missing(env, break_it):
    STATE["guests"], STATE["backup_age"] = [guest()], 30 * 86400
    break_it()
    found = codes(checks(env))
    assert "backups_unknown" in found and "backups" not in found


def test_two_nodes_need_acceptance_and_ha_forbids_it(env):
    del STATE["nodes"]["n3"]
    assert "quorum_loss" in codes(checks(env))
    assert start(env, nodes=["n1", "n2"]).status_code == 409
    STATE["ha_resources"] = [{"sid": "vm:200"}]
    assert "quorum_loss_ha" in codes(checks(env))
    assert start(env, nodes=["n1", "n2"], accept=("kaji_outside", "quorum_loss")).status_code == 409
    STATE["ha_resources"] = []
    assert start(env, nodes=["n1", "n2"], accept=("kaji_outside", "quorum_loss")).status_code == 202


def test_running_guest_that_cannot_move_blocks(env):
    STATE["guests"] = [guest()]
    env.m.stuck = {200: "Périphérique transmis"}
    assert "unmovable" in codes(checks(env))


def test_start_needs_the_exact_name_and_only_one_update_at_a_time(env):
    assert start(env, type_name="LAB").status_code == 400
    assert start(env, confirm=False).status_code == 400
    assert start(env).status_code == 202
    assert start(env).status_code == 409 and len(env.spawned) == 1


# ------------------------------------------------------------------ enchaînement

def test_full_run_drains_upgrades_reboots_and_restores_node_by_node(env):
    STATE["guests"] = [guest(200, "n1"), guest(201, "n2", "lxc")]
    assert start(env).status_code == 202
    for node in ALL:
        run = run_engine(env)
        assert (run["status"], run["wait"], run["nodes"][run["current"]]["node"]) == ("waiting", "upgrade", node), run
        assert node not in reboots()
        upgraded(env, node)
        assert go(env).status_code == 202
    run = run_engine(env)
    assert run["status"] == "ok" and reboots() == ALL
    assert [c[:2] for c in env.m.calls] == [("drain", "n1"), ("restore", "n1"), ("drain", "n2"), ("restore", "n2")]
    assert {g["vmid"]: g["node"] for g in STATE["guests"]} == {200: "n1", 201: "n2"}
    with Session(get_engine()) as db:
        assert sum(a.action == "cluster-update-reboot" for a in db.query(AuditLog)) == 3


def test_witness_node_goes_first_and_is_never_drained(env):
    assert env.c.put(f"/api/connections/{env.cid}/witness-nodes/n3", json={"confirm": True}).status_code == 200
    start(env)
    run = run_engine(env)
    assert run["nodes"][0] == {**run["nodes"][0], "node": "n3", "witness": True} and run["wait"] == "upgrade"
    assert env.m.calls == [] and "n3" not in env.m.planned      # ni à la vérification, ni pendant la mise à jour


def test_up_to_date_node_is_skipped_without_any_move_or_reboot(env):
    for n in ALL:
        upgraded(env, n)
    STATE["guests"] = [guest()]
    start(env)
    run = run_engine(env)
    assert run["status"] == "ok" and [n["step"] for n in run["nodes"]] == ["skipped"] * 3
    assert env.m.calls == [] and reboots() == []


def test_never_reboots_while_packages_remain(env):
    start(env)
    run_engine(env)
    go(env)                                   # « terminé » alors que rien n'a été installé
    run = run_engine(env)
    assert (run["status"], run["error_code"]) == ("failed", "packages_left") and reboots() == []


def test_never_reboots_a_node_that_is_not_empty(env):
    start(env)
    run_engine(env)
    upgraded(env, "n1")
    STATE["guests"] = [guest(300, "n1")]      # quelqu'un y a démarré une machine entre-temps
    go(env)
    run = run_engine(env)
    assert run["error_code"] == "not_empty" and reboots() == []


@pytest.mark.parametrize("break_it,code", [
    (lambda: STATE.update(ceph="HEALTH_ERR"), "ceph"),
    (lambda: STATE.update(quorate=0), "quorum"),
    (lambda: STATE.update(apt_exit="command failed"), "apt_failed"),
])
def test_health_is_checked_again_before_the_reboot(env, break_it, code):
    start(env)
    run_engine(env)
    upgraded(env, "n1")
    go(env)
    break_it()
    run = run_engine(env)
    assert run["error_code"] == code and reboots() == []


def test_unhealthy_after_reboot_stops_before_the_next_node(env, monkeypatch):
    monkeypatch.setattr(cu, "HEALTH_TIMEOUT", 0)
    start(env)
    run_engine(env)
    upgraded(env, "n1")
    go(env)
    STATE["on"] = lambda method, path: STATE.update(ceph="HEALTH_WARN") if method == "POST" and path == "/nodes/n1/status" else None
    run = run_engine(env)
    assert (run["status"], run["error_code"], run["current"]) == ("failed", "ceph", 0)
    assert env.m.calls == [] or env.m.calls[-1][0] != "restore"


def test_failed_drain_stops_everything_then_resumes_it(env):
    STATE["guests"] = [guest()]
    env.m.fail_drain = "migration refusée"
    start(env)
    run = run_engine(env)
    assert (run["status"], run["error_code"]) == ("failed", "maintenance") and reboots() == []
    env.m.fail_drain = None
    go(env)
    run = run_engine(env)
    assert run["wait"] == "upgrade" and ("resume", "n1", {"accept_running": True, "accept_remaining": True, "accept_rules": True}) in env.m.calls


def test_reboot_timeout_never_sends_a_second_reboot(env, monkeypatch):
    monkeypatch.setattr(cu, "REBOOT_TIMEOUT", 0)
    start(env)
    run_engine(env)
    upgraded(env, "n1")
    go(env)
    STATE["reboot_stays_down"] = True
    assert run_engine(env)["error_code"] == "reboot_timeout"
    go(env)
    assert run_engine(env)["error_code"] == "reboot_timeout"
    assert reboots() == ["n1"]
    STATE["reboot_stays_down"] = False
    go(env)
    assert run_engine(env)["nodes"][0]["step"] == "done" and reboots() == ["n1"]


def test_refused_reboot_is_sent_again_on_resume(env):
    start(env)
    run_engine(env)
    upgraded(env, "n1")
    go(env)
    STATE["fail"] = {("POST", "/nodes/n1/status"): 403}
    assert run_engine(env)["error_code"] == "write_failed"
    STATE["fail"] = {}
    go(env)
    run_engine(env)
    assert reboots() == ["n1"]


def test_node_hosting_kaji_is_last_and_waits_until_kaji_has_moved(env, monkeypatch):
    monkeypatch.setattr(get_settings(), "kaji_protected_vmids", "116")
    STATE["guests"] = [guest(116, "n1", "lxc")]
    env.m.stuck = {116: "Machine protégée"}
    assert start(env, accept=()).status_code == 202
    for node in ("n2", "n3"):
        run = run_engine(env)
        assert run["nodes"][run["current"]]["node"] == node
        upgraded(env, node)
        go(env)
    run = run_engine(env)
    assert (run["status"], run["wait"], run["nodes"][2]["node"]) == ("waiting", "kaji", "n1")
    assert "n1" not in reboots()
    STATE["guests"][0]["node"] = "n2"
    go(env)
    assert run_engine(env)["wait"] == "upgrade"


# ------------------------------------------------------------------ arrêt

@pytest.mark.parametrize("when", [("POST", "/nodes/n1/apt/update"), ("GET", "/nodes/n1/status"), ("GET", "/cluster/status")])
def test_stop_means_no_further_write(env, when):
    start(env)
    run_engine(env)
    upgraded(env, "n1")
    go(env)
    WRITES.clear()
    seen = []

    def stop_now(method, path):
        if (method, path) == when and not seen:
            seen.append(len(WRITES))
            with Session(get_engine()) as db:
                cu.request_stop(db, db.get(ClusterUpdate, env.spawned[-1]), "admin")

    STATE["on"] = stop_now
    run = run_engine(env)
    assert run["status"] == "stopped" and reboots() == []
    assert len(WRITES) <= seen[0] + (1 if when[0] == "POST" else 0)          # au plus la demande déjà en train de partir


def test_stop_during_the_read_that_precedes_the_first_write(env):
    start(env)
    STATE["on"] = lambda method, path: _stop(env) if path == "/cluster/status" else None
    assert run_engine(env)["status"] == "stopped" and WRITES == []


def _stop(env):
    with Session(get_engine()) as db:
        run = db.get(ClusterUpdate, env.spawned[-1])
        if run.status == "running":
            cu.request_stop(db, run, "admin")


def test_stop_route_stops_maintenance_without_cancelling_its_task(env):
    STATE["guests"] = [guest()]
    start(env)
    run_engine(env)
    env.m.run.status = "running"
    assert go(env, "stop").status_code == 200
    assert env.m.calls[-1] == ("stop", "n1", {"cancel_task": False})
    assert env.c.get(env.url).json()["run"]["status"] == "stopped"


def test_restart_of_kaji_shows_interrupted_and_nothing_restarts_by_itself(env):
    start(env)
    assert env.c.get(env.url).json()["run"]["status"] == "interrupted"
    assert WRITES == [] and len(env.spawned) == 1


def test_close_and_rights(env):
    start(env)
    cu.TASKS[env.spawned[-1]] = SimpleNamespace(done=lambda: False, cancel=lambda: None)
    assert go(env, "close").status_code == 409                # en marche : arrêter d'abord
    assert go(env, "stop").status_code == 200
    assert go(env, "close").status_code == 200 and env.c.get(env.url).json() == {"run": None}
    assert env.c.post("/api/kaji-users", json={"username": "operateur", "password": PWD, "role": "operator"}).status_code == 201
    env.c.post("/api/auth/logout")
    env.c.post("/api/auth/login", json={"username": "operateur", "password": PWD})
    assert env.c.get(env.url).status_code == 200
    for r in (start(env), env.c.post(env.url + "/1/stop"), env.c.post(env.url + "/1/continue", json={"confirm": True})):
        assert r.status_code == 403


def test_background_task_really_runs(client, monkeypatch):
    """Le vrai `spawn` : la tâche de fond avance jusqu'à la première pause."""
    reset()
    monkeypatch.setattr(cu, "maintenance", FakeMaintenance())
    app.dependency_overrides[get_client_factory] = factory
    try:
        client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
        cid = client.post("/api/connections", json=BODY).json()["id"]
        url = f"/api/connections/{cid}/cluster-update"
        assert client.post(url, json={"nodes": ALL, "accept": ["kaji_outside"], "confirm": True, "type_name": "lab"}).status_code == 202
        for _ in range(100):
            run = client.get(url).json()["run"]
            if run["status"] != "running":
                break
            time.sleep(0.05)
        assert (run["status"], run["wait"]) == ("waiting", "upgrade"), run
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("mode,code", [("disable", "ha_rules_off"), ("restrict", "ha_rules_restrict")])
def test_checks_announce_the_ha_rules_that_will_be_set_aside(env, mode, code):
    STATE["guests"] = [guest()]
    original = env.m.build_plan

    async def plan(db, factory, conn_id, node, **kw):
        return {**await original(db, factory, conn_id, node), "ha_rules": [{"rule": "prefere-n1", "mode": mode, "resources": ["vm:200"]}] if node == "n1" else []}

    env.m.build_plan = plan
    found = [c for c in checks(env)["checks"] if c["code"] == code]
    assert [(c["level"], c["node"], c["detail"]) for c in found] == [("warn", "n1", "prefere-n1 (vm:200)")]
