from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_engine
from app.deps import get_client_factory
from app.main import app
from app.models import ServiceToken, UserToken
from app.proxmox import ProxmoxClient

PWD = "un-mot-de-passe-solide"
BODY = {"name": "test", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji",
        "token_secret": "s3cr3t-token-value"}
SEEN = {}


def _handler(request: httpx.Request) -> httpx.Response:
    SEEN["auth"] = request.headers.get("authorization")
    if "bad" in SEEN["auth"]:
        return httpx.Response(401, json={"data": None})
    return httpx.Response(200, json={"data": {"version": "8.2.4", "release": "8.2"}})


@pytest.fixture
def api(client):
    app.dependency_overrides[get_client_factory] = lambda: (
        lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler))
    )
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    yield client
    app.dependency_overrides.clear()


def test_requires_auth(client):
    assert client.get("/api/connections").status_code == 401
    assert client.post("/api/connections", json=BODY).status_code == 401


def test_create_never_returns_or_stores_plain_secret(api):
    r = api.post("/api/connections", json=BODY)
    assert r.status_code == 201
    assert "token_secret" not in r.text and "s3cr3t" not in r.text
    with get_engine().connect() as c:
        stored = c.execute(text("select token_secret_enc from connections")).scalar()
    assert stored and "s3cr3t" not in stored
    assert "s3cr3t" not in api.get("/api/connections").text


def test_duplicate_name_conflict(api):
    api.post("/api/connections", json=BODY)
    assert api.post("/api/connections", json=BODY).status_code == 409


@pytest.mark.parametrize("host", ["https://10.0.0.5", "10.0.0.5/api", "a b", "x;rm"])
def test_invalid_host_rejected(api, host):
    assert api.post("/api/connections", json={**BODY, "host": host}).status_code == 422


def test_user_must_not_include_token(api):
    assert api.post("/api/connections", json={**BODY, "user": "kaji@pve!kaji"}).status_code == 422


def test_update_and_delete(api):
    cid = api.post("/api/connections", json=BODY).json()["id"]
    r = api.patch(f"/api/connections/{cid}", json={"host": "10.0.0.9", "token_secret": "nouveau-secret"})
    assert r.status_code == 200 and r.json()["host"] == "10.0.0.9"
    api.post(f"/api/connections/{cid}/test")
    assert "nouveau-secret" in SEEN["auth"]
    assert api.delete(f"/api/connections/{cid}").status_code == 204
    assert api.get(f"/api/connections/{cid}").status_code == 404


def test_changing_host_or_port_requires_the_secret_again(api):
    """Revue #449 (M3) : le jeton enregistré ne part jamais vers un autre serveur sans nouveau secret."""
    cid = api.post("/api/connections", json=BODY).json()["id"]
    for change in ({"host": "10.0.0.9"}, {"port": 8007}, {"user": "autre@pve"}, {"token_id": "autre"}, {"host": "10.0.0.9", "token_secret": ""}):
        r = api.patch(f"/api/connections/{cid}", json=change)
        assert r.status_code == 422, change
    kept = api.get(f"/api/connections/{cid}").json()
    assert kept["host"] == BODY["host"] and kept["port"] == 8006                         # rien n'a changé
    api.post(f"/api/connections/{cid}/test")
    assert SEEN["auth"] == "PVEAPIToken=kaji@pve!kaji=s3cr3t-token-value"                         # l'ancien jeton sert toujours, vers l'ancien serveur
    assert api.patch(f"/api/connections/{cid}", json={"host": "10.0.0.9", "token_secret": "nouveau-secret"}).status_code == 200
    assert api.patch(f"/api/connections/{cid}", json={"name": "autre-nom", "verify_ssl": True}).status_code == 200    # sans toucher à l'adresse : pas de secret exigé
    assert api.patch(f"/api/connections/{cid}", json={"host": "10.0.0.9", "port": 8006}).status_code == 200    # même valeur : pas un changement


