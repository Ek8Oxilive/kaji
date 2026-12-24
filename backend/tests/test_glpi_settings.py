"""Réglages GLPI (#640) : secrets en écriture seule, validations, rôles, test de connexion sans ticket, case des règles d'alerte."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.alerts as AL
from app import glpiclient
from app.config import get_settings
from app.crypto import decrypt
from app.db import get_engine
from app.main import app
from app.models import AuditLog, GlpiSettings, GlpiTicket
from app.routers import glpi as R
from tests.fake_glpi import APP, USER, FakeGlpi
from tests.test_alerts import BODY, PWD
from tests.test_glpi import make_cert

URL = "https://glpi.example.org"
OK = {"enabled": True, "url": URL, "app_token": APP, "user_token": USER}


@pytest.fixture
def api(client, monkeypatch):
    R._LAST_TEST.clear()
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    client.fake = FakeGlpi()

    async def public(host):
        return "192.0.2.10"
    monkeypatch.setattr(AL, "safe_address", public)
    monkeypatch.setattr(glpiclient, "_transport", lambda ca: client.fake.transport())
    return client


def stored():
    with Session(get_engine()) as db:
        row = db.get(GlpiSettings, 1)
        db.expunge_all()
        return row


def audit_text():
    with Session(get_engine()) as db:
        return " ".join(f"{a.action} {a.target} {a.detail}" for a in db.scalars(select(AuditLog)))


def test_disabled_by_default_and_tokens_are_write_only(api):
    j = api.get("/api/glpi").json()
    assert j["enabled"] is False and j["url"] == "" and j["has_user_token"] is False and j["max_per_hour"] == 10
    r = api.put("/api/glpi", json={**OK, "url": URL + "/glpi/apirest.php/", "kaji_url": "https://kaji.example.org/", "entity_id": 0, "category_id": 5})
    assert r.status_code == 200
    j = r.json()
    assert (j["url"], j["kaji_url"], j["entity_id"], j["has_app_token"], j["has_user_token"]) == (URL + "/glpi", "https://kaji.example.org", 0, True, True)
    row, key = stored(), get_settings().kaji_secret_key
    assert decrypt(key, row.app_token_enc) == APP and decrypt(key, row.user_token_enc) == USER
    seen = r.text + api.get("/api/glpi").text + audit_text() + repr(row.__dict__)
    assert APP not in seen and USER not in seen and "jeton utilisateur défini" in audit_text()


def test_tokens_are_kept_when_absent_and_required_again_for_another_address(api):
    api.put("/api/glpi", json=OK)
    before = stored().user_token_enc
    assert api.put("/api/glpi", json={"enabled": True, "url": URL, "max_per_hour": 3}).status_code == 200 and stored().user_token_enc == before
    for partial in ({}, {"user_token": USER}, {"app_token": APP}):
        assert api.put("/api/glpi", json={"enabled": True, "url": "https://voleur.example.org", **partial}).status_code == 422
    assert stored().url == URL
    assert api.put("/api/glpi", json={"enabled": True, "url": "https://neuf.example.org", "user_token": USER, "clear_app_token": True}).status_code == 200
    assert stored().app_token_enc is None


@pytest.mark.parametrize("bad", [
    {"url": "http://glpi.example.org"}, {"url": "https://10.0.0.8"}, {"url": "https://127.0.0.1"}, {"url": "https://localhost"}, {"url": "https://u:p@glpi.example.org"},
    {"url": URL + "/?a=1"}, {"url": URL + "/#x"}, {"url": URL + "/a/../b c"}, {"url": URL + "/%2e%2e"}, {"url": "ftp://glpi.example.org"}, {"url": ""}, {"user_token": "avec espace dedans"},
    {"user_token": "court"}, {"entity_id": -1}, {"category_id": 0}, {"max_per_hour": 0}, {"max_per_hour": 101}, {"ca_pem": "pas un certificat"}, {"kaji_url": "javascript:alert(1)"},
    {"kaji_url": 'https://k.example.org/"onclick='}, {"clear_app_token": True}, {"enabled": "oui"}])
def test_invalid_settings_are_refused_and_never_echoed(api, bad):
    r = api.put("/api/glpi", json={**OK, **bad})
    assert r.status_code == 422 and stored() is None and APP not in r.text and USER not in r.text and "dedans" not in r.text


def test_an_internal_address_needs_the_option(api, monkeypatch):
    monkeypatch.setattr(get_settings(), "kaji_webhook_allow_private", True)
    assert api.put("/api/glpi", json={**OK, "url": "https://10.0.0.8/glpi"}).json()["allow_private"] is True
    assert api.put("/api/glpi", json={**OK, "url": "https://127.0.0.1"}).status_code == 422


def test_enabling_needs_a_user_token(api):
    assert api.put("/api/glpi", json={"enabled": True, "url": URL}).status_code == 422
    assert api.put("/api/glpi", json={"enabled": False, "url": URL}).status_code == 200


def test_internal_authority_accepts_certificates_but_never_a_private_key(api, tmp_path):
    cert, key, ca = make_cert(tmp_path)
    assert api.put("/api/glpi", json={**OK, "ca_pem": "\n" + ca + "\n"}).json()["ca_pem"] == ca
    for text in (open(key).read(), ca + open(key).read(), "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----"):
        r = api.put("/api/glpi", json={**OK, "ca_pem": text})
        assert r.status_code == 422 and "PRIVATE" not in r.text
    assert "PRIVATE" not in stored().ca_pem


def test_the_connection_test_reads_only_and_creates_no_ticket(api):
    assert api.post("/api/glpi/test").status_code == 409                       # rien d'enregistré
    api.put("/api/glpi", json={**OK, "entity_id": 2, "category_id": 5})
    r = api.post("/api/glpi/test").json()
    assert r == {"ok": True, "error": None, "version": "10.0.18", "warnings": []}
    f = api.fake
    assert not f.tickets and not f.sessions and [c for c in f.calls if c.startswith("POST")] == ["POST changeActiveEntities"]
    assert api.post("/api/glpi/test").status_code == 429


@pytest.mark.parametrize("change, words", [
    (lambda f: f.rights.update(ticket=1), "droit de créer"), (lambda f: f.rights.update(ticket=4), "droits insuffisants"), (lambda f: f.entities.discard(2), "entité inconnue"),
    (lambda f: f.categories.clear(), "catégorie introuvable"), (lambda f: setattr(f, "down", True), "délai dépassé"), (lambda f: setattr(f, "redirect", "https://ailleurs.example.org"), "redirige"),
    (lambda f: f.refuse.update({"GET initSession": (401, ["ERROR_GLPI_LOGIN_USER_TOKEN", USER])}), "jeton utilisateur refusé"),
    (lambda f: f.refuse.update({"GET initSession": (400, ["ERROR_WRONG_APP_TOKEN_PARAMETER", APP])}), "App-Token")])
def test_the_connection_test_says_what_is_wrong(api, change, words):
    api.put("/api/glpi", json={**OK, "entity_id": 2, "category_id": 5})
    change(api.fake)
    r = api.post("/api/glpi/test")
    assert r.json()["ok"] is False and words in r.json()["error"] and USER not in r.text + audit_text() and APP not in r.text + audit_text()


def test_the_connection_test_warns_about_follow_ups_and_old_versions(api):
    api.put("/api/glpi", json=OK)
    api.fake.rights["followup"], api.fake.version = 1, "9.3.4-dev"
    r = api.post("/api/glpi/test").json()
    assert r["ok"] and r["version"] == "9.3.4" and len(r["warnings"]) == 2


def test_only_administrators_even_to_read(api):
    api.put("/api/glpi", json=OK)
    for role in ("viewer", "operator"):
        assert api.post("/api/kaji-users", json={"username": role, "password": PWD, "role": role}).status_code == 201
        other = TestClient(app)
        assert other.post("/api/auth/login", json={"username": role, "password": PWD}).status_code == 200
        assert [other.get("/api/glpi").status_code, other.put("/api/glpi", json=OK).status_code, other.post("/api/glpi/test").status_code, other.delete("/api/glpi?confirm=true").status_code] == [403] * 4
    assert TestClient(app).get("/api/glpi").status_code == 401


def test_deleting_needs_confirmation_and_removes_the_tokens(api):
    assert api.delete("/api/glpi?confirm=true").status_code == 404
    api.put("/api/glpi", json=OK)
    assert api.delete("/api/glpi").status_code == 400 and stored() is not None
    assert api.delete("/api/glpi?confirm=true").json() == {"deleted": True} and stored() is None


def test_the_box_of_a_rule_is_off_by_default_kept_when_absent_and_deleted_with_the_rule(api):
    cid = api.post("/api/connections", json=BODY).json()["id"]
    base, rule = f"/api/connections/{cid}/alerts/rules", {"name": "CPU haut", "kind": "cpu", "threshold": 80, "minutes": 5}
    assert api.post(base, json=rule).json()["open_ticket"] is False
    r = api.post(base, json={**rule, "open_ticket": True}).json()
    assert r["open_ticket"] is True
    assert api.put(f"{base}/{r['id']}", json={**rule, "enabled": False}).json()["open_ticket"] is True          # absent : inchangé
    assert api.put(f"{base}/{r['id']}", json={**rule, "open_ticket": False}).json()["open_ticket"] is False
    with Session(get_engine()) as db:
        db.add(GlpiTicket(event_id=9, rule_id=r["id"], conn_id=cid, ref="KAJI-X", title="t", content="c", state="queued")); db.commit()
    api.delete(f"{base}/{r['id']}?confirm=true")
    with Session(get_engine()) as db:
        assert db.scalars(select(GlpiTicket)).all() == []


def test_tokens_follow_the_secret_key_rotation_and_the_backup_check(tmp_path):
    from app.backup import verify
    from app.crypto import encrypt
    from app.secretrotate import rotate_secret_key
    from tests.test_backup_restore import make_db
    from tests.test_secret_rotation import NEW, OLD, session
    p = make_db(tmp_path / "kaji.db", key=OLD)
    with session(p) as db:
        db.add(GlpiSettings(id=1, enabled=True, url=URL, app_token_enc=encrypt(OLD, APP), user_token_enc=encrypt(OLD, USER), kaji_url="", max_per_hour=10, updated_by="a")); db.commit()
    assert "Jetons GLPI : 2 ; déchiffrés : 2/2" in verify(p, OLD).render() and "jeton(s) GLPI illisible(s)" in verify(p, NEW).render()
    with session(p) as db:
        assert rotate_secret_key(db, NEW, OLD).glpi == 2
    with session(p) as db:
        row = db.get(GlpiSettings, 1)
        assert decrypt(NEW, row.app_token_enc) == APP and decrypt(NEW, row.user_token_enc) == USER
