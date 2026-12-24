"""Test de restauration (#637) : garde-fous un par un. Faux Proxmox STRICT et à état, écrit d'après les sources de qemu-server : toute route ou tout paramètre imprévu échoue."""
import asyncio
import re
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import restoretest
from app import restoretestspec as spec
from app.config import get_settings
from app.db import get_engine
from app.deps import get_base_client_factory, service_factory
from app.main import app
from app.models import AuditLog, ClusterUpdate, MaintenanceRun, RestoreTest, RestoreTestSchedule, WitnessNode
from app.proxmox import ProxmoxClient
from app.witness import REFUSAL

PWD = "un-mot-de-passe-solide"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": "s3cr3t-value-xyz"}
GIB = 1 << 30
OLD = "nas:backup/vzdump-qemu-100-2026_12_01-02_00_00.vma.zst"
VOLID = "nas:backup/vzdump-qemu-100-2026_12_20-02_00_00.vma.zst"
PBS = "pbs:backup/vm/100/2026-12-21T02:00:00Z"
SOURCE = """#une note
#qmdump#map:scsi0:drive-scsi0:local-lvm:raw:
agent: 1
boot: order=scsi0;ide2;net0
cores: 2
ide2: local:iso/debian.iso,media=cdrom
memory: 2048
name: web
net0: virtio=BC:24:11:AA:BB:CC,bridge=vmbr0,tag=10
net1: e1000=BC:24:11:AA:BB:DD,bridge=vmbr1
onboot: 1
protection: 1
scsi0: local-lvm:vm-100-disk-0,size=8G
serial0: socket
smbios1: uuid=1b1c
vmgenid: 7c0d
"""
ALL = {p: 1 for p in ("Sys.Audit", "VM.Allocate", "VM.Audit", "VM.Backup", "VM.Config.CDROM", "VM.Config.Disk", "VM.Config.HWType", "VM.Config.Network", "VM.Config.Options", "VM.GuestAgent.Audit",
                      "VM.PowerMgmt", "Datastore.Allocate", "Datastore.AllocateSpace", "Datastore.Audit", "Mapping.Use")}
ST: dict = {}
WRITES: list = []


def reset():
    WRITES.clear(); ST.clear()
    ST.update(guests={100: {"node": "a", "type": "qemu", "name": "web", "status": "running", "config": {"name": "web", "net0": "virtio=BC:24:11:AA:BB:CC,bridge=vmbr0"}}},
              source=SOURCE, nextid=117, volumes={}, ha=[], repl=[], mem=4 * GIB, avail=500 * GIB, perms={}, tasks={}, n=0, online={"a", "b"}, backups=[OLD, VOLID], storages=None,
              keep_delete=set(), fail={}, task_fail={}, hold=set(), agent="ok", dies=False, extra={}, restore_leaves=None, on={}, quorate=1)


def _iso(volid):
    m = re.search(r"(\d{4})[_-](\d\d)[_-](\d\d)", volid)
    return int(datetime(*map(int, m.groups()), 2, tzinfo=timezone.utc).timestamp())


def _task(node, kind, vmid, done):
    ST["n"] += 1
    upid = f"UPID:{node}:0001A2B3:00C4D5E6:{ST['n']:08X}:{kind}:{vmid}:kaji@pve!kaji:"
    ST["tasks"][upid] = {"status": "running", "kind": kind, "vmid": vmid, "done": done}
    return upid


def _restored(data):
    """La configuration que Proxmox écrit à la FIN d'une restauration (`restore_update_config_line` puis `restore_merge_config`)."""
    vmid, store, cfg = int(data["vmid"]), data["storage"], {}
    for key, value in spec.parse_config(ST["source"]).items():
        if spec.DISK.fullmatch(key) and (not spec.is_cdrom(value) or "cloudinit" in value):
            if spec.excluded(value):
                continue
            opts = value.split(",")[1:]
            value = ",".join([f"{store}:vm-{vmid}-" + ("cloudinit" if "cloudinit" in value else f"disk-{len(cfg)}")] + opts)
        cfg[key] = value
    cfg.update({k: v for k, v in data.items() if k not in ("vmid", "archive", "storage", "unique")})
    cfg.update(ST["extra"])
    return cfg


