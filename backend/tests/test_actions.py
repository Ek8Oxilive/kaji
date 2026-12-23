import httpx
import pytest

from app.deps import get_client_factory
from app.main import app
from app.proxmox import ProxmoxClient

PWD = "un-mot-de-passe-solide"
SECRET = "s3cr3t-value-xyz"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": SECRET}
UPID = "UPID:enzo:0001A2B3:00C4D5E6:67890ABC:vzstart:105:kaji@pve!kaji:"
CALLS = []
FAIL = {}
EXIT = {"v": "OK"}
CFG = {"template": False, "unreadable": False}
CUR = {"state": {"status": "stopped", "qmpstatus": "stopped"}, "unreadable": False}


def _handler(request: httpx.Request) -> httpx.Response:
    CALLS.append((request.method, request.url.path))
    if FAIL.get("code"):
        return httpx.Response(FAIL["code"], json={"data": None})
    path = request.url.path
    if request.method == "GET" and path.endswith("/status/current"):
        if CUR["unreadable"]:
            return httpx.Response(500, json={"data": None})
        return httpx.Response(200, json={"data": CUR["state"]})
    if request.method == "GET" and path.endswith("/config"):
        if CFG["unreadable"]:
            return httpx.Response(500, json={"data": None})
        return httpx.Response(200, json={"data": {"template": 1, "hostname": "lab"} if CFG["template"] else {"hostname": "lab"}})
    if request.method == "POST" and "/status/" in path:
        return httpx.Response(200, json={"data": UPID})
    if path.endswith("/status"):
        return httpx.Response(200, json={"data": {"status": "stopped", "exitstatus": EXIT["v"], "type": "vzstart",
                                                  "id": "105", "user": "kaji@pve!kaji", "starttime": 1}})
    if path.endswith("/log"):
        return httpx.Response(200, json={"data": [{"n": 1, "t": "starting"}, {"n": 2, "t": "TASK OK"}]})
    return httpx.Response(404, json={"data": None})


@pytest.fixture
def api(client):
    CALLS.clear()
    FAIL.clear()
    EXIT["v"] = "OK"
    CFG.update(template=False, unreadable=False)
    CUR.update(state={"status": "stopped", "qmpstatus": "stopped"}, unreadable=False)
    app.dependency_overrides[get_client_factory] = lambda: (
        lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler))
    )
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    cid = client.post("/api/connections", json=BODY).json()["id"]
    yield client, cid
    app.dependency_overrides.clear()


def url(cid, action, node="enzo", gtype="lxc", vmid=105):
    return f"/api/connections/{cid}/guests/{node}/{gtype}/{vmid}/{action}"


def test_requires_auth(client):
    assert client.post("/api/connections/1/guests/enzo/lxc/105/start").status_code == 401
    assert client.get("/api/audit").status_code == 401


@pytest.mark.parametrize("action", ["shutdown", "reboot"])
def test_safe_actions_call_proxmox_and_return_upid(api, action):
    c, cid = api
    r = c.post(url(cid, action))
    assert r.status_code == 202 and r.json()["upid"] == UPID
    assert CALLS == [("POST", f"/api2/json/nodes/enzo/lxc/105/status/{action}")]


def test_start_reads_the_config_first_then_starts(api):
    c, cid = api
    r = c.post(url(cid, "start"))
    assert r.status_code == 202 and r.json()["upid"] == UPID
    assert CALLS == [("GET", "/api2/json/nodes/enzo/lxc/105/status/current"), ("GET", "/api2/json/nodes/enzo/lxc/105/config"),
                     ("POST", "/api2/json/nodes/enzo/lxc/105/status/start")]


@pytest.mark.parametrize("gtype", ["qemu", "lxc"])
def test_start_refuses_a_template_with_409_and_writes_nothing(api, gtype):
    """Essai réel (#204) : Kaji acceptait (202) puis Proxmox échouait « you can't start a vm if it's a template »."""
    c, cid = api
    CFG["template"] = True
    r = c.post(url(cid, "start", gtype=gtype))
    assert r.status_code == 409 and "modèle" in r.json()["detail"]
    assert "POST" not in [m for m, _ in CALLS]                                       # aucune écriture
    row = c.get("/api/audit").json()[0]
    assert (row["action"], row["status"], row["detail"]) == ("start", "error", "machine modèle")


