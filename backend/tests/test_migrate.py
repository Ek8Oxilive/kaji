from urllib.parse import parse_qs

import httpx
import pytest
from pydantic import ValidationError

from app.deps import get_client_factory
from app.main import app
from app.proxmox import ProxmoxClient
from app.routers.migrate import MigrateBody, lxc_local, shape_preflight

# ---------- vérifications préalables ----------

RAW = {"running": 0, "allowed_nodes": ["enzo2", "enzo"], "not_allowed_nodes": {"enzo3": {"unavailable_storages": ["nfs"]}},
       "local_disks": [{"volid": "local-lvm:vm-115-disk-0", "size": 1073741824}, {"volid": "local:iso/x.iso", "cdrom": 1}],
       "local_resources": ["pci:0000:01:00"]}


def test_preflight_excludes_source_cdrom_and_explains_blockers():
    p = shape_preflight(RAW, "enzo", ["enzo", "enzo2"])
    assert p["preflight"] is True and p["allowed_nodes"] == ["enzo2"]
    assert p["not_allowed"] == [{"node": "enzo3", "reasons": ["stockage indisponible : nfs"]}]
    assert [d["volid"] for d in p["local_disks"]] == ["local-lvm:vm-115-disk-0"] and p["local_resources"] == ["pci:0000:01:00"]


def test_node_both_allowed_and_refused_without_reason_is_kept_as_allowed():
    p = shape_preflight({"allowed_nodes": ["enzo", "enzo2"], "not_allowed_nodes": {"enzo2": {"unavailable_storages": []}}}, "enzo", ["enzo", "enzo2"])
    assert p["allowed_nodes"] == ["enzo2"] and p["not_allowed"] == []


def test_node_refused_with_a_reason_is_never_offered():
    raw = {"allowed_nodes": ["enzo", "enzo2"], "not_allowed_nodes": {"enzo2": {"unavailable_storages": ["nfs"]}}}
    p = shape_preflight(raw, "enzo", ["enzo", "enzo2"])
    assert p["allowed_nodes"] == [] and p["not_allowed"] == [{"node": "enzo2", "reasons": ["stockage indisponible : nfs"]}]


@pytest.mark.parametrize("raw", [None, {}, [], {"running": 1}])
def test_preflight_falls_back_to_online_nodes(raw):
    p = shape_preflight(raw, "enzo", ["enzo", "enzo2", "enzo3"])
    assert p["preflight"] is False and p["allowed_nodes"] == ["enzo2", "enzo3"] and p["local_disks"] == []


@pytest.mark.parametrize("bad", [{"target_node": "a;b"}, {"target_node": "-x"}, {"target_node": "a b"}, {"target_storage": "a;b"}, {"target_storage": "../x"}])
def test_invalid_bodies_rejected(bad):
    with pytest.raises(ValidationError):
        MigrateBody(**{"target_node": "enzo2", **bad})


# ---------- API ----------

PWD = "un-mot-de-passe-solide"
SECRET = "s3cr3t-value-xyz"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": SECRET}
UPID = "UPID:enzo:0001A2B3:00C4D5E6:67890ABC:qmigrate:115:kaji@pve!kaji:"
STATE = {"status": "stopped", "preflight": RAW}
CALLS: list = []
FAIL: dict = {}


def _handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path.removeprefix("/api2/json")
    CALLS.append((request.method, p, {k: v[0] for k, v in parse_qs(request.content.decode()).items()}))
    if FAIL.get("code") and request.method == "POST":
        return httpx.Response(FAIL["code"], json={"data": None})
    if p.endswith("/status/current"):
        return httpx.Response(200, json={"data": {"status": STATE["status"]}})
    if p == "/nodes":
        return httpx.Response(200, json={"data": [{"node": "enzo", "status": "online"}, {"node": "enzo2", "status": "online"}, {"node": "off", "status": "offline"}]})
    if p.endswith("/migrate") and request.method == "GET":
        return httpx.Response(200 if STATE["preflight"] is not None else 501, json={"data": STATE["preflight"]})
    return httpx.Response(200, json={"data": UPID})


