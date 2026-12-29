"""Mode maintenance : plan (ce qui part, ce qui reste et pourquoi), migrations une à une, arrêt, échec, redémarrage de Kaji, retour. Faux Proxmox STRICT et à état."""
import asyncio
import time
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clusterupdate, maintenance, maintenancespec as spec
from app.config import get_settings
from app.db import get_engine
from app.deps import get_client_factory
from app.main import app
from app.models import AuditLog, ClusterUpdate, MaintenanceItem, MaintenanceRun
from app.proxmox import ProxmoxClient

PWD = "un-mot-de-passe-solide"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": "s3cr3t-value-xyz"}
GIB = 1 << 30
ST: dict = {}
WRITES: list = []


def guest(vmid, node="a", gtype="qemu", status="running", mem=GIB, **extra):
    return {"vmid": vmid, "type": gtype, "node": node, "name": f"m{vmid}", "status": status, "maxmem": mem, "maxdisk": 8 * GIB, **extra}


def reset():
    WRITES.clear(); ST.clear()
    ST.update(nodes={"a": 0, "b": 0, "c": 0}, offline=set(), quorate=1, guests={}, config={}, pre={}, polls={}, fail=set(), hold=False,
              tasks={}, n=0, ignore_move=set(), rules={}, ha={}, stale_preflight=False, rule_refused=False)


def add(*guests):
    for g in guests:
        ST["guests"][g["vmid"]] = g


def _upid(node, vmid):
    ST["n"] += 1
    return f"UPID:{node}:0001A2B3:00C4D5E6:{ST['n']:08X}:qmigrate:{vmid}:kaji@pve!kaji:"


def _handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path.removeprefix("/api2/json")
    ok = lambda data: httpx.Response(200, json={"data": data})      # noqa: E731
    parts = p.strip("/").split("/")
    if request.method == "PUT" and p.startswith("/cluster/ha/rules/"):
        data = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        WRITES.append(("PUT", p, dict(data)))
        if ST["rule_refused"]:
            return httpx.Response(500, json={"data": None})
        r = ST["rules"][parts[3]]
        assert data.pop("type") == r["type"] and data.pop("digest") == r["digest"]
        assert set(data) <= {"disable", "delete", "nodes", "strict"}
        if data.get("disable") == "0":                       # comme Proxmox 9 : `disable=0` est jeté sans rien changer
            del data["disable"]
        if data.pop("delete", None) == "disable":
            r.pop("disable", None)
        r.update({k: v if k == "nodes" else int(v) for k, v in data.items()})
        return ok(None)
    if p == "/cluster/ha/rules":
        return ok([dict(r) for r in ST["rules"].values()])
    if p == "/cluster/ha/resources":
        return ok([{"sid": sid, "type": sid[:2], "state": "started", "failback": int(f)} for sid, f in ST["ha"].items()])
    if request.method == "DELETE":
        WRITES.append(("DELETE", p, {}))
        ST["tasks"][parts[3]].update(status="stopped", exitstatus="interrupted by signal")
        return ok(None)
    if request.method == "POST":
        data = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        WRITES.append(("POST", p, data))
        _, node, gtype, vmid, verb = parts
        g = ST["guests"][int(vmid)]
        assert verb == "migrate" and g["node"] == node and g["type"] == gtype
        if int(vmid) in ST["fail"]:
            return httpx.Response(500, json={"data": None})
        upid = _upid(node, vmid)
        ST["tasks"][upid] = {"status": "running", "move": (int(vmid), data["target"])}
        return ok(upid)
    if p == "/cluster/status":
        return ok([{"type": "cluster", "name": "lab", "quorate": ST["quorate"]}]
                  + [{"type": "node", "name": n, "online": int(n not in ST["offline"])} for n in ST["nodes"]])
    if p == "/nodes":
        return ok([{"node": n, "status": "offline" if n in ST["offline"] else "online", "maxmem": 32 * GIB, "mem": used} for n, used in ST["nodes"].items()])
    if p == "/cluster/resources":
        stores = [{"type": "storage", "node": n, "storage": "local-lvm", "status": "available", "shared": 0, "maxdisk": 100 * GIB, "disk": ST.get("disk", {}).get(n, 0)} for n in ST["nodes"]]
        stores += [{"type": "storage", "node": n, "storage": "nfs", "status": "available", "shared": 1, "maxdisk": 100 * GIB, "disk": 0} for n in ST["nodes"]]
        kind = request.url.params.get("type")
        busy = {t["move"][0] for t in ST["tasks"].values() if t["status"] == "running"}      # comme Proxmox : verrou pendant la migration
        return ok([{**g, "lock": "migrate"} if v in busy else g for v, g in ST["guests"].items()] + ([] if kind == "vm" else stores))
    if len(parts) == 5 and parts[2] == "tasks" and parts[4] == "status":
        task = ST["tasks"][parts[3]]
        if task["status"] == "running" and not ST["hold"]:
            vmid, dest = task["move"]
            bad = vmid in ST.get("task_fail", set())
            task.update(status="stopped", exitstatus="migration aborted" if bad else "OK")
            if not bad and vmid not in ST["ignore_move"]:
                ST["guests"][vmid]["node"] = dest
        return ok(task)
    vmid = int(parts[3])
    if parts[4] == "migrate":
        pre = {"allowed_nodes": [n for n in ST["nodes"] if n != parts[1]], "running": 1, "local_disks": [], "local_resources": []}
        return ok({**pre, **ha_preflight(vmid, parts[1], pre["allowed_nodes"]), **ST["pre"].get(vmid, {})})
    if parts[4] == "config":
        return ok(ST["config"].get(vmid, {"rootfs": "nfs:subvol-x,size=4G"}))
    return httpx.Response(501, json={"data": None})