def test_start_is_not_blocked_when_the_config_cannot_be_read(api):
    """Config illisible : on ne bloque pas un démarrage légitime, Proxmox tranche."""
    c, cid = api
    CFG["unreadable"] = True
    r = c.post(url(cid, "start"))
    assert r.status_code == 202 and CALLS[-1] == ("POST", "/api2/json/nodes/enzo/lxc/105/status/start")


@pytest.mark.parametrize("gtype", ["qemu", "lxc"])
def test_start_refuses_a_running_machine_with_409_and_writes_nothing(api, gtype):
    """Essai réel (#291) : démarrer une VM déjà en marche donnait 202 puis une tâche en échec « already running »."""
    c, cid = api
    CUR["state"] = {"status": "running", "qmpstatus": "running"}
    r = c.post(url(cid, "start", gtype=gtype))
    assert r.status_code == 409 and r.json()["detail"] == "La machine est déjà en marche"
    assert "POST" not in [m for m, _ in CALLS]
    row = c.get("/api/audit").json()[0]
    assert (row["action"], row["status"], row["detail"]) == ("start", "error", "machine déjà en marche")


@pytest.mark.parametrize("qmp", ["paused", "suspended"])
def test_start_refuses_a_paused_vm_and_says_to_resume_it(api, qmp):
    c, cid = api
    CUR["state"] = {"status": "running", "qmpstatus": qmp}
    r = c.post(url(cid, "start", gtype="qemu"))
    assert r.status_code == 409 and "reprends-la" in r.json()["detail"] and "POST" not in [m for m, _ in CALLS]
    assert c.get("/api/audit").json()[0]["detail"] == "machine en pause"


@pytest.mark.parametrize("state", [{"status": "stopped"}, {"status": "stopped", "lock": "suspended"}, {}, {"status": "unknown"}])
def test_start_goes_through_when_not_running(api, state):
    """Arrêtée, hibernée (verrou `suspended`), état vide ou inconnu : le démarrage n'est pas bloqué."""
    c, cid = api
    CUR["state"] = state
    assert c.post(url(cid, "start", gtype="qemu")).status_code == 202 and CALLS[-1][0] == "POST"


@pytest.mark.parametrize("data", [None, ["running"], "running"])
def test_start_is_not_blocked_when_the_state_is_not_a_dict(api, data):
    c, cid = api
    CUR["state"] = data
    assert c.post(url(cid, "start")).status_code == 202 and CALLS[-1][0] == "POST"


def test_start_is_not_blocked_when_the_state_cannot_be_read(api):
    """État illisible (erreur Proxmox) : Proxmox tranche, on ne bloque pas un démarrage légitime."""
    c, cid = api
    CUR["unreadable"] = True
    assert c.post(url(cid, "start")).status_code == 202 and CALLS[-1][0] == "POST"


def test_other_actions_never_read_the_state_for_start_refusal(api):
    """Arrêter, éteindre, redémarrer une machine en marche reste permis : seul `start` relit l'état."""
    c, cid = api
    CUR["state"] = {"status": "running", "qmpstatus": "running"}
    for action, body in (("stop", {"confirm": True}), ("shutdown", {}), ("reboot", {})):
        assert c.post(url(cid, action), json=body).status_code == 202
    assert all(not p.endswith("/status/current") for _, p in CALLS)


def test_other_actions_never_read_the_config_nor_refuse_a_template(api):
    c, cid = api
    CFG["template"] = True
    assert c.post(url(cid, "shutdown")).status_code == 202
    assert [m for m, _ in CALLS] == ["POST"]


def test_stop_requires_confirmation(api):
    c, cid = api
    r = c.post(url(cid, "stop"))
    assert r.status_code == 400 and CALLS == []
    r = c.post(url(cid, "stop"), json={"confirm": False})
    assert r.status_code == 400 and CALLS == []
    r = c.post(url(cid, "stop"), json={"confirm": True})
    assert r.status_code == 202 and CALLS == [("POST", "/api2/json/nodes/enzo/lxc/105/status/stop")]