@pytest.fixture
def api(client):
    CALLS.clear(); FAIL.clear(); STATE.update(status="stopped", preflight=RAW)
    app.dependency_overrides[get_client_factory] = lambda: (
        lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler)))
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    cid = client.post("/api/connections", json=BODY).json()["id"]
    yield client, cid
    app.dependency_overrides.clear()


def u(cid, gtype="qemu", vmid=115):
    return f"/api/connections/{cid}/guests/enzo/{gtype}/{vmid}/migrate"


def posts():
    return [x for x in CALLS if x[0] == "POST"]


def test_local_cdroms_block_but_not_cloudinit():
    disks = [{"volid": "local:iso/x.iso", "cdrom": 1}, {"volid": "local-lvm:vm-115-cloudinit", "cdrom": 1}, {"volid": "local-lvm:vm-115-disk-0"}]
    p = shape_preflight({"allowed_nodes": ["enzo2"], "local_disks": disks}, "enzo", ["enzo2"])
    assert p["local_cdroms"] == ["local:iso/x.iso"]


def test_lxc_local_mounts_and_devices():
    cfg = {"rootfs": "local-lvm:subvol", "mp0": "/srv/data,mp=/data", "mp1": "/mnt/nfs,mp=/nfs,shared=1", "mp2": "local-lvm:vm-105-disk-1,mp=/x",
           "mp3": "volume=/srv/x,mp=/y", "dev0": "/dev/ttyUSB0", "net0": "name=eth0"}
    assert lxc_local(cfg) == {"bind_mounts": ["mp0", "mp3"], "devices": ["dev0"]}
    assert lxc_local(None) == {"bind_mounts": [], "devices": []}


def test_preflight_route_reads_the_container_config(api, monkeypatch):
    c, cid = api
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith("/lxc/105/config"):
            return httpx.Response(200, json={"data": {"mp0": "/srv,mp=/srv"}})
        return _handler(request)

    app.dependency_overrides[get_client_factory] = lambda: (lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(handler)))
    assert c.get(u(cid, "lxc", 105)).json()["bind_mounts"] == ["mp0"]
    seen.clear()
    assert c.get(u(cid)).json()["bind_mounts"] == [] and not [p for p in seen if p.endswith("/config")]


def test_requires_auth(client):
    assert client.get(u(1)).status_code == 401
    assert client.post(u(1), json={"target_node": "enzo2"}).status_code == 401


def test_preflight_route(api):
    c, cid = api
    r = c.get(u(cid)).json()
    assert r["allowed_nodes"] == ["enzo2"] and r["preflight"] is True


def test_preflight_route_falls_back_when_proxmox_has_no_preflight(api):
    c, cid = api
    STATE["preflight"] = None
    r = c.get(u(cid)).json()
    assert r["preflight"] is False and r["allowed_nodes"] == ["enzo2"]          # le nœud hors ligne est exclu


def test_offline_migration_of_stopped_vm(api):
    c, cid = api
    r = c.post(u(cid), json={"target_node": "enzo2"})
    assert r.status_code == 202 and r.json() == {"upid": UPID, "node": "enzo", "target_node": "enzo2"}
    assert posts() == [("POST", "/nodes/enzo/qemu/115/migrate", {"target": "enzo2"})]


def test_same_node_refused_without_any_call(api):
    c, cid = api
    assert c.post(u(cid), json={"target_node": "enzo"}).status_code == 422 and CALLS == []


def test_running_machine_needs_confirmation(api):
    c, cid = api
    STATE["status"] = "running"
    r = c.post(u(cid), json={"target_node": "enzo2", "online": True})
    assert r.status_code == 400 and posts() == []
    assert c.post(u(cid), json={"target_node": "enzo2"}, ).status_code == 400 and posts() == []


def test_running_vm_must_migrate_online(api):
    c, cid = api
    STATE["status"] = "running"
    assert c.post(u(cid), json={"target_node": "enzo2", "confirm": True}).status_code == 422 and posts() == []
    r = c.post(u(cid), json={"target_node": "enzo2", "confirm": True, "online": True, "with_local_disks": True, "target_storage": "local-lvm"})
    assert r.status_code == 202
    assert posts()[0][2] == {"target": "enzo2", "online": "1", "with-local-disks": "1", "targetstorage": "local-lvm"}


