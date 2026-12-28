"""Adresses de secours (#668), côté API : qui peut en ajouter, vers quoi le jeton part, ce qui les retire, et ce qui bascule (faux cluster)."""
from datetime import datetime, timedelta, timezone

import anyio
import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app import failover, tlspin
from app.db import get_engine
from app import tokenkey
from app.config import get_settings
from app.deps import get_base_client_factory, service_factory
from app.main import app
from app.models import AuditLog, Connection, ConnectionAddress, ServiceToken, UserToken
from app.proxmox import ProxmoxClient
from app.routers import connection_addresses
from app.routers.connections import _params
from tests.test_tls_pin import der, make_cert, pem

PWD = "un-mot-de-passe-solide"
SECRET = "s3cr3t-token-value"
BODY = {"name": "lab", "host": "10.0.0.1", "user": "kaji@pve", "token_id": "kaji", "token_secret": SECRET}
CERTS = {name: make_cert(name)[0] for name in ("pve", "pve2", "pve-witness", "intrus", "autorite")}
FP = {n: tlspin.fingerprint_of_der(der(c)) for n, c in CERTS.items()}
AT = {"10.0.0.2": "pve2", "10.0.0.3": "pve-witness", "10.0.0.66": "intrus", "10.0.0.77": "autorite"}      # ce que présente chaque adresse
DOWN: set[str] = set()
CALLS: list[tuple[str, str, str, str]] = []                                                              # (méthode, hôte, chemin, identité)


def _handler(r: httpx.Request) -> httpx.Response:
    host, path = r.url.host, r.url.path.removeprefix("/api2/json")
    if host in DOWN:
        raise httpx.ConnectError("injoignable", request=r)
    CALLS.append((r.method, host, path, r.headers.get("authorization", "") + r.headers.get("cookie", "")))
    data: object = {"version": "9.1"}
    if path == "/nodes":
        data = [{"node": n, "status": "online"} for n in ("pve", "pve2", "pve-witness")]
    elif path.endswith("/certificates/info"):
        node = path.split("/")[2]
        data = [{"filename": "pve-root-ca.pem", "fingerprint": FP["autorite"]}, {"filename": "pve-ssl.pem", "fingerprint": FP[node]}]
    elif path == "/cluster/status":
        data = [{"type": "cluster", "name": "c"}] + [{"type": "node", "name": n, "ip": f"10.0.0.{i}", "online": 1} for i, n in enumerate(("pve", "pve2", "pve-witness"), 1)]
    elif path == "/access/ticket":
        data = {"ticket": "PVE:root@pam:" + "a" * 40, "CSRFPreventionToken": "b" * 20}
    elif path == "/access/permissions":
        data = {"/": {"Sys.Audit": 1}}
    return httpx.Response(200, json={"data": data})


@pytest.fixture
def api(client, monkeypatch):
    DOWN.clear()
    CALLS.clear()
    failover.reset()

    def fetch(host, port):
        if host in DOWN or host not in AT:
            raise OSError("injoignable")
        return der(CERTS[AT[host]])

    monkeypatch.setattr(connection_addresses, "fetch_der", fetch)
    monkeypatch.setattr(get_settings(), "kaji_token_key", "cle-separee-des-jetons-personnels-0123456789abcdef")
    monkeypatch.setattr(get_settings(), "kaji_token_key_file", "")
    app.dependency_overrides[get_base_client_factory] = lambda: (lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler)))
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    cid = client.post("/api/connections", json=BODY).json()["id"]
    yield client, cid
    app.dependency_overrides.clear()
    failover.reset()


def url(cid, suffix=""):
    return f"/api/connections/{cid}/addresses{suffix}"


def add(c, cid, host="10.0.0.2", **over):
    return c.post(url(cid), json={"host": host, "fingerprint": FP.get(AT.get(host, "pve2")), "confirm": True, **over})


def audit_rows(action):
    with Session(get_engine()) as s:
        return [(r.status, r.detail, r.username) for r in s.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id))]


def stored():
    with Session(get_engine()) as s:
        return [(a.host, a.node) for a in s.scalars(select(ConnectionAddress).order_by(ConnectionAddress.id))]


def test_check_shows_the_node_and_sends_no_token_to_the_address(api):
    c, cid = api
    r = c.post(url(cid, "/check"), json={"host": "10.0.0.2"}).json()
    assert r["reachable"] and r["node"] == "pve2" and r["fingerprint"] == FP["pve2"]
    assert stored() == [] and all(h == "10.0.0.1" for _, h, _, _ in CALLS)
    assert c.post(url(cid, "/check"), json={"host": "10.0.0.66"}).json()["node"] is None
    assert c.post(url(cid, "/check"), json={"host": "10.0.0.99"}).json() == {"reachable": False, "node": None}