@pytest.mark.parametrize("kw", [
    {"action": "delete"}, {"action": "start", "gtype": "ct"}, {"action": "start", "vmid": 5},
    {"action": "start", "node": "a;b"}, {"action": "start", "node": "-x"},
])
def test_invalid_targets_rejected_without_calling_proxmox(api, kw):
    c, cid = api
    assert c.post(url(cid, **kw)).status_code == 422
    assert CALLS == []


def test_unknown_connection(api):
    assert api[0].post(url(999, "start")).status_code == 404


def test_proxmox_refusal_is_reported_and_audited(api):
    c, cid = api
    FAIL["code"] = 403
    r = c.post(url(cid, "start"))
    assert r.status_code == 502 and "Droits insuffisants" in r.json()["detail"]
    entry = c.get("/api/audit").json()[0]
    assert entry["status"] == "error" and entry["action"] == "start" and entry["upid"] is None


def test_audit_records_success_confirm_missing_and_never_secrets(api):
    c, cid = api
    c.post(url(cid, "start"))
    c.post(url(cid, "stop"))                              # refusé : pas de confirmation
    c.post(url(cid, "stop"), json={"confirm": True})
    log = c.get("/api/audit").json()
    assert [(e["action"], e["status"]) for e in log] == [("stop", "started"), ("stop", "error"), ("start", "started")]
    assert log[0]["user"] == "admin" and log[0]["target"] == "lxc/105@enzo" and log[0]["upid"] == UPID
    assert SECRET not in c.get("/api/audit").text


def test_task_status_and_log(api):
    c, cid = api
    r = c.get(f"/api/connections/{cid}/tasks/enzo/{UPID}").json()
    assert r["ok"] is True and r["exitstatus"] == "OK" and r["status"] == "stopped"
    log = c.get(f"/api/connections/{cid}/tasks/enzo/{UPID}/log").json()
    assert log[-1]["t"] == "TASK OK"


@pytest.mark.parametrize("bad", ["UPID:x", "pas-un-upid", "UPID:enzo:1:2:3:t:i:u/..:"])
def test_invalid_upid_rejected(api, bad):
    c, cid = api
    assert c.get(f"/api/connections/{cid}/tasks/enzo/{bad}").status_code in (404, 422)
    assert CALLS == []


@pytest.mark.parametrize("status,ok,warnings", [("OK", True, False), ("WARNINGS: 1", True, True), ("WARNINGS: 12", True, True),
                                                ("command 'x' failed: exit code 1", False, False), ("ERROR", False, False)])
def test_task_exit_status_ok_and_warnings(api, status, ok, warnings):
    c, cid = api
    EXIT["v"] = status
    r = c.get(f"/api/connections/{cid}/tasks/enzo/{UPID}").json()
    assert (r["ok"], r["warnings"]) == (ok, warnings) and r["exitstatus"] == status


@pytest.mark.parametrize("failure", [False, True])
def test_action_retransmission(api, failure):
    from uuid import uuid4

    c, cid = api
    body = {"request_id": uuid4().hex}
    if failure:
        FAIL["code"] = 500
    first = c.post(url(cid, "reboot"), json=body)
    assert first.status_code == (502 if failure else 202)
    FAIL.clear()
    assert c.post(url(cid, "reboot"), json=body).status_code == 409
    assert len(CALLS) == 1
    assert c.get("/api/audit").json()[0]["detail"] == "requête répétée ou limite atteinte"
    assert c.post(url(cid, "reboot"), json={"request_id": uuid4().hex}).status_code == 202
    assert len(CALLS) == 2


def test_bad_action_id_never_reflected(api):
    c, cid = api
    value = "invalid-request-marker"
    response = c.post(url(cid, "shutdown"), json={"request_id": value})
    assert response.status_code == 422 and not CALLS
    assert value not in response.text and value not in c.get("/api/audit").text