def _handler(request: httpx.Request) -> httpx.Response:
    p, q, m = request.url.path.removeprefix("/api2/json"), dict(request.url.params), request.method
    ok = lambda data: httpx.Response(200, json={"data": data})      # noqa: E731
    no = lambda code, why: httpx.Response(code, json={"data": None}, extensions={"reason_phrase": why.encode()})      # noqa: E731
    parts = p.strip("/").split("/")
    data = {k: v[0] for k, v in parse_qs(request.content.decode(), keep_blank_values=True).items()}
    verb = f"{m} {re.sub(r'/(100|1[1-9]\d)(?=/|$)', '/ID', p)}"
    if m != "GET" and not p.endswith("/agent/ping"):
        WRITES.append((m, p, data or q))
    for key in (verb, p):
        if key in ST["on"]:
            ST["on"][key]()
        if key in ST["fail"]:
            code = ST["fail"][key]
            if code == "timeout":
                raise httpx.ReadTimeout("trop long", request=request)
            return no(code, "refus")
    if p == "/access/permissions":
        return ok({q["path"]: ST["perms"].get(q["path"], ST["perms"].get("*", ALL))})
    if p == "/cluster/status":
        return ok([{"type": "cluster", "name": "lab", "quorate": ST["quorate"]}] + [{"type": "node", "name": n, "online": int(n in ST["online"])} for n in ("a", "b")])
    if p == "/nodes":
        return ok([{"node": n, "status": "online" if n in ST["online"] else "offline", "maxmem": 32 * GIB, "mem": ST["mem"]} for n in ("a", "b")])
    if p == "/cluster/resources":
        return ok([{"vmid": v, "id": f"qemu/{v}", **{k: g[k] for k in ("node", "type", "name", "status")}} for v, g in ST["guests"].items()])
    if p == "/cluster/ha/resources":
        return ok(ST["ha"])
    if p == "/cluster/replication":
        return ok(ST["repl"])
    if p == "/cluster/nextid":
        if "vmid" in q:
            return no(400, "in use") if int(q["vmid"]) in ST["guests"] else ok(q["vmid"])
        return ok(str(ST["nextid"]))
    node = parts[1]
    if parts[2:] == ["storage"]:
        rows = ST["storages"] or [
            {"storage": "nas", "content": "backup,iso", "shared": 1, "active": 1, "enabled": 1, "avail": 900 * GIB, "total": 1000 * GIB},
            {"storage": "local-lvm", "content": "images,rootdir", "shared": 0, "active": 1, "enabled": 1, "avail": ST["avail"], "total": 1000 * GIB}]
        return ok([r for r in rows if q.get("content", "") in r["content"]])
    if parts[2] == "storage" and parts[4:] == ["content"]:
        store, vmid = parts[3], int(q["vmid"])
        rows = [{"volid": v, "content": "backup", "vmid": 100, "ctime": _iso(v), "size": GIB} for v in ST["backups"] if v.startswith(f"{store}:") and vmid == 100]
        rows += [{"volid": f"{store}:{x}", "content": "images", "vmid": vmid} for x in ST["volumes"].get((store, vmid), [])]
        if "content" not in q:
            rows.append({"volid": f"{store}:iso/debian.iso", "content": "iso"})                # Proxmox ne filtre pas les ISO par machine
        return ok([r for r in rows if q.get("content") in (None, r["content"])])
    if parts[2:] == ["vzdump", "extractconfig"]:
        assert set(q) == {"volume"}
        return ok(ST["source"])
    if parts[2:] == ["tasks"]:
        assert q["source"] == "active" and q["typefilter"] == "qmrestore"
        return ok([{"upid": u} for u, t in ST["tasks"].items() if t["status"] == "running" and str(t["vmid"]) == q["vmid"]])
    if parts[2] == "tasks" and parts[4:] == ["status"]:
        t = ST["tasks"][parts[3]]
        if t["status"] == "running" and t["kind"] not in ST["hold"]:
            bad = ST["task_fail"].get(t["kind"])
            t.update(status="stopped", exitstatus=bad or "OK")
            if not bad:
                t["done"]()
            elif t["kind"] == "qmrestore":                                                      # versions sans nettoyage : une machine vide, SANS marque
                ST["guests"].pop(t["vmid"]) if ST["restore_leaves"] is None else ST["guests"][t["vmid"]].update(config=dict(ST["restore_leaves"]))
        return ok({k: t[k] for k in ("status", "exitstatus") if k in t})
    assert parts[2] == "qemu", p
    if len(parts) == 3:
        assert m == "POST" and {"vmid", "archive", "storage"} <= set(data)
        assert not {"force", "start", "live-restore", "ha-managed"} & set(data) and not any(spec.DISK.fullmatch(k) for k in data)
        assert data["storage"] in ("local-lvm",) and data["archive"] in (*ST["backups"],)
        vmid = int(data["vmid"])
        if vmid in ST["guests"]:
            return no(500, f"unable to restore VM {vmid} - VM {vmid} already exists on node '{node}'")
        ST["guests"][vmid] = {"node": node, "type": "qemu", "name": f"VM {vmid}", "status": "stopped", "config": {"lock": "create"}}
        return ok(_task(node, "qmrestore", vmid, lambda: ST["guests"][vmid].update(config=_restored(data))))
    vmid = int(parts[3])
    g = ST["guests"].get(vmid)
    if g is None or g["node"] != node or g["type"] != "qemu":
        return no(500, f"Configuration file 'nodes/{node}/qemu-server/{vmid}.conf' does not exist")
    rest = "/".join(parts[4:])
    if m == "GET" and rest == "config":
        assert q == {"current": "1"}
        return ok({**g["config"], "digest": "d1"})
    if m == "GET" and rest == "pending":
        return ok([{"key": k, "value": v} for k, v in g["config"].items()] + ST.get("pending", []))
    if m == "PUT" and rest == "config":
        assert set(data) <= {"delete", "digest"}
        for key in data["delete"].split(","):
            assert key in g["config"], key
            if key not in ST["keep_delete"]:
                del g["config"][key]
        return ok(None)
    if m == "GET" and rest == "status/current":
        if ST["dies"] and g["status"] == "running" and vmid != 100:
            g["status"] = "stopped"
        return ok({"status": g["status"], "qmpstatus": ST.get("qmp", g["status"])})
    if m == "POST" and rest == "status/start":
        assert not data
        assert not [k for k in g["config"] if k.startswith("net")], "démarrée avec une carte réseau"
        return ok(_task(node, "qmstart", vmid, lambda: g.update(status="running")))
    if m == "POST" and rest == "status/stop":
        return ok(_task(node, "qmstop", vmid, lambda: g.update(status="stopped")))
    if m == "POST" and rest == "agent/ping":
        return {"ok": ok({}), "silent": no(500, "QEMU guest agent is not running"), "denied": no(403, "Permission check failed")}[ST["agent"]]
    if m == "DELETE" and rest == "":
        assert not q, "ni purge ni destroy-unreferenced-disks"
        if g["status"] != "stopped" or g["config"].get("protection") == "1" or g["config"].get("lock"):
            return no(500, "refus")
        return ok(_task(node, "qmdestroy", vmid, lambda: ST["guests"].pop(vmid)))
    raise AssertionError(f"route imprévue : {m} {p}")


BASE_FACTORY = lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler))      # noqa: E731


@pytest.fixture
def lab(client, monkeypatch):
    reset()
    for name, value in {"POLL": 0.002, "AGENT_SECONDS": 0.05, "CLEAN_SECONDS": 0.4, "LOST_SECONDS": 0.3, "BLIND_SECONDS": 0.1}.items():
        monkeypatch.setattr(restoretest, name, value)
    app.dependency_overrides[get_base_client_factory] = lambda: BASE_FACTORY
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    cid = client.post("/api/connections", json=BODY).json()["id"]
    yield client, f"/api/connections/{cid}"
    app.dependency_overrides.clear()
    restoretest._tasks.clear(); restoretest._starting.clear()


ASK = {"vmid": 100, "node": "a", "storage": "local-lvm", "hold_seconds": 30}