def ha_preflight(vmid: int, source: str, others: list[str]) -> dict:
    """Comme Proxmox 9 : une règle de nœud active ne laisse migrer que vers les nœuds en ligne de priorité la plus haute (tous les nœuds si elle n'est pas stricte, à priorité -1)."""
    sid = f"vm:{vmid}"
    for r in ST["rules"].values():
        if sid not in r["resources"].split(",") or (r.get("disable") and not ST["stale_preflight"]):
            continue
        prio = {n.partition(":")[0]: int(n.partition(":")[2] or 0) for n in r["nodes"].split(",")}
        if not r.get("strict"):
            for n in ST["nodes"]:
                prio.setdefault(n, -1)
        online = {n: v for n, v in prio.items() if n not in ST["offline"]}
        best = {n for n, v in online.items() if v == max(online.values(), default=0)}
        block = {"blocking-ha-resources": [{"sid": sid, "cause": "node-affinity"}]}
        return {"allowed_nodes": [n for n in others if n in best], "not_allowed_nodes": {n: block for n in others if n not in best}}
    return {}


@pytest.fixture
def lab(client, monkeypatch):
    reset()
    monkeypatch.setattr(maintenance, "POLL", 0.01)
    monkeypatch.setattr(maintenance, "CRM_ROUND", 0.02)
    monkeypatch.setattr(maintenance, "ARRIVAL_SECONDS", 0.2)
    app.dependency_overrides[get_client_factory] = lambda: (lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler)))
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    cid = client.post("/api/connections", json=BODY).json()["id"]
    yield client, f"/api/connections/{cid}"
    app.dependency_overrides.clear()
    maintenance._tasks.clear()


GO = {"confirm": True, "type_name": "a", "accept_running": True, "accept_remaining": True}


