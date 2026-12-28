"""Page « Mises à jour » : liste par nœud, redémarrage conseillé, garde-fous de la mise à jour (session root@pam, machines arrêtées, audit)."""
from urllib.parse import parse_qs

import httpx
import pytest
from starlette.websockets import WebSocketDisconnect

from app.adminsession import sessions as admin_sessions
from app.config import get_settings
from app.deps import get_client_factory
from app.main import app
from app.proxmox import ProxmoxClient
from app.upgradespec import blockers, reboot_advised

from test_console import ORIGIN, Upstream

PWD = "un-mot-de-passe-solide"
ROOTPWD = "mot-de-passe-root-tres-secret"
SECRET = "s3cr3t-value-xyz"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": SECRET}
TICKET = "PVE:root@pam:66AABBCC::signature+de/ticket=="
CSRF = "66AABBCC:abcdefgh"
TERM = "PVEVNC:6AEE5C1A::TiCk3t/Secr3t+Value=="
CALLS: list[tuple[str, str, str, str]] = []
STATE: dict = {}


def _handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path.removeprefix("/api2/json")
    who = "ticket" if "PVEAuthCookie" in request.headers.get("cookie", "") else "token" if "authorization" in request.headers else "anonymous"
    CALLS.append((request.method, path, request.content.decode(), who))

    def ok(data):
        return httpx.Response(200, json={"data": data})

    if path in STATE.get("fail", {}):
        return httpx.Response(STATE["fail"][path], json={"data": None, "message": SECRET})
    if request.method == "POST":
        if path == "/access/ticket":
            user = parse_qs(request.content.decode())["username"][0]
            return ok({"ticket": TICKET, "CSRFPreventionToken": CSRF, "username": user})
        if path == "/nodes/enzo/termproxy" and request.content == b"cmd=upgrade" and who == "ticket":
            return ok({"port": "5900", "ticket": TERM, "user": STATE.get("term_user", "root@pam")})
        return httpx.Response(400, json={"data": None})
    if path == "/access/permissions":
        return ok({})
    if path == "/cluster/status":
        return ok([{"type": "node", "name": "enzo", "online": 1}, {"type": "node", "name": "enzo2", "online": 0}])
    if path == "/nodes/enzo/qemu":
        return ok(STATE.get("qemu", [{"vmid": 100, "name": "web", "status": "stopped"}, {"vmid": 900, "template": 1, "status": "stopped"}]))
    if path == "/nodes/enzo/lxc":
        return ok(STATE.get("lxc", [{"vmid": "116", "name": "ct", "status": "stopped"}]))
    if path == "/cluster/resources":
        return ok(STATE.get("resources", []))
    if path == "/nodes/enzo/apt/update":
        return ok([{"Package": "pve-manager", "OldVersion": "9.1.9", "Version": "9.2.1", "Title": "PVE", "Origin": "Proxmox"}])
    if path == "/nodes/enzo/apt/versions":
        return ok([{"Package": "proxmox-ve", "RunningKernel": "6.17.2-1-pve", "CurrentState": "Installed"},
                   {"Package": "proxmox-kernel-6.17.4-1-pve-signed", "CurrentState": "Installed"}])
    return httpx.Response(404, json={"data": None})


@pytest.fixture
def api(client):
    CALLS.clear()
    STATE.clear()
    admin_sessions.clear()
    app.dependency_overrides[get_client_factory] = lambda: (lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler)))
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    cid = client.post("/api/connections", json=BODY).json()["id"]
    yield client, cid
    admin_sessions.clear()
    app.dependency_overrides.clear()


def _root(c, cid, user="root@pam"):
    assert c.post(f"/api/connections/{cid}/admin-session/ticket", json={"username": user, "password": ROOTPWD}).status_code == 201


def _check(c, cid, node="enzo"):
    return c.get(f"/api/connections/{cid}/nodes/{node}/upgrade")


def _up(c, cid, node="enzo", **body):
    return c.post(f"/api/connections/{cid}/nodes/{node}/upgrade", json={"confirm": True, "type_name": node, **body})


def _termproxy_calls():
    return [c for c in CALLS if c[1].endswith("/termproxy")]