def test_saved_connection_test_ok_uses_decrypted_token(api):
    cid = api.post("/api/connections", json=BODY).json()["id"]
    r = api.post(f"/api/connections/{cid}/test")
    assert r.json() == {"ok": True, "version": "8.2.4", "release": "8.2"}
    assert SEEN["auth"] == "PVEAPIToken=kaji@pve!kaji=s3cr3t-token-value"


def test_unsaved_test_reports_refused_token(api):
    r = api.post("/api/connections/test", json={**BODY, "token_secret": "bad-token"})
    assert r.json() == {"ok": False, "error": "Utilisateur ou token refusé"}


def _audit_rows(action):
    with get_engine().connect() as c:
        return c.execute(text("SELECT username, target, status, detail FROM audit_log WHERE action = :a"), {"a": action}).all()


@pytest.mark.connection_audit
def test_create_update_delete_are_audited_without_the_secret(api):
    cid = api.post("/api/connections", json=BODY).json()["id"]
    api.patch(f"/api/connections/{cid}", json={"token_secret": "un-autre-secret-tres-secret", "port": 8007})
    api.delete(f"/api/connections/{cid}")
    (create,) = _audit_rows("connection-create")
    (update,) = _audit_rows("connection-update")
    (delete,) = _audit_rows("connection-delete")
    assert create.username == "admin" and create.target == "test" and create.detail == "jeton défini"
    assert "port" in update.detail and "token_secret (défini)" in update.detail
    assert delete.target == "test"
    dump = str([create, update, delete])
    assert "s3cr3t-token-value" not in dump and "un-autre-secret" not in dump


@pytest.mark.connection_audit
def test_refused_duplicate_is_not_audited_as_created(api):
    api.post("/api/connections", json=BODY)
    assert api.post("/api/connections", json=BODY).status_code == 409
    assert len(_audit_rows("connection-create")) == 1


def test_an_empty_host_on_update_is_a_422_not_a_500(api):
    """Pentest #450 (F2) : `PATCH {"host": ""}` donnait un 500."""
    cid = api.post("/api/connections", json=BODY).json()["id"]
    for bad in ({"host": ""}, {"host": "pas un hôte!"}, {"user": "sans-arobase"}):
        r = api.patch(f"/api/connections/{cid}", json={**bad, "token_secret": "x"})
        assert r.status_code == 422 and "pas un hôte" not in r.text, bad


def _stored_tokens(cid: int) -> tuple[int, int]:
    with get_engine().connect() as c:
        return tuple(c.execute(text(f"select count(*) from {t} where conn_id = :c"), {"c": cid}).scalar() for t in ("user_tokens", "service_tokens"))


def _store_tokens(cid: int) -> None:
    later = datetime.now(timezone.utc) + timedelta(days=30)
    with Session(get_engine()) as db:
        db.add(UserToken(user_id=2, conn_id=cid, pve_user="alice@pve", token_id="perso", secret_enc="x", expires_at=later))
        db.add(ServiceToken(conn_id=cid, pve_user="svc@pve", token_id="svc", secret_enc="x", expires_at=later, created_by="admin"))
        db.commit()


@pytest.mark.parametrize("change", [{"host": "10.0.0.99"}, {"port": 8007}])
def test_moving_a_connection_drops_the_personal_and_service_tokens(api, change):
    """#451 : un secret bidon suffisait pour faire partir les jetons des AUTRES utilisateurs vers un autre serveur."""
    cid = api.post("/api/connections", json=BODY).json()["id"]
    _store_tokens(cid)
    assert api.patch(f"/api/connections/{cid}", json={"name": "renommée", "token_secret": "autre"}).status_code == 200
    assert _stored_tokens(cid) == (1, 1)                      # même serveur : rien n'est retiré
    assert api.patch(f"/api/connections/{cid}", json={**change, "token_secret": "autre"}).status_code == 200
    assert _stored_tokens(cid) == (0, 0)