def test_add_pins_the_certificate_and_audits(api):
    c, cid = api
    r = add(c, cid)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["primary"]["current"] and body["addresses"][0] == {"id": body["addresses"][0]["id"], "host": "10.0.0.2", "port": 8006, "node": "pve2",
                                                                   "fingerprint": FP["pve2"], "current": False, "problem": None}
    assert SECRET not in r.text and "BEGIN CERT" not in r.text
    assert audit_rows("connection-address-add")[-1][0] == "started" and FP["pve2"] in audit_rows("connection-address-add")[-1][1]
    add(c, cid)                                                     # une seconde fois : mise à jour de l'épingle, pas de doublon
    assert stored() == [("10.0.0.2", "pve2")]


@pytest.mark.parametrize("host,over,code", [
    ("10.0.0.2", {"confirm": False}, 400),
    ("10.0.0.2", {"fingerprint": FP["pve-witness"]}, 409),          # le certificat n'est plus celui qui a été vu
    ("10.0.0.66", {}, 409),                                         # certificat d'aucun nœud : le jeton n'irait pas là
    ("10.0.0.77", {}, 409),                                         # l'autorité du cluster n'est pas le certificat d'un nœud
    ("10.0.0.99", {}, 502),
    ("10.0.0.1", {}, 409),                                          # déjà l'adresse principale
])
def test_an_address_that_is_not_proven_is_refused_and_audited(api, host, over, code):
    c, cid = api
    r = add(c, cid, host, **over)
    assert r.status_code == code, r.text
    assert stored() == [] and audit_rows("connection-address-add")[-1][0] == "error"


@pytest.mark.parametrize("host", ["https://10.0.0.2", "10.0.0.2/x", "a b", "u@h", "10.0.0.2:8006/.."])
def test_invalid_host(api, host):
    c, cid = api
    assert c.post(url(cid, "/check"), json={"host": host}).status_code == 422


def test_the_number_of_addresses_is_limited(api, monkeypatch):
    c, cid = api
    monkeypatch.setattr(connection_addresses.addresses, "MAX_ADDRESSES", 1)
    assert add(c, cid).status_code == 201
    assert add(c, cid, "10.0.0.3").status_code == 409


def test_suggestions_propose_without_adding(api):
    c, cid = api
    assert c.get(url(cid, "/suggestions")).json() == [{"node": "pve2", "host": "10.0.0.2", "port": 8006}, {"node": "pve-witness", "host": "10.0.0.3", "port": 8006}]
    assert stored() == []
    add(c, cid)
    assert [s["node"] for s in c.get(url(cid, "/suggestions")).json()] == ["pve-witness"]


@pytest.mark.parametrize("role", ["viewer", "operator"])
def test_only_an_administrator_sees_or_changes_addresses(api, role):
    c, cid = api
    add(c, cid)
    c.post("/api/kaji-users", json={"username": "autre", "password": PWD, "role": role})
    c.post("/api/auth/logout")
    assert c.post("/api/auth/login", json={"username": "autre", "password": PWD}).status_code == 200
    for r in (c.get(url(cid)), c.get(url(cid, "/suggestions")), c.post(url(cid, "/check"), json={"host": "10.0.0.2"}), add(c, cid),
              c.post(url(cid, "/1/test")), c.delete(url(cid, "/1?confirm=true"))):
        assert r.status_code == 403, r.request.url
    assert "10.0.0.2" not in c.get("/api/connections").text


def test_routes_fail_over_and_keep_the_secret_out_of_the_audit(api):
    c, cid = api
    add(c, cid)
    DOWN.add("10.0.0.1")
    CALLS.clear()
    assert c.get(f"/api/connections/{cid}/nodes").status_code == 200
    assert [(m, h) for m, h, _, _ in CALLS] == [("GET", "10.0.0.2")] and SECRET in CALLS[0][3]
    view = c.get(url(cid)).json()
    assert not view["primary"]["current"] and view["primary"]["problem"] == "unreachable" and view["addresses"][0]["current"]
    rows = audit_rows("connection-failover")
    assert len(rows) == 1 and rows[0][2] == "kaji" and "10.0.0.2:8006" in rows[0][1] and SECRET not in rows[0][1]