def plan(c, base, node="a", **kw):
    r = c.post(f"{base}/nodes/{node}/maintenance", json={"dry_run": True, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def by_vmid(p):
    return {m["vmid"]: m for m in p["machines"]}


def enter(c, base, node="a", **kw):
    return c.post(f"{base}/nodes/{node}/maintenance", json={**GO, "type_name": node, **kw})


def state(c, base):
    return c.get(f"{base}/maintenance").json()


def until(c, base, *statuses):
    """Attend que la maintenance (ouverte, sinon la dernière) atteigne l'un de ces statuts."""
    for _ in range(500):
        s = state(c, base)
        run = s["run"] or s["last"]
        if run["status"] in statuses:
            return run
        time.sleep(0.01)
    raise AssertionError(f"statut jamais atteint : {run}")


def items(run):
    return {i["vmid"]: i for i in run["items"]}


def posts():
    return [(p, d) for m, p, d in WRITES if m == "POST"]


# ---------- plan ----------

def test_dry_run_writes_nothing_and_places_every_machine(lab):
    c, base = lab
    add(guest(100), guest(101, gtype="lxc"), guest(102, status="stopped"), guest(103, node="b"))
    p = plan(c, base)
    assert p["blocked"] is None and sorted(by_vmid(p)) == [100, 101, 102]
    assert [by_vmid(p)[v]["mode"] for v in (100, 101, 102)] == ["live", "restart", "offline"]
    assert all(m["target"] in ("b", "c") for m in p["machines"]) and spec.WARN_DOWNTIME in p["warnings"]
    assert not WRITES and state(c, base) == {"run": None, "last": None}


def test_a_machine_refused_by_ha_says_why_for_each_targeted_node(lab):
    c, base = lab
    add(guest(102))
    block = {"blocking-ha-resources": [{"cause": "node-affinity", "sid": "vm:102"}]}
    ST["pre"][102] = {"allowed_nodes": [], "not_allowed_nodes": {"b": block, "c": block}}
    why = "la HA bloque ce nœud (vm:102, règle d'affinité de nœud)"
    assert by_vmid(plan(c, base))[102]["reason"] == f"{spec.NO_NODE_WHY} — b : {why} · c : {why}"
    assert by_vmid(plan(c, base, target="b"))[102]["reason"] == f"{spec.NO_NODE_WHY} — b : {why}"


def test_machines_that_cannot_move_are_listed_with_their_reason(lab, monkeypatch):
    c, base = lab
    monkeypatch.setattr(get_settings(), "kaji_protected_vmids", "101")
    add(guest(100), guest(101), guest(102, lock="backup"), guest(103), guest(104), guest(105, gtype="lxc"), guest(106, gtype="lxc"),
        guest(107, template=1), guest(108), guest(109), guest(110, mem=64 * GIB))
    ST["pre"][103] = {"local_resources": ["hostpci0"]}
    ST["pre"][104] = {"local_disks": [{"volid": "local-lvm:vm-104-disk-0", "size": GIB, "cdrom": 0}]}
    ST["config"][105] = {"rootfs": "nfs:x,size=4G", "mp0": "/srv/data,mp=/data"}
    ST["config"][106] = {"rootfs": "nfs:x,size=4G", "dev0": "/dev/ttyUSB0"}
    ST["pre"][108] = {"local_disks": [{"volid": "local:iso/x.iso", "size": GIB, "cdrom": 1}]}
    ST["pre"][109] = {"allowed_nodes": [], "not_allowed_nodes": {"b": {"unavailable_storages": ["x"]}}}
    m = by_vmid(plan(c, base, with_local_disks=False))
    assert m[100]["reason"] is None
    assert {v: m[v]["reason"] for v in m if v != 100} == {
        101: spec.PROTECTED, 102: spec.LOCKED, 103: spec.PASSTHROUGH, 104: spec.LOCAL_DISK, 105: spec.BIND_MOUNT, 106: spec.PASSTHROUGH,
        107: spec.MODEL, 108: spec.CDROM, 109: f"{spec.NO_NODE_WHY} — b : stockage indisponible : x", 110: spec.NO_RAM}
    assert all(m[v]["target"] is None for v in m if v != 100)


def test_ram_already_promised_is_counted(lab):
    c, base = lab
    add(guest(100, mem=20 * GIB), guest(101, mem=20 * GIB), guest(102, mem=20 * GIB))
    m = by_vmid(plan(c, base))
    assert sorted([m[100]["target"], m[101]["target"]]) == ["b", "c"] and m[102]["reason"] == spec.NO_RAM


def test_local_disks_need_room_on_the_destination(lab):
    c, base = lab
    add(guest(100), guest(101, gtype="lxc"))
    ST["pre"][100] = {"local_disks": [{"volid": "local-lvm:vm-100-disk-0", "size": 50 * GIB}]}
    ST["config"][101] = {"rootfs": "local-lvm:subvol-101,size=50G"}
    ST["disk"] = {"b": 99 * GIB, "c": 40 * GIB}                 # 60 Gio libres sur c seulement : la première y va, la seconde n'a plus de place
    m = by_vmid(plan(c, base))
    assert m[100]["target"] == "c" and m[101]["reason"] == spec.NO_STORAGE and m[100]["local_disks"] and m[101]["local_disks"]


def test_unreadable_preflight_never_migrates_a_vm(lab):
    c, base = lab
    add(guest(100))
    ST["pre"][100] = {"allowed_nodes": None}
    original = _handler

    def broken(request):
        return httpx.Response(500, json={"data": None}) if request.url.path.endswith("/100/migrate") else original(request)

    app.dependency_overrides[get_client_factory] = lambda: (lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(broken)))
    assert by_vmid(plan(c, base))[100]["reason"] == spec.UNREADABLE


def test_the_witness_is_never_a_destination(lab):
    c, base = lab
    add(guest(100), guest(101))
    assert c.put(f"{base}/witness-nodes/b", json={"confirm": True}).status_code == 200
    assert {m["target"] for m in plan(c, base)["machines"]} == {"c"}
    assert plan(c, base, target="b")["blocked"] == spec.BAD_TARGET
    assert enter(c, base, target="b").status_code == 409 and not WRITES
    c.put(f"{base}/witness-nodes/c", json={"confirm": True})
    assert plan(c, base)["blocked"] == spec.NO_TARGET
    assert enter(c, base).status_code == 409 and not WRITES


def test_a_witness_named_during_the_run_is_refused_at_the_next_machine(lab):
    c, base = lab
    add(guest(100, mem=4 * GIB), guest(101))
    ST["hold"] = True
    assert enter(c, base, target="b").status_code == 202
    c.put(f"{base}/witness-nodes/b", json={"confirm": True})
    ST["hold"] = False
    run = until(c, base, "failed")
    assert len(posts()) == 1 and items(run)[101]["status"] == "failed"


def test_nothing_comes_back_to_a_node_that_became_a_witness_or_is_offline(lab):
    c, base = lab
    add(guest(100))
    rid = enter(c, base).json()["id"]
    until(c, base, "ok")
    WRITES.clear()
    for setup, reason in ((lambda: ST.update(offline={"a"}), maintenance.OFFLINE),
                          (lambda: (ST.update(offline=set()), c.put(f"{base}/witness-nodes/a", json={"confirm": True})), "Nœud témoin (vote seulement) : Kaji n'y place aucune machine")):
        setup()
        r = c.post(f"{base}/maintenance/{rid}/restore", json=GO)
        assert r.status_code == 409 and r.json()["detail"] == reason and not WRITES


def test_quorum(lab):
    c, base = lab
    add(guest(100))
    ST["quorate"] = 0
    assert plan(c, base)["blocked"] == spec.NOT_QUORATE and enter(c, base).status_code == 409
    ST["quorate"], ST["nodes"] = 1, {"a": 0, "b": 0}
    assert spec.WARN_QUORUM in plan(c, base)["warnings"]
    assert spec.quorum_at_risk(2, 2) and not spec.quorum_at_risk(3, 3) and spec.quorum_at_risk(3, 2)
    assert not WRITES


def test_offline_or_unknown_node(lab):
    c, base = lab
    ST["offline"] = {"a"}
    assert c.post(f"{base}/nodes/a/maintenance", json={"dry_run": True}).status_code == 409
    assert c.post(f"{base}/nodes/zz/maintenance", json={"dry_run": True}).status_code == 404


# ---------- confirmations et rôles ----------

@pytest.mark.parametrize("change", [{"confirm": False}, {"type_name": "A"}, {"accept_running": False}, {"accept_remaining": False}])
def test_each_consent_is_required_and_audited(lab, change):
    c, base = lab
    add(guest(100), guest(101, lock="backup"))
    r = enter(c, base, **change)
    assert r.status_code in (400, 409) and not WRITES and state(c, base)["run"] is None
    with Session(get_engine()) as db:
        assert db.scalars(select(AuditLog).where(AuditLog.action == "maintenance-enter", AuditLog.status == "error")).all()


def test_templates_alone_need_no_remaining_consent(lab):
    c, base = lab
    add(guest(100, status="stopped"), guest(107, template=1))
    assert enter(c, base, accept_running=False, accept_remaining=False).status_code == 202


@pytest.mark.parametrize("role", ["operator", "viewer"])
def test_only_an_administrator_acts(lab, role):
    c, base = lab
    add(guest(100))
    assert c.post("/api/kaji-users", json={"username": role, "password": PWD, "role": role}).status_code in (200, 201)
    c.post("/api/auth/logout"); c.post("/api/auth/login", json={"username": role, "password": PWD})
    assert c.get(f"{base}/maintenance").status_code == 200
    for path in ("/nodes/a/maintenance", "/maintenance/1/stop", "/maintenance/1/restore", "/maintenance/1/resume", "/maintenance/1/close"):
        assert c.post(base + path, json=GO).status_code == 403
    assert not WRITES


# ---------- exécution ----------

def test_drain_then_restore(lab):
    c, base = lab
    add(guest(100, mem=4 * GIB), guest(101, gtype="lxc"), guest(102, status="stopped"), guest(103, lock="backup"))
    r = enter(c, base)
    assert r.status_code == 202 and r.json()["phase"] == "drain"
    run = until(c, base, "ok")
    assert {v: i["status"] for v, i in items(run).items()} == {100: "moved", 101: "moved", 102: "moved", 103: "stayed"}
    assert not run["closed"] and all(ST["guests"][v]["node"] != "a" for v in (100, 101, 102))
    sent = {p: d for p, d in posts()}
    assert sent["/nodes/a/qemu/100/migrate"]["online"] == "1" and sent["/nodes/a/lxc/101/migrate"]["restart"] == "1"
    assert set(sent["/nodes/a/qemu/102/migrate"]) == {"target"}
    assert [p for p, _ in posts()][0] == "/nodes/a/qemu/100/migrate"                 # la plus grosse d'abord

    WRITES.clear()
    dry = c.post(f"{base}/maintenance/{run['id']}/restore", json={"dry_run": True}).json()
    assert {m["vmid"]: m["target"] for m in dry["machines"]} == {100: "a", 101: "a", 102: "a"} and not WRITES
    assert c.post(f"{base}/maintenance/{run['id']}/restore", json={**GO, "type_name": "b"}).status_code == 400 and not WRITES
    assert c.post(f"{base}/maintenance/{run['id']}/restore", json=GO).status_code == 202
    done = until(c, base, "ok")
    assert done["closed"] and state(c, base)["run"] is None
    assert all(g["node"] == "a" for g in ST["guests"].values()) and len(posts()) == 3
    assert {i["status"] for i in done["items"] if i["vmid"] != 103} == {"returned"}


def test_one_maintenance_at_a_time(lab):
    c, base = lab
    add(guest(100), guest(200, node="b"))
    enter(c, base)
    until(c, base, "ok")
    r = enter(c, base, node="b")
    assert r.status_code == 409 and r.json()["detail"] == maintenance.OPEN_ELSEWHERE


@pytest.mark.parametrize("how", ["post", "task", "arrival"])
def test_the_first_failure_stops_everything(lab, how):
    c, base = lab
    add(guest(100, mem=4 * GIB), guest(101, mem=2 * GIB), guest(102))
    {"post": lambda: ST.update(fail={101}), "task": lambda: ST.update(task_fail={101}), "arrival": lambda: ST["ignore_move"].add(101)}[how]()
    enter(c, base)
    run = until(c, base, "failed")
    assert {v: i["status"] for v, i in items(run).items()} == {100: "moved", 101: "failed", 102: "pending"}
    assert len(posts()) == 2 and run["error"] and items(run)[101]["detail"]


def test_resume_after_a_failure(lab):
    c, base = lab
    add(guest(100, mem=4 * GIB), guest(101))
    ST["task_fail"] = {100}
    enter(c, base)
    run = until(c, base, "failed")
    ST["task_fail"] = set()
    assert c.post(f"{base}/maintenance/{run['id']}/resume", json={"accept_running": True}).status_code == 400
    assert c.post(f"{base}/maintenance/{run['id']}/resume", json={"confirm": True}).status_code == 409
    assert c.post(f"{base}/maintenance/{run['id']}/resume", json=GO).status_code == 202
    run = until(c, base, "ok")
    assert {i["status"] for i in run["items"]} == {"moved"}


def test_stop_cancels_the_running_task_and_starts_nothing_else(lab):
    c, base = lab
    add(guest(100, mem=4 * GIB), guest(101))
    ST["hold"] = True
    rid = enter(c, base).json()["id"]
    until_posts(1)
    for path in ("restore", "resume"):
        assert c.post(f"{base}/maintenance/{rid}/{path}", json=GO).status_code == 409
    assert c.post(f"{base}/maintenance/{rid}/close", json=GO).status_code == 409
    assert c.post(f"{base}/maintenance/{rid}/stop", json={}).status_code == 200
    run = until(c, base, "stopped")
    assert [m for m, _, _ in WRITES] == ["POST", "DELETE"] and {i["status"] for i in run["items"]} == {"pending"}
    assert c.post(f"{base}/maintenance/{rid}/stop", json={}).status_code == 409


def until_posts(n):
    for _ in range(500):
        if len(posts()) >= n:
            return
        time.sleep(0.01)
    raise AssertionError("aucune migration lancée")


def test_stop_without_cancelling_writes_nothing_more(lab):
    c, base = lab
    add(guest(100, mem=4 * GIB), guest(101))
    ST["hold"] = True
    rid = enter(c, base).json()["id"]
    until_posts(1)
    with Session(get_engine()) as db:
        maintenance.request_stop(db, db.get(MaintenanceRun, rid), "admin", cancel_task=False)
    time.sleep(0.05)
    ST["hold"] = False
    run = until(c, base, "stopped")
    assert [m for m, _, _ in WRITES] == ["POST"]
    assert items(run)[100]["status"] == "moved" and items(run)[101]["status"] == "pending"


def test_a_restart_of_kaji_leaves_an_interrupted_run_that_resumes(lab):
    c, base = lab
    add(guest(100, mem=4 * GIB), guest(101))
    ST["hold"] = True
    rid = enter(c, base).json()["id"]
    until_posts(1)
    task = maintenance._tasks.pop(rid)                        # le processus meurt : la tâche disparaît, la base reste « running »
    c.portal.call(_cancel, task)
    run = state(c, base)["run"]
    assert run["status"] == "interrupted" and items(run)[100]["status"] == "migrating"
    ST["hold"] = False
    assert c.post(f"{base}/maintenance/{rid}/resume", json=GO).status_code == 202
    run = until(c, base, "ok")
    assert {i["status"] for i in run["items"]} == {"moved"}


async def _cancel(task):
    task.cancel()
    await asyncio.sleep(0)


def test_resuming_while_the_old_task_still_runs_adopts_it(lab):
    c, base = lab
    add(guest(100, mem=4 * GIB), guest(101))
    ST["hold"] = True
    rid = enter(c, base).json()["id"]
    until_posts(1)
    c.portal.call(_cancel, maintenance._tasks.pop(rid))
    assert c.post(f"{base}/maintenance/{rid}/resume", json={**GO, "accept_remaining": False}).status_code == 202
    time.sleep(0.05)
    assert len(posts()) == 1 and items(state(c, base)["run"])[100]["status"] == "migrating"      # ni relancée, ni classée « reste sur place »
    ST["hold"] = False
    run = until(c, base, "ok")
    assert len(posts()) == 2 and {i["status"] for i in run["items"]} == {"moved"}


def test_resuming_a_return_adopts_the_old_task_too(lab):
    c, base = lab
    add(guest(100, mem=4 * GIB), guest(101))
    rid = enter(c, base).json()["id"]
    until(c, base, "ok")
    WRITES.clear()
    ST["hold"] = True
    c.post(f"{base}/maintenance/{rid}/restore", json=GO)
    until_posts(1)
    c.portal.call(_cancel, maintenance._tasks.pop(rid))
    assert c.post(f"{base}/maintenance/{rid}/resume", json={**GO, "accept_remaining": False}).status_code == 202
    ST["hold"] = False
    done = until(c, base, "ok")
    assert done["closed"] and len(posts()) == 2 and all(g["node"] == "a" for g in ST["guests"].values())


def test_a_machine_that_cannot_come_back_keeps_the_maintenance_open(lab):
    c, base = lab
    add(guest(100), guest(101))
    rid = enter(c, base).json()["id"]
    until(c, base, "ok")
    ST["pre"][101] = {"local_resources": ["hostpci0"]}
    assert c.post(f"{base}/maintenance/{rid}/restore", json={**GO, "accept_remaining": False}).status_code == 409
    assert c.post(f"{base}/maintenance/{rid}/restore", json=GO).status_code == 202
    run = until(c, base, "failed")
    assert not run["closed"] and items(run)[101]["status"] == "failed" and items(run)[101]["detail"] == spec.PASSTHROUGH
    assert ST["guests"][100]["node"] == "a" and ST["guests"][101]["node"] != "a"
    assert c.post(f"{base}/maintenance/{rid}/close", json={"confirm": True, "type_name": "b"}).status_code == 400
    assert c.post(f"{base}/maintenance/{rid}/close", json={"confirm": True, "type_name": "a"}).status_code == 200
    assert state(c, base)["run"] is None


def test_a_machine_started_since_the_confirmation_is_not_cut(lab):
    c, base = lab
    add(guest(100, mem=4 * GIB), guest(101, status="stopped"))
    ST["hold"] = True
    enter(c, base)
    until_posts(1)
    ST["guests"][101]["status"] = "running"
    ST["hold"] = False
    run = until(c, base, "failed")
    assert len(posts()) == 1 and items(run)[101]["detail"] == maintenance.STARTED_SINCE


def test_quorum_lost_during_the_run_stops_before_the_next_migration(lab):
    c, base = lab
    add(guest(100, mem=4 * GIB), guest(101))
    ST["hold"] = True
    enter(c, base)
    until_posts(1)
    ST["quorate"], ST["hold"] = 0, False
    run = until(c, base, "failed")
    assert len(posts()) == 1 and run["error"] == spec.NOT_QUORATE


def test_a_task_that_ends_in_error_is_reported_as_such(lab):
    c, base = lab
    add(guest(100))
    ST["task_fail"] = {100}
    enter(c, base)
    assert maintenance.TASK_FAILED in until(c, base, "failed")["error"]


def test_a_stop_during_the_checks_of_a_machine_prevents_its_migration(lab, monkeypatch):
    c, base = lab
    add(guest(100))
    real = maintenance._assess
    seen = []

    async def stopping(db, *args):
        out = await real(db, *args)
        seen.append(1)
        if len(seen) == 2:                       # 1er passage : le plan ; 2e : la revérification juste avant la migration
            run = db.scalars(select(MaintenanceRun)).one()
            maintenance.request_stop(db, run, "admin")
        return out

    monkeypatch.setattr(maintenance, "_assess", stopping)
    enter(c, base)
    assert until(c, base, "stopped") and not WRITES


def test_a_maintenance_opened_while_planning_wins(lab, monkeypatch):
    c, base = lab
    add(guest(100))
    real = maintenance.build_plan

    async def racing(db, factory, conn_id, node, **kw):
        out = await real(db, factory, conn_id, node, **kw)
        db.add(MaintenanceRun(connection_id=conn_id, node="b", created_by="autre", status="ok"))
        db.commit()
        return out

    monkeypatch.setattr(maintenance, "build_plan", racing)
    r = enter(c, base)
    assert r.status_code == 409 and r.json()["detail"] == maintenance.OPEN_ELSEWHERE and not WRITES


def test_deleting_the_connection_forgets_its_maintenance(lab):
    c, base = lab
    add(guest(100))
    enter(c, base)
    until(c, base, "ok")
    assert c.delete(base).status_code == 204
    with Session(get_engine()) as db:
        assert not db.scalars(select(MaintenanceRun)).all() and not db.scalars(select(MaintenanceItem)).all()


# ---------- règles HA d'affinité de nœud mises de côté ----------

def ha_cluster(witness=False, strict=1, failback=True, disable=0):
    """Comme le cluster d'Enzo : a (priorité 2) et b (priorité 1), c le témoin ou un nœud normal."""
    ST["rules"] = {"prefere-a": {"rule": "prefere-a", "type": "node-affinity", "resources": "vm:100", "nodes": "a:2,b:1", "strict": strict, "digest": "d1"}}
    if disable:
        ST["rules"]["prefere-a"]["disable"] = 1
    ST["ha"] = {"vm:100": failback}
    add(guest(100, hastate="started"))


def rule():
    return ST["rules"]["prefere-a"]


def rule_writes():
    return [d for m, p, d in WRITES if m == "PUT"]


def suspended(c):
    return c.get("/api/ha-suspensions").json()["items"]


def name_witness(c, base):
    assert c.put(f"{base}/witness-nodes/c", json={"confirm": True}).status_code == 200


def test_plan_lists_the_rules_and_writes_nothing(lab):
    c, base = lab
    ha_cluster()
    p = plan(c, base, target="b")
    assert p["ha_rules"] == [{"rule": "prefere-a", "mode": "disable", "resources": ["vm:100"], "vmids": [100], "nodes": []}]
    assert by_vmid(p)[100]["target"] == "b" and spec.WARN_RULES_OFF in p["warnings"] and not WRITES and not suspended(c)


@pytest.mark.parametrize("strict,chosen,offered", [(1, "b", ["b"]), (0, "c", ["b", "c"])])
def test_lifting_a_strict_rule_never_offers_a_node_it_leaves_out(lab, strict, chosen, offered):
    """Témoin pas encore déclaré dans Kaji, et c a le plus de mémoire libre : une règle stricte « a, b » ne doit pas envoyer la machine sur c."""
    c, base = lab
    ha_cluster(strict=strict)
    ST["nodes"]["b"] = 10 * GIB
    assert by_vmid(plan(c, base))[100]["target"] == chosen
    for node in ("b", "c"):
        assert (by_vmid(plan(c, base, target=node))[100]["target"] == node) == (node in offered)


def test_a_strict_rule_naming_only_the_drained_node_can_still_be_lifted(lab):
    c, base = lab
    ha_cluster()
    rule()["nodes"] = "a"
    assert by_vmid(plan(c, base))[100]["target"] in ("b", "c")


def test_rule_is_disabled_before_the_move_and_reenabled_only_after_the_return(lab):
    c, base = lab
    ha_cluster()
    assert enter(c, base, target="b").status_code == 409 and not WRITES          # sans `accept_rules`
    assert enter(c, base, target="b", accept_rules=True).status_code == 202
    run = until(c, base, "ok")
    assert [m for m, _, _ in WRITES] == ["PUT", "POST"] and rule()["disable"] == 1
    assert [(x["rule"], x["expected"], x["node"]) for x in suspended(c)] == [("prefere-a", True, "a")]
    WRITES.clear()
    assert c.post(f"{base}/maintenance/{run['id']}/restore", json=GO).status_code == 202
    assert until(c, base, "ok")["closed"]
    assert [(m, d.get("delete")) for m, _, d in WRITES] == [("POST", None), ("PUT", "disable")]
    assert "disable" not in rule() and not suspended(c)
    with Session(get_engine()) as db:
        assert [a.action for a in db.scalars(select(AuditLog).where(AuditLog.action.like("ha-affinity-%")))] == ["ha-affinity-suspend", "ha-affinity-restore"]


def test_with_a_witness_the_rule_is_narrowed_instead_and_put_back_exactly(lab):
    c, base = lab
    ha_cluster(witness=True, strict=0)
    name_witness(c, base)
    p = plan(c, base)
    assert p["ha_rules"][0]["mode"] == "restrict" and p["ha_rules"][0]["nodes"] == ["a", "b"] and spec.WARN_RULES_RESTRICT in p["warnings"]
    assert enter(c, base, accept_rules=True).status_code == 202
    run = until(c, base, "ok")
    assert (rule()["nodes"], rule()["strict"], rule().get("disable")) == ("a,b", 1, None) and ST["guests"][100]["node"] == "b"
    c.post(f"{base}/maintenance/{run['id']}/restore", json=GO)
    until(c, base, "ok")
    assert (rule()["nodes"], rule()["strict"]) == ("a:2,b:1", 0) and not suspended(c)


def test_a_rule_already_disabled_is_never_reenabled(lab):
    c, base = lab
    ha_cluster(disable=1)
    ST["pre"][100] = {}
    run = enter(c, base, target="b").json()
    until(c, base, "ok")
    c.post(f"{base}/maintenance/{run['id']}/restore", json=GO)
    until(c, base, "ok")
    assert rule()["disable"] == 1 and not rule_writes() and not suspended(c)


def test_resource_affinity_is_never_touched(lab):
    c, base = lab
    ha_cluster()
    ST["pre"][100] = {"allowed_nodes": [], "not_allowed_nodes": {"b": {"blocking-ha-resources": [{"sid": "vm:100", "cause": "resource-affinity"}]}}}
    p = plan(c, base, target="b")
    assert by_vmid(p)[100]["target"] is None and p["ha_rules"] == [] and not WRITES


def test_another_refusal_on_the_same_node_keeps_the_rule(lab):
    c, base = lab
    ha_cluster()
    ST["pre"][100] = {"allowed_nodes": [], "not_allowed_nodes": {"b": {"blocking-ha-resources": [{"sid": "vm:100", "cause": "node-affinity"}], "unavailable_storages": ["x"]}}}
    assert plan(c, base, target="b")["ha_rules"] == [] and not WRITES


def test_a_rule_holding_a_protected_machine_is_left_alone(lab, monkeypatch):
    c, base = lab
    ha_cluster()
    rule()["resources"] = "vm:100,ct:116"
    ST["ha"]["ct:116"] = True
    monkeypatch.setattr(get_settings(), "kaji_protected_vmids", "116")
    p = plan(c, base, target="b")
    assert by_vmid(p)[100]["reason"] == spec.PROTECTED_RULE and p["ha_rules"] == []


def test_the_plan_is_checked_again_after_the_change_before_migrating(lab):
    c, base = lab
    ha_cluster()
    ST["stale_preflight"] = True                                  # Proxmox refuse encore après la désactivation
    assert enter(c, base, target="b", accept_rules=True).status_code == 202
    run = until(c, base, "failed")
    assert not posts() and items(run)[100]["status"] == "failed"
    time.sleep(0.05)
    assert "disable" not in rule() and not suspended(c)           # rien n'a bougé : la règle est remise tout de suite


def test_a_refused_rule_write_stops_before_any_migration(lab):
    c, base = lab
    ha_cluster()
    ST["rule_refused"] = True
    enter(c, base, target="b", accept_rules=True)
    run = until(c, base, "failed")
    assert not posts() and not suspended(c) and "disable" not in rule() and run["error"]


def test_stop_and_restart_leave_a_loud_reminder_and_the_button_puts_it_back(lab):
    c, base = lab
    ha_cluster()
    ST["hold"] = True
    run = enter(c, base, target="b", accept_rules=True).json()
    for _ in range(500):
        if posts():
            break
        time.sleep(0.01)
    url = f"{base}/ha-suspensions/{suspended(c)[0]['id']}/restore"
    assert c.post(url, json={"confirm": True}).status_code == 409            # la maintenance travaille
    c.post(f"{base}/maintenance/{run['id']}/stop")
    until(c, base, "stopped")
    [x] = suspended(c)
    assert not x["expected"] and rule()["disable"] == 1
    assert c.post(url, json={}).status_code == 400 and rule()["disable"] == 1
    assert c.post(url, json={"confirm": True}).status_code == 200
    assert "disable" not in rule() and not suspended(c)


@pytest.mark.parametrize("failback", [True, False])
def test_closing_without_return_reenables_only_if_nothing_would_move(lab, failback):
    c, base = lab
    ha_cluster(failback=failback)
    run = enter(c, base, target="b", accept_rules=True).json()
    until(c, base, "ok")
    assert c.post(f"{base}/maintenance/{run['id']}/close", json={"confirm": True, "type_name": "a"}).status_code == 200
    if failback:
        [x] = suspended(c)
        assert x["error"] and not x["expected"] and rule()["disable"] == 1
    else:
        assert not suspended(c) and "disable" not in rule()


def test_machines_already_brought_back_by_ha_still_get_their_rule_back(lab):
    c, base = lab
    ha_cluster()
    run = enter(c, base, target="b", accept_rules=True).json()
    until(c, base, "ok")
    ST["guests"][100]["node"] = "a"
    WRITES.clear()
    c.post(f"{base}/maintenance/{run['id']}/restore", json=GO)
    assert until(c, base, "ok")["closed"] and not posts() and "disable" not in rule()


def test_a_failed_reenable_keeps_the_maintenance_open_and_is_retried(lab):
    c, base = lab
    ha_cluster()
    run = enter(c, base, target="b", accept_rules=True).json()
    until(c, base, "ok")
    ST["rule_refused"] = True
    c.post(f"{base}/maintenance/{run['id']}/restore", json=GO)
    failed = until(c, base, "failed")
    assert failed["error"] == maintenance.RULES_LEFT and not failed["closed"] and suspended(c)[0]["error"]
    ST["rule_refused"] = False
    assert c.post(f"{base}/maintenance/{run['id']}/restore", json=GO).status_code == 202
    assert until(c, base, "ok")["closed"] and not suspended(c)


def test_a_rule_changed_meanwhile_is_not_overwritten(lab):
    c, base = lab
    ha_cluster(witness=True)
    name_witness(c, base)
    run = enter(c, base, accept_rules=True).json()
    until(c, base, "ok")
    rule()["nodes"] = "a,b,c"
    c.post(f"{base}/maintenance/{run['id']}/restore", json=GO)
    until(c, base, "failed")
    assert rule()["nodes"] == "a,b,c" and suspended(c)[0]["error"] == "la règle a été modifiée entre-temps : Kaji ne l'écrase pas tout seul"


@pytest.mark.parametrize("role", ["operator", "viewer"])
def test_only_an_administrator_puts_a_rule_back(lab, role):
    c, base = lab
    assert c.post("/api/kaji-users", json={"username": role, "password": PWD, "role": role}).status_code in (200, 201)
    c.post("/api/auth/logout"); c.post("/api/auth/login", json={"username": role, "password": PWD})
    assert c.post(f"{base}/ha-suspensions/1/restore", json={"confirm": True}).status_code == 403


def test_a_rule_disabled_between_the_preview_and_the_write_is_neither_touched_nor_remembered(lab, monkeypatch):
    c, base = lab
    ha_cluster(witness=True)
    name_witness(c, base)
    original = maintenance._suspend_rules

    async def disabled_meanwhile(*args):
        rule()["disable"] = 1
        await original(*args)

    monkeypatch.setattr(maintenance, "_suspend_rules", disabled_meanwhile)
    enter(c, base, accept_rules=True)
    until(c, base, "ok")
    assert not rule_writes() and not suspended(c) and rule()["disable"] == 1


def test_the_crm_gets_a_round_between_the_rule_change_and_the_first_migration(lab, monkeypatch):
    c, base = lab
    ha_cluster()
    monkeypatch.setattr(maintenance, "CRM_ROUND", 0.4)
    started = time.monotonic()
    enter(c, base, target="b", accept_rules=True)
    until(c, base, "ok")
    assert posts() and time.monotonic() - started >= 0.4


# ---------- pendant une mise à jour du cluster (#670) ----------

def cluster_update(base, status, closed=False):
    with Session(get_engine()) as s:
        s.add(ClusterUpdate(connection_id=int(base.rsplit("/", 1)[1]), status=status, closed=closed, nodes_json="[]", created_by="admin"))
        s.commit()


def drained(c, base):
    add(guest(200))
    assert enter(c, base).status_code == 202
    return until(c, base, "ok")["id"]


@pytest.mark.parametrize("route", ["enter", "resume", "restore", "close"])
def test_a_waiting_cluster_update_refuses_every_maintenance_action(lab, route):
    c, base = lab
    rid = None if route == "enter" else drained(c, base)
    add(guest(201))
    cluster_update(base, "waiting")
    before = len(WRITES)
    url = f"{base}/nodes/a/maintenance" if rid is None else f"{base}/maintenance/{rid}/{route}"
    r = c.post(url, json={"confirm": True, "type_name": "a", "accept_running": True, "accept_remaining": True, "accept_rules": True})
    assert r.status_code == 409 and "mise à jour du cluster est en cours" in r.json()["detail"]
    assert len(WRITES) == before
    run = state(c, base)["run"]
    assert (run is None) if rid is None else (run["id"] == rid and run["phase"] == "drain" and run["status"] == "ok")
    with Session(get_engine()) as s:
        last = s.scalars(select(AuditLog).order_by(AuditLog.id.desc())).first()
        assert last.status == "error" and last.action.startswith("maintenance-")


def test_a_running_cluster_update_refuses_too(lab, monkeypatch):
    c, base = lab
    add(guest(200))
    monkeypatch.setattr(clusterupdate, "latest", lambda db, cid: ClusterUpdate(status="running", closed=False))
    assert enter(c, base).status_code == 409 and posts() == []


@pytest.mark.parametrize("status,closed", [("stopped", False), ("failed", False), ("interrupted", False), ("waiting", True), ("ok", False)])
def test_a_cluster_update_that_no_longer_acts_blocks_nothing(lab, status, closed):
    c, base = lab
    add(guest(200))
    cluster_update(base, status, closed)
    assert enter(c, base).status_code == 202
    until(c, base, "ok")