def plan(lab, **kw):
    c, base = lab
    r = c.post(f"{base}/restore-tests", json={**ASK, "dry_run": True, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def launch(lab, **kw):
    c, base = lab
    return c.post(f"{base}/restore-tests", json={**ASK, "confirm": True, **kw})


@pytest.fixture(autouse=True)
def _short_hold(monkeypatch):
    """L'API impose 30 s de maintien au moins : ramenées à `ST["hold_for"]` (0 par défaut)."""
    original = restoretest.start

    async def start(*a, **kw):
        return await original(*a, **{**kw, "hold": ST.get("hold_for", 0)})
    monkeypatch.setattr(restoretest, "start", start)


def finished(lab):
    c, base = lab
    for _ in range(1500):
        s = c.get(f"{base}/restore-tests").json()
        if s["running"] is None and s["items"]:
            return s["items"][0]
        time.sleep(0.004)
    raise AssertionError(s["running"])


def run(lab, **kw):
    r = launch(lab, **kw)
    assert r.status_code == 202, r.text
    return finished(lab)


def reasons(p):
    return [r["reason"] for r in p["reasons"]]


def audit(action=None):
    with Session(get_engine()) as db:
        rows = db.scalars(select(AuditLog).order_by(AuditLog.id)).all()
        return [(a.action.removeprefix("restore-test-"), a.status) for a in rows if a.action.startswith("restore-test-") and (action is None or a.action == f"restore-test-{action}")]


def verbs():
    return [(m, re.sub(r".*/qemu", "/qemu", p)) for m, p, _ in WRITES]


# ---------- déroulé normal ----------

def test_the_whole_story(lab):
    before = dict(ST["guests"][100])
    r = run(lab)
    assert (r["status"], r["proof"], r["agent"], r["cleanup"], r["vmid"]) == ("ok", "responds", "answered", "done", 117)
    assert r["volid"] == VOLID and r["duration"] is not None and r["error"] is None and r["identity"] == "kaji@pve!kaji"
    assert verbs() == [("POST", "/qemu"), ("PUT", "/qemu/117/config"), ("POST", "/qemu/117/status/start"), ("POST", "/qemu/117/status/stop"), ("DELETE", "/qemu/117")]
    sent = WRITES[0][2]
    assert sent["unique"] == "1" and sent["onboot"] == "0" and sent["protection"] == "0" and spec.MARKED.search(sent["description"])
    assert sent["net0"] == sent["net1"] == "virtio,link_down=1"                 # jamais les cartes d'origine, même un instant
    assert WRITES[1][2] == {"delete": "ide2,net0,net1", "digest": "d1"}
    assert ST["guests"] == {100: before}                                        # l'original n'a pas bougé, la copie n'existe plus
    assert audit() == [(a, "started") for a in ("start", "restore", "isolate", "boot", "verify", "stop", "delete", "end")]


def test_no_agent_means_only_started(lab):
    ST["source"] = SOURCE.replace("agent: 1\n", "")
    assert restoretest.W_NO_AGENT in [w["reason"] for w in plan(lab)["warnings"]]
    r = run(lab)
    assert (r["status"], r["proof"], r["agent"]) == ("ok", "started", "absent")


@pytest.mark.parametrize("agent", ["silent", "denied"])
def test_a_silent_agent_never_counts_as_an_answer(lab, agent):
    ST["agent"] = agent
    r = run(lab)
    assert (r["status"], r["proof"], r["agent"]) == ("ok", "started", agent)


def test_dry_run_writes_nothing_and_says_everything(lab):
    p = plan(lab)
    assert p["blocked"] is None and p["reasons"] == [] and p["missing"] == [] and WRITES == []
    assert p["vmid"] == 117 and p["backup"]["volid"] == VOLID and p["removed"] == ["ide2", "net0", "net1", "onboot"] and p["source"]["name"] == "web"
    assert p["disk_bytes"] == 8 * GIB and p["memory_bytes"] == 2 * GIB and p["agent"] is True and p["identity"] == "kaji@pve!kaji"


def test_confirm_is_required(lab):
    c, base = lab
    assert c.post(f"{base}/restore-tests", json=ASK).status_code == 400
    assert WRITES == [] and audit("start") == [("start", "error")]


def test_a_chosen_backup_and_a_pbs_backup(lab):
    assert run(lab, volid=OLD)["volid"] == OLD
    ST["storages"] = [{"storage": "pbs", "content": "backup", "shared": 1, "active": 1}, {"storage": "local-lvm", "content": "images", "active": 1, "avail": 500 * GIB, "total": 900 * GIB}]
    ST["backups"] = [PBS]
    assert run(lab)["volid"] == PBS


@pytest.mark.parametrize("volid", ["nas:backup/vzdump-lxc-100-2026_12_20-02_00_00.tar.zst", "nas:iso/x.iso", "../etc/passwd", "nas:backup/../../x.vma"])
def test_a_volume_that_is_not_a_vm_backup_is_refused(lab, volid):
    c, base = lab
    r = c.post(f"{base}/restore-tests", json={**ASK, "confirm": True, "volid": volid})
    assert r.status_code == 422 and WRITES == []


# ---------- contrôles préalables ----------

def _blocked(lab, reason, **kw):
    p = plan(lab, **kw)
    assert reason in reasons(p) and p["blocked"], p["reasons"]
    r = launch(lab, **kw)
    assert r.status_code == 409 and WRITES == [], r.text
    return p


def test_not_enough_space(lab):
    ST["avail"] = 107 * GIB                                    # 100 Gio (10 %) doivent rester libres : 7 pour 8
    _blocked(lab, restoretest.NO_SPACE)
    ST["avail"] = 109 * GIB
    assert plan(lab)["blocked"] is None


def test_not_enough_memory(lab):
    ST["mem"] = 27 * GIB
    _blocked(lab, restoretest.NO_RAM)


def test_offline_node_and_no_quorum(lab):
    ST["online"] = {"b"}
    _blocked(lab, restoretest.OFFLINE)
    ST.update(online={"a", "b"}, quorate=0)
    _blocked(lab, restoretest.NOT_QUORATE)


def test_witness_node_is_refused(lab):
    c, base = lab
    with Session(get_engine()) as db:
        db.add(WitnessNode(connection_id=int(base.rsplit("/", 1)[1]), node="a"))
        db.commit()
    _blocked(lab, REFUSAL)
    assert run(lab, node="b")["status"] == "ok"


def _maintenance(base, closed=False):
    with Session(get_engine()) as db:
        db.add(MaintenanceRun(connection_id=int(base.rsplit("/", 1)[1]), node="b", status="ok", closed=closed, created_by="x"))
        db.commit()


def test_refused_during_a_maintenance(lab):
    _maintenance(lab[1])
    _blocked(lab, restoretest.MAINTENANCE)


def test_a_maintenance_opened_meanwhile_prevents_the_boot(lab):
    ST["on"]["PUT /nodes/a/qemu/ID/config"] = lambda: _maintenance(lab[1])
    r = run(lab)
    assert (r["status"], r["error"], r["error_step"], r["cleanup"]) == ("failed", restoretest.MAINTENANCE, "start", "done")
    assert ("POST", "/qemu/117/status/start") not in verbs() and set(ST["guests"]) == {100}


def _cluster_update(base, **kw):
    with Session(get_engine()) as db:
        db.add(ClusterUpdate(**{"connection_id": int(base.rsplit("/", 1)[1]), "status": "waiting", "nodes_json": "[]", "created_by": "x", **kw}))
        db.commit()


def test_refused_during_a_cluster_update(lab):
    _cluster_update(lab[1])
    _blocked(lab, restoretest.UPDATING)


def test_a_finished_cluster_update_does_not_block(lab):
    _cluster_update(lab[1], status="ok", closed=True)
    assert plan(lab)["blocked"] is None


def test_a_cluster_update_opened_meanwhile_prevents_the_boot(lab):
    ST["on"]["PUT /nodes/a/qemu/ID/config"] = lambda: _cluster_update(lab[1])
    r = run(lab)
    assert (r["error"], r["error_step"], r["cleanup"]) == (restoretest.UPDATING, "start", "done") and ("POST", "/qemu/117/status/start") not in verbs()


@pytest.mark.parametrize("storage", ["nas", "absent"])
def test_destination_must_accept_vm_disks(lab, storage):
    _blocked(lab, restoretest.BAD_STORAGE, storage=storage)


def test_a_container_is_refused(lab):
    ST["guests"][100]["type"] = "lxc"
    _blocked(lab, restoretest.CONTAINER)


@pytest.mark.parametrize("line,reason", [
    ("args: -netdev user,id=x", spec.B_ROOT), ("hookscript: local:snippets/x.pl", spec.B_ROOT), ("parallel0: /dev/parport0", spec.B_ROOT), ("ivshmem: size=32", spec.B_ROOT),
    ("hostpci0: 0000:01:00.0,pcie=1", spec.B_RAW), ("usb0: host=1234:5678", spec.B_RAW), ("serial1: /dev/ttyS0", spec.B_RAW), ("template: 1", spec.B_TEMPLATE),
    ("hugepages: 1024", spec.B_UNKNOWN), ("nouveaute: 1", spec.B_UNKNOWN), ("scsi1: local-lvm:vm-100-disk-1", spec.B_SIZE)])
def test_what_cannot_be_isolated_is_refused_before_any_write(lab, line, reason):
    ST["source"] = SOURCE + line + "\n"
    p = _blocked(lab, reason)
    assert next(r for r in p["reasons"] if r["reason"] == reason)["what"] == line.split(":")[0]


def test_mapped_hardware_is_removed(lab):
    ST["source"] = SOURCE + "hostpci0: mapping=gpu,pcie=1\nusb0: mapping=cle\nusb1: spice\nvirtiofs0: partage,cache=auto\n"
    ST["perms"] = {"/mapping/pci/gpu": {}}
    assert {"path": "/mapping/pci/gpu", "privileges": ["Mapping.Use"]} in _blocked(lab, restoretest.RIGHTS_MISSING)["missing"]
    ST["perms"] = {}
    r = run(lab)
    assert r["status"] == "ok" and WRITES[1][2]["delete"] == "hostpci0,ide2,net0,net1,usb0,usb1,virtiofs0"


def test_excluded_disks_are_announced(lab):
    ST["source"] = SOURCE + "scsi1: local-lvm:vm-100-disk-1,backup=0,size=900G\n"
    p = plan(lab)
    assert p["blocked"] is None and p["disk_bytes"] == 8 * GIB and {"reason": restoretest.W_EXCLUDED, "what": "scsi1"} in p["warnings"]


# ---------- sauvegardes illisibles et droits ----------

def test_no_backup_is_only_said_when_everything_was_read(lab):
    ST["backups"] = []
    _blocked(lab, restoretest.NO_BACKUP)
    ST["perms"] = {"/storage": {}}                                             # la liste des stockages est peut-être filtrée
    p = _blocked(lab, restoretest.BLIND)
    assert restoretest.NO_BACKUP not in reasons(p)


def test_a_right_that_is_not_propagated_does_not_prove_the_storage_list(lab):
    ST["backups"], ST["perms"] = [], {"/storage": {"Datastore.Audit": 0}}      # 0 : droit sur `/storage` seul, un stockage peut manquer dans la liste
    assert restoretest.NO_BACKUP not in reasons(_blocked(lab, restoretest.BLIND))


def test_masked_backups_are_unreadable_not_absent(lab):
    ST["perms"] = {"/vms/100": {}, "/storage/nas": {"Datastore.AllocateSpace": 1}}
    p = _blocked(lab, restoretest.BLIND)
    assert {"path": "/vms/100", "privileges": ["VM.Backup"]} in p["missing"] and restoretest.NO_BACKUP not in reasons(p)


def test_storage_in_error_is_unreadable(lab):
    ST["fail"]["/nodes/a/storage/nas/content"] = ST["fail"]["/nodes/b/storage/nas/content"] = 500
    _blocked(lab, restoretest.BLIND)


def test_a_backup_only_seen_from_another_node(lab):
    ST["storages"] = [{"storage": "nas", "content": "backup", "shared": 0, "active": 1}, {"storage": "local-lvm", "content": "images", "active": 1, "avail": 500 * GIB, "total": 900 * GIB}]
    ST["fail"]["/nodes/a/storage/nas/content"] = 500
    _blocked(lab, restoretest.BLIND)


@pytest.mark.parametrize("path,privilege", [("/vms/117", "VM.Allocate"), ("/vms/117", "VM.Config.Network"), ("/vms/117", "VM.Config.CDROM"), ("/vms/117", "VM.PowerMgmt"),
                                            ("/storage/local-lvm", "Datastore.AllocateSpace"), ("/", "Sys.Audit")])
def test_each_missing_right_is_named_and_blocks(lab, path, privilege):
    ST["perms"] = {path: {k: v for k, v in ALL.items() if k != privilege}}
    p = _blocked(lab, restoretest.RIGHTS_MISSING)
    assert p["missing"] == [{"path": path, "privileges": [privilege]}]


def test_unreadable_rights_block(lab):
    ST["fail"]["/access/permissions"] = 500
    _blocked(lab, restoretest.RIGHTS_UNKNOWN)


# ---------- identifiant : libre ET vierge ----------

@pytest.mark.parametrize("setup", [
    lambda: ST["volumes"].update({("local-lvm", 117): ["vm-117-disk-0"]}),      # disque orphelin d'une ancienne machine 117 : il serait détruit avec la copie
    lambda: ST.update(ha=[{"sid": "vm:117", "state": "started"}]),              # la HA démarrerait la copie toute seule
    lambda: ST.update(repl=[{"id": "117-0", "guest": 117}])])
def test_a_free_but_haunted_id_is_skipped(lab, setup):
    setup()
    assert plan(lab)["vmid"] == 118


def test_protected_and_used_ids_are_skipped(lab, monkeypatch):
    monkeypatch.setattr(get_settings(), "kaji_protected_vmids", "117")
    ST["guests"][118] = {"node": "b", "type": "qemu", "name": "autre", "status": "running", "config": {}}
    assert plan(lab)["vmid"] == 119


def test_ha_unreadable_blocks(lab):
    ST["fail"]["/cluster/ha/resources"] = 500
    assert plan(lab)["blocked"]


def test_id_taken_between_the_check_and_the_restore(lab):
    other = {"node": "a", "type": "qemu", "name": "a-quelqu-un", "status": "running", "config": {"name": "a-quelqu-un", "net0": "virtio,bridge=vmbr0"}}
    ST["on"]["POST /nodes/a/qemu"] = lambda: ST["guests"].update({117: other})
    r = run(lab)
    assert (r["status"], r["error"], r["cleanup"]) == ("failed", restoretest.E_RESTORE, "none") and "already exists" in r["error_what"]
    assert verbs() == [("POST", "/qemu")] and ST["guests"][117] is other and other["status"] == "running"


# ---------- isolement ----------

def _never_booted(r, cleanup="done"):
    assert r["status"] == "failed" and r["cleanup"] == cleanup and r["proof"] == "none"
    assert ("POST", "/qemu/117/status/start") not in verbs()


def test_a_network_card_still_there_after_the_reread_prevents_the_boot(lab):
    ST["keep_delete"] = {"net1"}                                                # Proxmox dit « OK » mais la carte est toujours là
    r = run(lab)
    _never_booted(r)
    assert r["error"] == restoretest.E_ISOLATE and spec.B_NET in r["error_what"] and "net1" in r["error_what"] and set(ST["guests"]) == {100}


def test_a_card_coming_back_just_before_the_boot(lab):
    ST["on"]["/nodes/a/qemu/117/status/current"] = lambda: ST["guests"][117]["config"].update(net0="virtio,bridge=vmbr0")
    r = run(lab)
    _never_booted(r)
    assert r["error_step"] == "start" and spec.B_NET in r["error_what"]


@pytest.mark.parametrize("extra,reason", [
    ({"scsi1": "local-lvm:vm-100-disk-0,size=8G"}, spec.B_FOREIGN), ({"scsi1": "/dev/sdb,size=8G"}, spec.B_FOREIGN), ({"scsi1": "autre:vm-117-disk-0"}, spec.B_FOREIGN),
    ({"args": "-netdev user"}, spec.B_ROOT), ({"lock": "backup"}, spec.B_UNKNOWN)])
def test_anything_unproven_prevents_the_boot(lab, extra, reason):
    ST["extra"] = extra
    r = run(lab)
    _never_booted(r, "left" if "lock" in extra else "done")
    assert reason in r["error_what"]


def test_a_pending_change_prevents_the_boot(lab):
    ST["pending"] = [{"key": "net5", "pending": "virtio,bridge=vmbr0"}]
    r = run(lab)
    _never_booted(r)
    assert spec.B_PENDING in r["error_what"]


def test_a_removal_still_pending_prevents_the_boot(lab):
    ST["pending"] = [{"key": "net1", "value": "virtio,bridge=vmbr1", "delete": 1}]     # retrait accepté mais pas encore appliqué : la carte est toujours là
    r = run(lab)
    _never_booted(r)
    assert spec.B_PENDING in r["error_what"]


def test_the_reread_itself_checks_the_marker():
    marker = spec.new_marker()
    config = {"name": "x", "scsi0": "local-lvm:vm-117-disk-0,size=8G", "description": spec.description(marker, 100)}
    assert spec.not_isolated(config, [], 117, "local-lvm", marker) == []
    assert [r["reason"] for r in spec.not_isolated(config, [], 117, "local-lvm", spec.new_marker())] == [spec.B_MARK]


def test_a_refused_removal_prevents_the_boot(lab):
    ST["fail"]["PUT /nodes/a/qemu/ID/config"] = 403
    _never_booted(run(lab))


def test_ha_adopting_the_copy_prevents_the_boot(lab):
    ST["on"]["PUT /nodes/a/qemu/ID/config"] = lambda: ST.update(ha=[{"sid": "vm:117"}])
    r = run(lab)
    _never_booted(r)
    assert r["error"] == restoretest.E_HA


def test_a_copy_already_running_is_a_failure(lab):
    ST["on"]["PUT /nodes/a/qemu/ID/config"] = lambda: ST["guests"][117].update(status="running")
    r = run(lab)
    assert r["error"] == restoretest.E_RUNNING and r["cleanup"] == "done" and ("POST", "/qemu/117/status/start") not in verbs()


def test_a_card_added_while_it_runs_ends_the_test(lab):
    ST["on"]["POST /nodes/a/qemu/ID/agent/ping"] = lambda: ST["guests"][117]["config"].update(net0="virtio,bridge=vmbr0")
    ST["agent"] = "silent"
    r = run(lab)
    assert r["status"] == "failed" and spec.B_NET in r["error_what"] and r["cleanup"] == "done"


# ---------- échec à chaque étape : toujours nettoyé, ou signalé ----------

def test_failed_restore_that_left_nothing(lab):
    ST["task_fail"]["qmrestore"] = "vma: restore failed"
    r = run(lab)
    assert (r["status"], r["error"], r["error_what"], r["error_step"], r["cleanup"]) == ("failed", restoretest.E_TASK, "vma: restore failed", "restore", "done")


def test_failed_restore_that_left_an_unmarked_machine_is_reported_not_deleted(lab):
    ST["task_fail"]["qmrestore"], ST["restore_leaves"] = "no space left", {"memory": "128"}
    r = run(lab)
    assert (r["cleanup"], r["cleanup_detail"]) == ("left", restoretest.C_NOT_OURS) and 117 in ST["guests"] and verbs() == [("POST", "/qemu")]
    s = lab[0].get(f"{lab[1]}/restore-tests").json()
    assert [x["vmid"] for x in s["leftovers"]] == [117]
    WRITES.clear()
    _blocked(lab, restoretest.LEFTOVER)                                        # pas d'accumulation


@pytest.mark.parametrize("lost", ["timeout", 595, 596])                          # 595 et plus : le nœud contacté n'a pas eu la réponse du nœud visé
def test_restore_call_without_an_answer_still_looks_for_the_copy(lab, lost):
    """Proxmox a lancé la restauration mais la réponse s'est perdue : la copie doit être retrouvée et supprimée."""
    def restored_anyway():
        data = WRITES[-1][2]
        ST["guests"][117] = {"node": "a", "type": "qemu", "name": "x", "status": "stopped", "config": {"lock": "create"}}
        _task("a", "qmrestore", 117, lambda: ST["guests"][117].update(config=_restored(data)))
    ST["on"]["POST /nodes/a/qemu"], ST["fail"]["POST /nodes/a/qemu"] = restored_anyway, lost
    r = run(lab)
    assert (r["status"], r["cleanup"]) == ("failed", "done") and set(ST["guests"]) == {100}


@pytest.mark.parametrize("task,error", [("qmstart", restoretest.E_START)])
def test_failed_boot(lab, task, error):
    ST["task_fail"][task] = "start failed: QEMU exited with code 1"
    r = run(lab)
    assert (r["status"], r["error"], r["error_step"], r["cleanup"]) == ("failed", error, "start", "done") and "QEMU exited" in r["error_what"]


def test_a_machine_that_dies_is_a_failure(lab):
    ST["dies"] = True
    r = run(lab)
    assert (r["status"], r["error"], r["error_step"], r["proof"], r["cleanup"]) == ("failed", restoretest.E_DIED, "verify", "none", "done")


def test_running_must_hold_for_the_whole_delay(lab):
    ST.update(hold_for=1, source=SOURCE.replace("agent: 1\n", ""))
    began = time.monotonic()
    launch(lab)
    _until(lab, "verify")
    time.sleep(0.5)
    ST["dies"] = True                                                          # en marche depuis une demi-seconde, puis s'arrête : pas une preuve
    r = finished(lab)
    assert (r["status"], r["proof"]) == ("failed", "none")
    ST["dies"] = False
    assert run(lab)["status"] == "ok" and time.monotonic() - began > 1.4


def test_a_passing_backup_lock_while_it_runs_is_not_a_failure(lab):
    ST.update(hold_for=1, source=SOURCE.replace("agent: 1\n", ""))
    launch(lab)
    _until(lab, "verify")
    config = ST["guests"][117]["config"]
    config["lock"] = "backup"                                                  # une tâche de sauvegarde passe sur la copie, puis se termine
    time.sleep(0.4)
    del config["lock"]
    r = finished(lab)
    assert (r["status"], r["proof"], r["cleanup"]) == ("ok", "started", "done")


def test_memory_gone_during_the_restore_prevents_the_boot(lab):
    ST["on"]["PUT /nodes/a/qemu/ID/config"] = lambda: ST.update(mem=31 * GIB)
    r = run(lab)
    _never_booted(r)
    assert (r["error"], r["error_step"]) == (restoretest.NO_RAM, "start")


@pytest.mark.parametrize("qmp", ["paused", "io-error", "internal-error", "guest-panicked"])
def test_running_but_stuck_is_a_failure(lab, qmp):
    ST["on"]["POST /nodes/a/qemu/ID/status/start"] = lambda: ST.update(qmp=qmp)
    r = run(lab)
    assert r["status"] == "failed" and r["error"] == restoretest.E_DIED and qmp in r["error_what"]


def test_failed_delete_is_retried_then_reported(lab):
    ST["task_fail"]["qmdestroy"] = "device busy"
    r = run(lab)
    assert (r["status"], r["cleanup"], r["cleanup_detail"]) == ("ok", "left", restoretest.C_FAILED)
    assert len([v for v in verbs() if v[0] == "DELETE"]) == restoretest.DELETE_TRIES and audit("end") == [("end", "error")]


def test_failed_stop_is_reported(lab):
    ST["task_fail"]["qmstop"] = "timeout"
    r = run(lab)
    assert r["cleanup"] == "left" and ("DELETE", "/qemu/117") not in verbs()


# ---------- suppression : identifiant ET marque ----------

@pytest.mark.parametrize("change,detail", [
    ({"description": "autre chose"}, restoretest.C_NOT_OURS), ({"description": f"{spec.MARK}:{'0' * 32}"}, restoretest.C_NOT_OURS), ({"name": "gardee-par-un-admin"}, restoretest.C_CHANGED),
    ({"unused0": "local-lvm:vm-117-disk-9"}, restoretest.C_CHANGED), ({"template": 1}, restoretest.C_CHANGED)])
def test_the_slightest_deviation_prevents_the_deletion(lab, change, detail):
    ST["on"]["POST /nodes/a/qemu/ID/status/stop"] = lambda: ST["guests"][117]["config"].update(change)
    r = run(lab)
    assert (r["cleanup"], r["cleanup_detail"]) == ("left", detail) and 117 in ST["guests"] and ("DELETE", "/qemu/117") not in verbs()


def test_an_unmarked_machine_is_not_even_stopped(lab):
    ST["on"]["POST /nodes/a/qemu/ID/agent/ping"] = lambda: ST["guests"][117]["config"].pop("description", None)
    r = run(lab)
    assert r["cleanup"] == "left" and ST["guests"][117]["status"] == "running" and ("POST", "/qemu/117/status/stop") not in verbs()


def test_an_orphan_disk_adopted_by_the_copy_is_never_destroyed(lab):
    ST["extra"] = {"unused0": "local-lvm:vm-117-disk-7"}
    r = run(lab)
    _never_booted(r, "left")
    assert spec.B_UNUSED in r["error_what"] and 117 in ST["guests"]


def test_a_copy_without_the_marker_is_never_configured(lab):
    ST["extra"] = {"description": "sans marque"}
    r = run(lab)
    assert r["error"] == restoretest.E_NOT_OURS and r["cleanup"] == "left" and verbs() == [("POST", "/qemu")]


def test_a_copy_moved_to_another_node_is_followed(lab):
    ST["on"]["POST /nodes/a/qemu/ID/status/stop"] = lambda: None
    ST["on"]["POST /nodes/a/qemu/ID/agent/ping"] = lambda: ST["guests"][117].update(node="b")
    r = run(lab)
    assert r["cleanup"] == "done" and any(p == "/nodes/b/qemu/117" for m, p, _ in WRITES if m == "DELETE")


def test_a_protected_or_original_id_is_never_deleted(lab, monkeypatch):
    ST["on"]["POST /nodes/a/qemu/ID/status/start"] = lambda: monkeypatch.setattr(get_settings(), "kaji_protected_vmids", "117")
    r = run(lab)
    assert (r["cleanup"], r["cleanup_detail"]) == ("left", restoretest.C_PROTECTED)


def test_clean_again_then_dismiss(lab):
    c, base = lab
    ST["task_fail"]["qmdestroy"] = "device busy"
    r = run(lab)
    url = f"{base}/restore-tests/{r['id']}"
    assert c.post(f"{url}/cleanup", json={}).status_code == 400
    assert c.delete(base).status_code == 409                                   # la connexion porte la seule trace de la copie
    ST["task_fail"].clear()
    assert c.post(f"{url}/cleanup", json={"confirm": True}).status_code == 202
    r = finished(lab)
    assert (r["status"], r["cleanup"], r["cleanup_detail"]) == ("ok", "done", None) and set(ST["guests"]) == {100}
    assert c.post(f"{url}/cleanup", json={"confirm": True}).status_code == 409 and c.post(f"{url}/dismiss", json={"confirm": True}).status_code == 409
    ST["extra"] = {"unused0": "local-lvm:vm-117-disk-7"}
    r = run(lab)
    url = f"{base}/restore-tests/{r['id']}"
    assert c.post(f"{url}/dismiss", json={}).status_code == 400 and c.post(f"{url}/dismiss", json={"confirm": True}).json()["cleanup"] == "dismissed"
    assert c.get(f"{base}/restore-tests").json()["leftovers"] == [] and 117 in ST["guests"]
    assert c.delete(base).status_code == 204
    with Session(get_engine()) as db:
        assert db.scalars(select(RestoreTest)).all() == []


# ---------- un seul à la fois, arrêt ----------

def _until(lab, step):
    c, base = lab
    for _ in range(1500):
        now = c.get(f"{base}/restore-tests").json()["running"]
        if now and now["step"] == step:
            return now
        time.sleep(0.003)
    raise AssertionError(step)


def test_only_one_test_at_a_time(lab):
    ST["hold"] = {"qmrestore"}
    assert launch(lab).status_code == 202
    assert launch(lab).status_code == 409 and restoretest.BUSY in reasons(plan(lab)) and lab[0].delete(lab[1]).status_code == 409
    ST["hold"] = set()
    assert finished(lab)["status"] == "ok" and len([w for w in WRITES if w[1].endswith("/qemu")]) == 1


def test_two_simultaneous_starts_create_one_copy(lab):
    conn = int(lab[1].rsplit("/", 1)[1])

    async def slow(request):
        await asyncio.sleep(0.002)                                             # sans attente, le second lancement ne commencerait qu'après le premier
        return _handler(request)
    factory = lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(slow))      # noqa: E731

    async def both():
        async def one():
            with Session(get_engine(), expire_on_commit=False) as db:
                return await restoretest.start(db, factory, conn, "x", vmid=100, node="a", storage="local-lvm")
        out = await asyncio.gather(one(), one(), return_exceptions=True)
        await asyncio.gather(*restoretest._tasks.values())
        return out
    out = asyncio.run(both())
    assert sorted(type(x).__name__ for x in out) == ["HTTPException", "RestoreTest"] and len([w for w in WRITES if w[1].endswith("/qemu")]) == 1
    assert restoretest._starting == set()


def test_stop_during_the_restore_waits_for_its_end(lab):
    c, base = lab
    ST["hold"] = {"qmrestore"}
    launch(lab)
    now = _until(lab, "restore")
    assert c.post(f"{base}/restore-tests/{now['id']}/stop").json()["stop_requested"] is True
    assert c.post(f"{base}/restore-tests/{now['id']}/cleanup", json={"confirm": True}).status_code == 409
    time.sleep(0.05)
    assert c.get(f"{base}/restore-tests").json()["running"]                    # la tâche n'est pas annulée
    with Session(get_engine()) as db:
        assert restoretest.recover(db, service_factory(BASE_FACTORY)) == []    # essai vivant : le planificateur ne le « reprend » pas (il le nettoierait en pleine restauration)
    ST["hold"] = set()
    r = finished(lab)
    assert (r["status"], r["cleanup"]) == ("stopped", "done") and verbs() == [("POST", "/qemu"), ("DELETE", "/qemu/117")]
    assert c.post(f"{base}/restore-tests/{r['id']}/stop").status_code == 409


# ---------- redémarrage de Kaji ----------

def _interrupted(lab, step, upid=None, cleanup="pending", outcome=None):
    marker = spec.new_marker()
    with Session(get_engine()) as db:
        row = RestoreTest(connection_id=int(lab[1].rsplit("/", 1)[1]), source_vmid=100, volid=VOLID, node="a", storage="local-lvm", vmid=117, copy_name="kaji-essai-100", marker=marker,
                          hold_seconds=0, status="running", step=step, upid=upid, cleanup=cleanup, outcome=outcome, created_by="admin")
        db.add(row)
        db.commit()
        return row.id, marker


def test_stop_is_refused_once_the_result_is_known(lab):
    run_id, _ = _interrupted(lab, "delete", outcome="failed")                  # il ne reste que le nettoyage : rien à arrêter
    r = lab[0].post(f"{lab[1]}/restore-tests/{run_id}/stop")
    assert r.status_code == 409 and r.json()["detail"] == restoretest.NOT_RUNNING


def _copy(marker, status="stopped", **config):
    ST["guests"][117] = {"node": "a", "type": "qemu", "name": "kaji-essai-100", "status": status,
                         "config": {"name": "kaji-essai-100", "description": spec.description(marker, 100), "net0": "virtio,link_down=1", **config}}


def _recover():
    async def go():
        with Session(get_engine(), expire_on_commit=False) as db:
            ids = restoretest.recover(db, service_factory(BASE_FACTORY))
        for i in ids:
            await restoretest.wait(i)
        return ids
    return asyncio.run(go())


@pytest.mark.parametrize("step,status", [("isolate", "stopped"), ("start", "running"), ("verify", "running"), ("stop", "running"), ("delete", "stopped")])
def test_restart_in_the_middle_only_cleans(lab, step, status):
    run_id, marker = _interrupted(lab, step)
    _copy(marker, status)
    assert lab[0].get(f"{lab[1]}/restore-tests").json()["running"]["orphan"] is True
    assert _recover() == [run_id]
    r = finished(lab)
    assert (r["status"], r["error"], r["cleanup"]) == ("interrupted", restoretest.E_RESTARTED, "done") and set(ST["guests"]) == {100}
    assert ("POST", "/qemu/117/status/start") not in verbs() and ("POST", "/qemu") not in verbs()


@pytest.mark.parametrize("saved", [True, False])
def test_restart_during_the_restore_follows_the_task(lab, saved):
    """`saved` : l'UPID était enregistré ; sinon Kaji est mort juste après l'appel et retrouve la tâche active. Jamais de seconde restauration."""
    run_id, marker = _interrupted(lab, "restore")
    ST["guests"][117] = {"node": "a", "type": "qemu", "name": "x", "status": "stopped", "config": {"lock": "create"}}
    upid = _task("a", "qmrestore", 117, lambda: _copy(marker))
    if saved:
        with Session(get_engine()) as db:
            db.get(RestoreTest, run_id).upid = upid
            db.commit()
    _recover()
    r = finished(lab)
    assert (r["status"], r["cleanup"]) == ("interrupted", "done") and verbs() == [("DELETE", "/qemu/117")] and ST["tasks"][upid]["status"] == "stopped"


def test_restart_before_the_restore_leaves_nothing(lab):
    _interrupted(lab, "restore")
    _recover()
    assert finished(lab)["cleanup"] == "done" and WRITES == []


def test_restart_does_not_touch_a_machine_that_took_the_id(lab):
    _interrupted(lab, "restore")
    ST["guests"][117] = {"node": "a", "type": "qemu", "name": "a-quelqu-un", "status": "running", "config": {"name": "a-quelqu-un"}}
    _recover()
    r = finished(lab)
    assert (r["cleanup"], r["cleanup_detail"]) == ("left", restoretest.C_NOT_OURS) and WRITES == []


def test_restart_while_cleaning_keeps_the_result(lab):
    _, marker = _interrupted(lab, "delete", outcome="ok")
    _copy(marker)
    _recover()
    r = finished(lab)
    assert (r["status"], r["error"], r["cleanup"]) == ("ok", None, "done")


def test_a_locked_copy_is_waited_for_then_reported(lab):
    _, marker = _interrupted(lab, "verify")
    _copy(marker, lock="backup")
    _recover()
    r = finished(lab)
    assert (r["cleanup"], r["cleanup_detail"]) == ("left", restoretest.C_LOCKED) and WRITES == []


def test_unreachable_proxmox_reports_the_copy(lab):
    _, marker = _interrupted(lab, "verify")
    _copy(marker)
    ST["fail"]["/nodes/a/qemu/117/config"] = 595
    _recover()
    r = finished(lab)
    assert (r["cleanup"], r["cleanup_detail"]) == ("left", restoretest.C_UNREACHABLE) and WRITES == []


# ---------- planification ----------

PLAN = {**ASK, "days": [3], "time": "03:00", "timezone": "UTC", "confirm": True}
DUE = datetime(2026, 12, 24, 3, 0, 5, tzinfo=timezone.utc)                     # un jeudi


def _due(now=DUE):
    async def go():
        with Session(get_engine(), expire_on_commit=False) as db:
            ids = await restoretest.run_due(db, service_factory(BASE_FACTORY), now)
        await asyncio.gather(*restoretest._launches)
        await asyncio.gather(*restoretest._tasks.values())
        return ids
    return asyncio.run(go())


def test_the_scheduler_loop_calls_the_tests_even_when_another_part_fails(lab, monkeypatch):
    from app import healthreport, scheduler
    calls = []

    async def due(db, factory, now=None):
        calls.append(1)
        raise RuntimeError("une erreur ne doit pas arrêter la boucle")

    async def broken(*a, **kw):
        raise RuntimeError("panne")
    monkeypatch.setattr(restoretest, "run_due", due)
    monkeypatch.setattr(healthreport, "run_due", broken)
    monkeypatch.setattr(scheduler, "run_due", broken)

    async def go():
        task = asyncio.create_task(scheduler.loop(BASE_FACTORY, lambda: Session(get_engine()), interval=0.01, alerts_every=3600))
        for _ in range(300):
            await asyncio.sleep(0.01)
            if len(calls) >= 2:
                break
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    assert len(calls) >= 2


def test_schedule_runs_once_and_lands_in_the_history(lab):
    c, base = lab
    assert c.post(f"{base}/restore-tests/schedules", json={**PLAN, "confirm": False}).status_code == 400
    s = c.post(f"{base}/restore-tests/schedules", json=PLAN)
    assert s.status_code == 201 and s.json()["next_run"] and WRITES == []
    assert _due(DUE.replace(hour=4)) == [] and _due() == [s.json()["id"]] and _due() == []
    r = finished(lab)
    assert (r["status"], r["schedule_id"], r["created_by"]) == ("ok", s.json()["id"], restoretest.ACTOR)


def test_a_scheduled_refusal_is_visible(lab):
    c, base = lab
    c.post(f"{base}/restore-tests/schedules", json=PLAN)
    ST["avail"] = 0
    _due()
    r = finished(lab)
    assert (r["status"], r["error"], r["cleanup"], r["vmid"]) == ("refused", restoretest.NO_SPACE, "none", None) and WRITES == []


def test_scheduling_checks_the_background_identity(lab, monkeypatch):
    """Le jeton de service n'a pas ces droits : c'est dit, et la planification est refusée, sans rien élargir."""
    c, base = lab
    from app.routers import restore_tests
    seen = []

    def service(_base):
        def factory(**kw):
            seen.append(1)
            ST["perms"] = {"*": {"Sys.Audit": 1, "VM.Audit": 1, "VM.PowerMgmt": 1, "Datastore.Audit": 1}}
            return BASE_FACTORY(**kw)
        return factory
    monkeypatch.setattr(restore_tests, "service_factory", service)
    p = c.post(f"{base}/restore-tests/schedules", json={**PLAN, "dry_run": True}).json()
    assert seen and restoretest.RIGHTS_MISSING in reasons(p) and p["missing"] and p["can_schedule"] is False
    assert c.post(f"{base}/restore-tests/schedules", json=PLAN).status_code == 409
    from app.routers.service_tokens import ALLOWED_PRIVILEGES
    assert not {"VM.Allocate", "VM.Backup", "Datastore.AllocateSpace"} & ALLOWED_PRIVILEGES


def test_a_passing_problem_does_not_prevent_scheduling(lab):
    c, base = lab
    ST["mem"] = 31 * GIB
    p = c.post(f"{base}/restore-tests/schedules", json={**PLAN, "dry_run": True}).json()
    assert p["blocked"] and p["can_schedule"] is True
    s = c.post(f"{base}/restore-tests/schedules", json=PLAN)
    assert s.status_code == 201
    sid = s.json()["id"]
    ST["fail"]["/cluster/status"] = 500
    assert c.put(f"{base}/restore-tests/schedules/{sid}", json=PLAN).status_code == 409
    assert c.put(f"{base}/restore-tests/schedules/{sid}", json={**PLAN, "enabled": False}).json()["enabled"] is False      # désactiver reste possible
    assert _due() == []
    assert c.delete(f"{base}/restore-tests/schedules/{sid}").status_code == 400
    assert c.delete(f"{base}/restore-tests/schedules/{sid}?confirm=true").json() == {"deleted": sid}
    with Session(get_engine()) as db:
        assert db.scalars(select(RestoreTestSchedule)).all() == []


@pytest.mark.parametrize("bad", [{"days": []}, {"days": [7]}, {"days": [1, 1]}, {"time": "25:00"}, {"timezone": "Mars/Olympus"}, {"node": "a;b"}, {"storage": "../x"}, {"vmid": 1}, {"hold_seconds": 99999}])
def test_invalid_schedules(lab, bad):
    c, base = lab
    assert c.post(f"{base}/restore-tests/schedules", json={**PLAN, **bad}).status_code == 422


# ---------- rôles ----------

def test_only_an_admin_writes(lab):
    c, base = lab
    for role in ("operator", "viewer"):
        c.post("/api/kaji-users", json={"username": role, "password": PWD, "role": role})
        c.post("/api/auth/logout"); c.post("/api/auth/login", json={"username": role, "password": PWD})
        assert c.get(f"{base}/restore-tests").status_code == 200
        for path in ("", "/schedules", "/1/stop", "/1/cleanup", "/1/dismiss"):
            assert c.post(f"{base}/restore-tests{path}", json={**PLAN}).status_code == 403
        c.post("/api/auth/logout"); c.post("/api/auth/login", json={"username": "admin", "password": PWD})
    assert WRITES == []


def test_unknown_ids(lab):
    c, base = lab
    assert c.post(f"{base}/restore-tests/99/stop").status_code == 404 and c.get("/api/connections/99/restore-tests").status_code == 404
    assert c.put(f"{base}/restore-tests/schedules/99", json=PLAN).status_code == 404


# ---------- fonctions pures ----------

def test_the_marker_must_be_exact():
    m = spec.new_marker()
    assert spec.has_marker({"description": spec.description(m, 100)}, m) and not spec.has_marker({"description": spec.description(m, 100)}, "")
    for text in (None, "", m, f"x {spec.MARK}:{m}", f"note\n{spec.MARK}:{m}", f"{spec.MARK}:{m}\n{spec.MARK}:{'0' * 32}", f"{spec.MARK}:{m}0"):
        assert not spec.has_marker({"description": text}, m), text


def test_cloudinit_stays_and_other_drives_go():
    assert spec.classify("ide2", "local-lvm:vm-117-cloudinit,media=cdrom") == "keep" and spec.classify("ide2", "none,media=cdrom") == "keep"
    assert spec.classify("ide2", "cdrom,media=cdrom") == "remove" and spec.classify("sata0", "local:iso/x.iso,media=cdrom,size=3M") == "remove"


@pytest.mark.parametrize("volume,mine", [("s:vm-117-disk-0", True), ("s:117/vm-117-disk-0.qcow2", True), ("s:vm-1170-disk-0", False), ("s:117/vm-118-disk-0.raw", False), ("t:vm-117-disk-0", False),
                                         ("s:base-117-disk-0", False), ("/dev/sda", False), ("s:117/../vm-117-disk-0", False)])
def test_owned(volume, mine):
    assert spec.owned(volume, 117, "s") is mine


def test_snapshot_sections_of_a_saved_config_are_ignored():
    assert spec.parse_config("name: a\n[snap]\nnet0: x\n") == {"name": "a"}