def test_testing_the_connection_tries_only_the_primary_and_an_address_only_itself(api):
    c, cid = api
    aid = add(c, cid).json()["addresses"][0]["id"]
    DOWN.add("10.0.0.1")
    CALLS.clear()
    assert c.post(f"/api/connections/{cid}/test").json()["ok"] is False and CALLS == []
    assert c.post(url(cid, f"/{aid}/test")).json()["ok"] is True and [h for _, h, _, _ in CALLS] == ["10.0.0.2"]
    DOWN.clear()
    DOWN.add("10.0.0.2")
    CALLS.clear()
    assert c.post(url(cid, f"/{aid}/test")).json()["ok"] is False and CALLS == []           # pas de repli sur la principale


def test_a_password_session_fails_over_with_the_address_pinned(api):
    c, cid = api
    add(c, cid)
    DOWN.add("10.0.0.1")
    CALLS.clear()
    r = c.post(f"/api/connections/{cid}/admin-session/ticket", json={"username": "root@pam", "password": "mot-de-passe-pve"})
    assert r.status_code == 201, r.text
    assert [(m, h, p) for m, h, p, _ in CALLS] == [("POST", "10.0.0.2", "/access/ticket"), ("GET", "10.0.0.2", "/access/permissions")]


@pytest.mark.parametrize("change", [{"host": "10.0.0.9", "token_secret": "nouveau"}, {"port": 8007, "token_secret": "nouveau"}])
def test_changing_the_primary_drops_the_addresses(api, change):
    c, cid = api
    add(c, cid)
    assert c.patch(f"/api/connections/{cid}", json=change).status_code == 200
    assert stored() == []


def test_renaming_keeps_them_and_deleting_the_connection_removes_them(api):
    c, cid = api
    add(c, cid)
    c.patch(f"/api/connections/{cid}", json={"name": "autre"})
    assert stored()
    assert c.delete(f"/api/connections/{cid}").status_code == 204 and stored() == []


def test_a_leftover_row_is_never_used(api):
    """Un retour à une ancienne version peut laisser des lignes : elles ne servent ni à une autre adresse principale, ni à une connexion qui reprend l'identifiant."""
    c, cid = api
    add(c, cid)
    with get_engine().begin() as db:
        db.execute(text("update connections set host = '10.0.0.9'"))
    with Session(get_engine()) as s:
        assert "failover" not in _params(s.get(Connection, cid))
    with get_engine().begin() as db:
        db.execute(text("delete from connections"))
    new = c.post("/api/connections", json=BODY).json()["id"]
    assert new == cid and stored() == []


def test_remove_needs_confirmation(api):
    c, cid = api
    aid = add(c, cid).json()["addresses"][0]["id"]
    assert c.delete(url(cid, f"/{aid}")).status_code == 400 and stored()
    assert c.delete(url(cid, f"/{aid}?confirm=true")).status_code == 200 and stored() == []
    assert [r[0] for r in audit_rows("connection-address-remove")] == ["error", "started"]
    assert c.delete(url(cid, f"/{aid}?confirm=true")).status_code == 404


def test_personal_and_service_tokens_keep_working_on_a_proven_address(api):
    """Contrairement à un changement d'hôte (#451), ajouter un nœud du même cluster ne retire aucun jeton."""
    c, cid = api
    later = datetime.now(timezone.utc) + timedelta(days=1)
    with Session(get_engine()) as s:
        common = dict(conn_id=cid, expires_at=later)
        s.add(ServiceToken(pve_user="svc@pve", token_id="svc", secret_enc=tokenkey.encrypt("secret-service"), created_by="admin", **common))
        s.add(UserToken(user_id=1, pve_user="moi@pve", token_id="perso", secret_enc=tokenkey.encrypt("secret-perso"), **common))
        s.commit()
    add(c, cid)
    DOWN.add("10.0.0.1")
    CALLS.clear()
    assert c.get(f"/api/connections/{cid}/nodes").status_code == 200
    assert [h for _, h, _, _ in CALLS] == ["10.0.0.2"] and "secret-perso" in CALLS[0][3]
    with Session(get_engine()) as s:
        params = _params(s.get(Connection, cid))

    async def read():                                                                              # planificateur, alertes
        client = service_factory(lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler)))(**params)
        try:
            await client.get("/version")
        finally:
            await client.aclose()

    CALLS.clear()
    anyio.run(read)
    assert [h for _, h, _, _ in CALLS] == ["10.0.0.2"] and "secret-service" in CALLS[0][3]


def test_the_spice_proxy_is_the_address_in_use(api, monkeypatch):
    from app import addresses
    c, cid = api
    add(c, cid)
    with Session(get_engine()) as s:
        conn = s.get(Connection, cid)
        assert addresses.current_host(conn) == "10.0.0.1"
        failover.state_of(cid, "10.0.0.1", 8006).current = ("10.0.0.2", 8006)
        assert addresses.current_host(conn) == "10.0.0.2"