def test_running_lxc_restarts(api):
    c, cid = api
    STATE["status"] = "running"
    r = c.post(u(cid, "lxc", 105), json={"target_node": "enzo2", "confirm": True})
    assert r.status_code == 202 and posts()[0][2] == {"target": "enzo2", "restart": "1"}


def test_vm_only_options_refused_for_lxc(api):
    c, cid = api
    assert c.post(u(cid, "lxc", 105), json={"target_node": "enzo2", "target_storage": "local-lvm"}).status_code == 422
    assert c.post(u(cid, "lxc", 105), json={"target_node": "enzo2", "with_local_disks": True}).status_code == 422 and posts() == []


def test_offline_options_not_sent_for_stopped_machine(api):
    c, cid = api
    c.post(u(cid), json={"target_node": "enzo2", "online": True, "with_local_disks": True})
    assert posts()[0][2] == {"target": "enzo2"}                  # arrêtée : ni online ni with-local-disks


def test_audit_trail_without_secrets(api):
    c, cid = api
    c.post(u(cid), json={"target_node": "enzo"})                 # refusé
    c.post(u(cid), json={"target_node": "enzo2"})
    FAIL["code"] = 403
    assert c.post(u(cid), json={"target_node": "enzo2"}).status_code == 502
    log = c.get("/api/audit").json()[::-1]
    assert [(e["action"], e["status"]) for e in log] == [("migrate", "error"), ("migrate", "started"), ("migrate", "error")]
    assert "-> enzo2" in log[1]["detail"] and log[1]["upid"] == UPID and SECRET not in c.get("/api/audit").text


# Forme réelle des conteneurs (`PVE/API2/LXC.pm`) : tirets ; raisons HA des VM et des conteneurs (`PVE/API2/Qemu.pm`).
LXC_RAW = {"running": 1, "allowed-nodes": ["enzo3"],
           "not-allowed-nodes": {"enzo2": {"blocking-ha-resources": [{"sid": "ct:200", "cause": "node-affinity"}]}}}


def test_container_preflight_uses_the_hyphenated_keys():
    p = shape_preflight(LXC_RAW, "enzo", ["enzo", "enzo2", "enzo3"])
    assert p["preflight"] is True and p["running"] is True and p["allowed_nodes"] == ["enzo3"]
    assert p["not_allowed"] == [{"node": "enzo2", "reasons": ["la HA bloque ce nœud (ct:200, règle d'affinité de nœud)"]}]


# Réponse réelle de `GET /nodes/pve/qemu/102/migrate` (Enzo, 2026-12-28) : une règle HA d'affinité de nœud bloque les deux autres nœuds.
HA_BLOCK = [{"cause": "node-affinity", "sid": "vm:102"}]
REAL_HA_RAW = {"allowed_nodes": [], "dependent-ha-resources": [], "has-dbus-vmstate": 1, "local_disks": [], "local_resources": [],
               "mapped-resource-info": {}, "mapped-resources": [], "running": 1,
               "not_allowed_nodes": {"pve-witness": {"blocking-ha-resources": HA_BLOCK}, "pve2": {"blocking-ha-resources": HA_BLOCK}}}


def test_real_ha_node_affinity_refusal_keeps_the_reason_for_each_node():
    p = shape_preflight(REAL_HA_RAW, "pve", ["pve", "pve2", "pve-witness"])
    why = ["la HA bloque ce nœud (vm:102, règle d'affinité de nœud)"]
    assert p["preflight"] is True and p["running"] is True and p["allowed_nodes"] == []
    assert p["not_allowed"] == [{"node": "pve-witness", "reasons": why}, {"node": "pve2", "reasons": why}]


def test_blockers_are_explained_not_shown_as_raw_keys():
    raw = {"allowed_nodes": [], "not_allowed_nodes": {"enzo2": {
        "blocking-ha-resources": [{"sid": "vm:101", "cause": "resource-affinity"}],
        "unavailable-resources": ["hostpci0"], "guest-identity-unsupported": "x"}}}
    reasons = shape_preflight(raw, "enzo", ["enzo", "enzo2"])["not_allowed"][0]["reasons"]
    assert reasons == ["ressources locales non transférables", "la HA bloque ce nœud (vm:101, règle d'affinité entre ressources)",
                       "identité de la machine non prise en charge par ce nœud"]