def test_list_per_node_with_offline_node_and_reboot(api):
    c, cid = api
    enzo, enzo2 = c.get(f"/api/connections/{cid}/updates").json()
    assert enzo["state"] == "ok" and enzo["reboot_advised"] is True
    assert enzo["packages"] == [{"package": "pve-manager", "from": "9.1.9", "to": "9.2.1", "title": "PVE", "origin": "Proxmox"}]
    assert enzo2 == {"node": "enzo2", "online": False, "state": "offline", "packages": [], "reboot_advised": None}
    assert not [x for x in CALLS if x[0] != "GET"]


def test_list_says_forbidden_instead_of_up_to_date(api):
    c, cid = api
    STATE["fail"] = {"/nodes/enzo/apt/update": 403}
    r = c.get(f"/api/connections/{cid}/updates")
    assert r.json()[0]["state"] == "forbidden" and r.json()[0]["packages"] == [] and SECRET not in r.text


def test_upgrade_starts_the_proxmox_upgrade_terminal_with_the_root_ticket(api):
    c, cid = api
    _root(c, cid)
    r = _up(c, cid)
    assert r.status_code == 200 and r.json()["session"] and TERM not in r.text and TICKET not in r.text
    assert _termproxy_calls() == [("POST", "/nodes/enzo/termproxy", "cmd=upgrade", "ticket")]
    assert {x[3] for x in CALLS if x[1] in ("/nodes/enzo/qemu", "/nodes/enzo/lxc")} == {"ticket"}     # vérifié avec la vue complète de root
    entry = c.get("/api/audit").json()[0]
    assert (entry["action"], entry["status"], entry["target"]) == ("node-upgrade", "started", "node/enzo")
    text = c.get("/api/audit").text
    assert all(s not in text for s in (ROOTPWD, TICKET, TERM, CSRF))


@pytest.mark.parametrize("key,row", [("qemu", {"vmid": 101, "status": "running"}), ("lxc", {"vmid": "102", "status": "running"}),
                                     ("qemu", {"vmid": 103, "status": "paused"}), ("lxc", {"vmid": 104})])
def test_refused_while_a_guest_is_not_stopped(api, key, row):
    c, cid = api
    _root(c, cid)
    STATE[key] = [row]
    r = _up(c, cid)
    assert r.status_code == 409 and not _termproxy_calls()
    assert str(int(row["vmid"])) in c.get("/api/audit").json()[0]["detail"]
    dry = _check(c, cid).json()
    assert [g["vmid"] for g in dry["blockers"]] == [int(row["vmid"])] and dry["root_session"] is True


@pytest.mark.parametrize("path", ["/nodes/enzo/qemu", "/nodes/enzo/lxc", "/cluster/status"])
def test_refused_when_the_node_cannot_be_read(api, path):
    c, cid = api
    _root(c, cid)
    STATE["fail"] = {path: 500}
    assert _up(c, cid).status_code >= 400 and not _termproxy_calls()


def test_refused_when_the_guest_list_is_not_a_list(api):
    c, cid = api
    _root(c, cid)
    STATE["qemu"] = {"data": "?"}
    assert _up(c, cid).status_code == 502 and not _termproxy_calls()


def test_refused_without_root_password_session(api):
    c, cid = api
    assert _up(c, cid).status_code == 403
    _root(c, cid, "admin@pve")                                    # un autre compte, même par mot de passe
    assert _up(c, cid).status_code == 403
    token = {"user": "root@pam", "token_id": "maj", "secret": "12345678-1234-1234-1234-123456789012"}
    assert c.post(f"/api/connections/{cid}/admin-session", json=token).status_code == 201
    assert _up(c, cid).status_code == 403                         # un jeton de root@pam ne suffit pas
    assert not _termproxy_calls()
    dry = _check(c, cid)
    assert dry.status_code == 200 and dry.json()["root_session"] is False


@pytest.mark.parametrize("body", [{"confirm": False}, {"type_name": "enzo2"}, {"type_name": None}])
def test_refused_without_confirmation_and_exact_name(api, body):
    c, cid = api
    _root(c, cid)
    CALLS.clear()
    assert _up(c, cid, **body).status_code == 400 and not CALLS


def test_refused_on_offline_or_unknown_node(api):
    c, cid = api
    _root(c, cid)
    for node in ("enzo2", "ailleurs"):
        assert _up(c, cid, node).status_code == 409
    assert not _termproxy_calls()


def test_refused_if_proxmox_opens_the_terminal_for_someone_else(api):
    c, cid = api
    _root(c, cid)
    STATE["term_user"] = "root@pam!kaji"
    assert _up(c, cid).status_code == 502


