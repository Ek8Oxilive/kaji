"""Mise à jour du cluster avec le VRAI mode maintenance et les vraies tâches de fond : vider, mettre à jour, redémarrer, remettre, arrêter."""
import time

import httpx
import pytest

from app import clusterupdate as cu, maintenance
from app.deps import get_client_factory
from app.main import app
from app.proxmox import ProxmoxClient

import test_maintenance as lab

NODES = ("a", "b", "c")
NODE_STATE: dict = {}
EXTRA_WRITES: list = []


def _handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path.removeprefix("/api2/json")
    ok = lambda data: httpx.Response(200, json={"data": data})      # noqa: E731
    parts = p.strip("/").split("/")
    if request.method == "POST" and p.endswith("/apt/update"):
        EXTRA_WRITES.append(p)
        return ok(f"UPID:{parts[1]}:0001:0002:0003:aptupdate::kaji@pve!kaji:")
    if request.method == "POST" and request.content == b"command=reboot":
        EXTRA_WRITES.append(p)
        NODE_STATE[parts[1]]["rebooted"] = True
        return ok(None)
    if request.method == "GET":
        if p in ("/cluster/tasks", "/cluster/ha/status/current", "/cluster/ha/resources"):
            return ok([])
        if p == "/access/permissions":
            path = request.url.params.get("path", "/")
            return ok({path: {"Sys.Modify": 1, "Sys.PowerMgmt": 1, "Datastore.Allocate": 1}})
        if parts[0] == "nodes" and len(parts) > 2:
            node, rest = parts[1], "/".join(parts[2:])
            if rest == "status":
                return ok({"uptime": 5 if NODE_STATE[node].get("rebooted") else 100000})
            if rest == "ceph/status":
                return httpx.Response(500, json={"data": None}, extensions={"reason_phrase": b"binary not installed"})
            if rest == "apt/update":
                return ok([{"Package": "p"}] * NODE_STATE[node]["packages"])
            if rest == "apt/versions":
                return ok([])
            if rest.endswith("aptupdate::kaji@pve!kaji:/status"):
                return ok({"status": "stopped", "exitstatus": "OK"})
            if rest in ("qemu", "lxc"):
                return ok([g for g in lab.ST["guests"].values() if g["node"] == node and g["type"] == rest])
            if rest == "storage":
                return ok([])
    return lab._handler(request)


@pytest.fixture
def env(client, monkeypatch):
    lab.reset()
    NODE_STATE.clear()
    EXTRA_WRITES.clear()
    NODE_STATE.update({n: {"packages": 1} for n in NODES})
    for module, name, value in ((maintenance, "POLL", 0.01), (maintenance, "ARRIVAL_SECONDS", 1), (cu, "POLL", 0.01), (cu, "HEALTH_TIMEOUT", 1),
                                (cu, "REBOOT_TIMEOUT", 3), (cu, "MAINTENANCE_TIMEOUT", 5)):
        monkeypatch.setattr(module, name, value)
    app.dependency_overrides[get_client_factory] = lambda: (lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler)))
    client.post("/api/auth/setup", json={"username": "admin", "password": lab.PWD})
    cid = client.post("/api/connections", json=lab.BODY).json()["id"]
    yield client, f"/api/connections/{cid}"
    app.dependency_overrides.clear()
    maintenance._tasks.clear()
    cu.TASKS.clear()


def _start(c, base):
    r = c.post(f"{base}/cluster-update", json={"nodes": list(NODES), "accept": ["kaji_outside", "backups"], "confirm": True, "type_name": "lab"})
    assert r.status_code == 202, r.text + str(c.get(f"{base}/cluster-update/checks").json()["checks"])


def _until(c, base, *statuses):
    for _ in range(600):
        run = c.get(f"{base}/cluster-update").json()["run"]
        if run["status"] in statuses:
            return run
        time.sleep(0.01)
    raise AssertionError(run)


def test_every_node_is_drained_updated_rebooted_and_refilled(env):
    c, base = env
    lab.add(lab.guest(100, "a"), lab.guest(101, "b", "lxc"), lab.guest(102, "c", status="stopped"))
    _start(c, base)
    for node in NODES:
        run = _until(c, base, "waiting", "failed")
        assert (run["status"], run["wait"], run["nodes"][run["current"]]["node"]) == ("waiting", "upgrade", node), run
        assert not [g for g in lab.ST["guests"].values() if g["node"] == node]
        NODE_STATE[node]["packages"] = 0
        assert c.post(f"{base}/cluster-update/{run['id']}/continue", json={"confirm": True}).status_code == 202
    run = _until(c, base, "ok", "failed")
    assert run["status"] == "ok", run
    assert {v: g["node"] for v, g in lab.ST["guests"].items()} == {100: "a", 101: "b", 102: "c"}
    assert [p.split("/")[2] for p in EXTRA_WRITES if p.endswith("/status")] == list(NODES)
    assert c.get(f"{base}/maintenance").json()["run"] is None


def test_stop_during_a_migration_writes_nothing_more(env):
    c, base = env
    lab.add(lab.guest(100, "a"), lab.guest(101, "a"))
    lab.ST["hold"] = True                                       # la première migration ne finit pas
    _start(c, base)
    for _ in range(600):
        if lab.WRITES:
            break
        time.sleep(0.01)
    run = c.get(f"{base}/cluster-update").json()["run"]
    before = (list(lab.WRITES), list(EXTRA_WRITES))
    assert c.post(f"{base}/cluster-update/{run['id']}/stop").status_code == 200
    lab.ST["hold"] = False
    time.sleep(0.2)
    assert (lab.WRITES, EXTRA_WRITES) == before                  # ni annulation, ni migration suivante, ni redémarrage
    assert _until(c, base, "stopped")["status"] == "stopped"
    assert c.post(f"{base}/cluster-update/{run['id']}/continue", json={"confirm": True}).status_code == 202
    assert _until(c, base, "waiting", "failed")["wait"] == "upgrade"