def test_check_marks_protected_guests(api, monkeypatch):
    c, cid = api
    monkeypatch.setattr(get_settings(), "kaji_protected_vmids", "116")
    STATE["lxc"] = [{"vmid": "116", "name": "kaji", "status": "running"}, {"vmid": "102", "name": "a", "status": "running"}]
    assert {g["vmid"]: g["protected"] for g in _check(c, cid).json()["blockers"]} == {102: False, 116: True}


def test_check_says_which_guests_ha_manages(api):
    c, cid = api
    STATE["lxc"] = [{"vmid": "102", "status": "running"}, {"vmid": "104", "status": "running"}]
    STATE["resources"] = [{"type": "lxc", "vmid": 102, "hastate": "started"}, {"type": "lxc", "vmid": 104}]
    assert {g["vmid"]: g["ha"] for g in _check(c, cid).json()["blockers"]} == {102: True, 104: False}


@pytest.mark.parametrize("broken", [{"fail": {"/cluster/resources": 403}}, {"resources": {"data": "?"}}])
def test_check_never_claims_no_ha_without_proof(api, broken):
    c, cid = api
    STATE["lxc"] = [{"vmid": "102", "status": "running"}]
    STATE.update(broken)
    r = _check(c, cid)
    assert r.status_code == 200 and [g["ha"] for g in r.json()["blockers"]] == [None] and SECRET not in r.text


def test_check_writes_nothing_and_no_audit(api):
    c, cid = api
    assert _check(c, cid).status_code == 200
    assert not [x for x in CALLS if x[0] != "GET"]
    assert not [e for e in c.get("/api/audit").json() if e["action"] == "node-upgrade"]


def test_viewer_and_operator_cannot_upgrade(api):
    c, cid = api
    for role in ("viewer", "operator"):
        c.post("/api/kaji-users", json={"username": role, "password": PWD, "role": role})
    for role in ("viewer", "operator"):
        c.post("/api/auth/logout")
        assert c.post("/api/auth/login", json={"username": role, "password": PWD}).status_code == 200
        assert _up(c, cid).status_code == 403
        c.post("/api/auth/logout")
        c.post("/api/auth/login", json={"username": "admin", "password": PWD})
    assert not _termproxy_calls()


def test_websocket_relays_with_the_ticket_and_closes_once_the_session_is_gone(api):
    c, cid = api
    up = Upstream()
    up.kind = "term"
    seen: list[dict] = []

    class Local(ProxmoxClient):
        def ws_target(self, path, /, **params):
            _, headers, _ = super().ws_target(path, **params)
            seen.append(headers)
            return f"ws://127.0.0.1:{up.port}/api2/json{path}", headers, None

    app.dependency_overrides[get_client_factory] = lambda: (lambda **kw: Local(**kw, transport=httpx.MockTransport(_handler)))
    try:
        _root(c, cid)
        sid = _up(c, cid).json()["session"]
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect(f"/api/console/{sid}", headers=ORIGIN) as ws:
                ws.receive_bytes()                                # le faux serveur n'attend pas cet utilisateur : il ferme
        assert list(seen[0]) == ["Cookie"] and seen[0]["Cookie"].startswith("PVEAuthCookie=")
        assert up.received[0] == f"root@pam:{TERM}\n"
        sid = _up(c, cid).json()["session"]
        admin_sessions.clear()
        seen.clear()
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect(f"/api/console/{sid}", headers=ORIGIN) as ws:
                ws.receive_bytes()
        assert not seen                                           # sans la session root, aucun relais
    finally:
        up.stop()


def test_blockers_and_reboot_rules():
    assert blockers([], []) == [] and blockers(None, []) is None and blockers([1], []) is None and blockers([{"status": "running"}], []) is None
    k = {"Package": "proxmox-kernel-6.17.2-1-pve-signed", "CurrentState": "Installed"}
    run = {"Package": "proxmox-ve", "RunningKernel": "6.17.2-1-pve"}
    assert reboot_advised([run, k]) is False
    assert reboot_advised([run, k, {"Package": "proxmox-kernel-6.17.10-1-pve", "CurrentState": "Installed"}]) is True      # 10 > 2 : nombres, pas texte
    assert reboot_advised([run, k, {"Package": "proxmox-kernel-6.99.0-1-pve", "CurrentState": "ConfigFiles"}]) is False
    assert reboot_advised([run]) is None and reboot_advised([k]) is None and reboot_advised(None) is None
