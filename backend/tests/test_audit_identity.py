"""L'audit porte l'identité Proxmox RÉELLEMENT utilisée (`app/pveidentity.py`) : compte ou jeton et sa nature, vide quand rien n'est parti vers Proxmox, jamais un secret ni un ticket.

Même faux Proxmox strict que les jetons personnels : il authentifie chaque appel et note qui appelle ; on compare ce qu'il a vu à ce que l'audit dit.
"""
import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from app import alerts, audit, auditexport, pveidentity, scheduler, tokenkey
from app.config import get_settings
from app.adminsession import sessions
from app.db import get_engine
from app.deps import service_factory
from app.migrations import run_migrations
from app.models import AlertRule, AuditLog, ScheduledAction, ServiceToken
from app.proxmox import ProxmoxClient
from app.routers.admin_session import admin_client

from test_user_tokens import ALICE, BOB, DAYS, KEY, SHARED, FakePve, env, login, make_user, put, pve  # noqa: F401

SVC = ("svc@pve", "planif", "secret-service-0004")
ADMIN = ("root-admin@pve", "gestion", "11111111-2222-3333-4444-555555555555")
TICKET = "PVE:ops@pve:66AA00FF::signature-ticket-tres-secrete"
CSRF = "66AA00FF:jeton-csrf-secret"
PASSWORD = "mot-de-passe-proxmox-secret"
SECRETS = (SHARED[2], ALICE[2], BOB[2], SVC[2], ADMIN[2], TICKET, CSRF, PASSWORD, "signature-ticket", "jeton-csrf")
UPID = "UPID:n1:0000ABCD:00112233:66AA00FF:qmstart:101:kaji@pve!kaji:"


class Pve(FakePve):
    """Ajoute : jeton de service, jeton d'administration, session par ticket, état et démarrage d'une VM, ressources du cluster."""

    def __init__(self):
        super().__init__()
        self.known.update({f"{u}!{t}": s for u, t, s in (SVC, ADMIN)})
        self.who: list[tuple[str, str, str]] = []                   # (identité, méthode, chemin)
        self.down = False
        self.groups: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api2/json")
        if self.down:
            raise httpx.ConnectError("injoignable", request=request)
        if path == "/access/ticket":
            self.who.append(("anonyme", request.method, path))
            if PASSWORD.encode() not in request.content.replace(b"+", b" "):
                return httpx.Response(401, json={"data": None})
            return httpx.Response(200, json={"data": {"ticket": TICKET, "CSRFPreventionToken": CSRF, "username": "ops@pve"}})
        if "PVEAuthCookie=" in request.headers.get("cookie", ""):
            ident = "ops@pve"
        else:
            auth = request.headers.get("authorization", "")
            ident, _, secret = auth.removeprefix("PVEAPIToken=").partition("=")
            if self.known.get(ident) != secret:
                return httpx.Response(401, json={"data": None})
        self.who.append((ident, request.method, path))
        if path == "/access/groups":
            if request.method == "POST":
                self.groups.append("kajiessai")
                return httpx.Response(200, json={"data": None})
            return httpx.Response(200, json={"data": [{"groupid": g, "comment": ""} for g in self.groups]})
        if path.endswith("/config"):
            return httpx.Response(200, json={"data": {"name": "essai"}})
        if path == "/access/permissions":
            privs = {"/": {"Permissions.Modify": 1}} if ident != f"{SVC[0]}!{SVC[1]}" else {"/": {"VM.Audit": 1, "VM.PowerMgmt": 1, "Sys.Audit": 1}}
            return httpx.Response(200, json={"data": privs})
        if path.endswith("/status/current"):
            return httpx.Response(200, json={"data": {"status": "stopped"}})
        if path.endswith("/status/start"):
            return httpx.Response(200, json={"data": UPID})
        if "/tasks/" in path:
            return httpx.Response(200, json={"data": {"status": "stopped", "exitstatus": "OK"}})
        if path == "/cluster/resources":
            return httpx.Response(200, json={"data": [{"type": "node", "node": "n1", "status": "online", "cpu": 0.99, "maxcpu": 4, "mem": 1, "maxmem": 2, "id": "node/n1"}]})
        auth_only = super().handler(request)
        return auth_only


@pytest.fixture
def pve():
    return Pve()


@pytest.fixture(autouse=True)
def fresh_admin_sessions():
    sessions.clear()                                     # le limiteur d'essais est global : sinon il déborde sur les tests suivants
    yield
    sessions.clear()


def entries(action: str | None = None) -> list[AuditLog]:
    with Session(get_engine()) as db:
        q = select(AuditLog).order_by(AuditLog.id)
        if action:
            q = q.where(AuditLog.action == action)
        return list(db.scalars(q))


def who(row: AuditLog) -> tuple[str | None, str | None]:
    return row.pve_identity, row.pve_identity_kind


def name(identity) -> str:
    return f"{identity[0]}!{identity[1]}"


def start(client):
    return client.post("/api/connections/1/guests/n1/qemu/101/start", json={})


def factory_for(pve):
    return lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(pve.handler))


def add_service_token():
    with Session(get_engine()) as db:
        db.add(ServiceToken(conn_id=1, pve_user=SVC[0], token_id=SVC[1], secret_enc=tokenkey.encrypt(SVC[2]), expires_at=DAYS(30), verified=True, created_by="alice",
                            created_at=datetime.now(timezone.utc)))
        db.commit()


def no_secret_anywhere():
    with Session(get_engine()) as db:
        rows = list(db.scalars(select(AuditLog)))
    text = json.dumps([[r.username, r.target, r.detail, r.upid, r.pve_identity, r.pve_identity_kind] for r in rows]) + json.dumps([auditexport.event(r) for r in rows])
    for secret in SECRETS:
        assert secret not in text, secret


# ---------------------------------------------------------------- actions d'un utilisateur

def test_a_user_without_a_personal_token_is_audited_with_the_shared_one(env, pve):
    assert start(env).status_code in (200, 202)
    row = entries()[-1]
    assert row.upid == UPID and who(row) == (name(SHARED), "shared")
    assert pve.who[-1][0] == name(SHARED)                                      # ce que dit l'audit est ce que Proxmox a vu


def test_a_personal_token_is_audited_as_such_and_each_user_keeps_their_own(env, pve):
    assert put(env, ALICE).status_code == 200
    bob = make_user(env, "bob", "operator")
    assert start(env).status_code in (200, 202)
    assert who(entries()[-1]) == (name(ALICE), "personal") and pve.who[-1][0] == name(ALICE)
    assert start(bob).status_code in (200, 202)
    assert who(entries()[-1]) == (name(SHARED), "shared") and pve.who[-1][0] == name(SHARED)
    no_secret_anywhere()


def test_a_refusal_before_any_proxmox_call_carries_no_identity(env, pve, monkeypatch):
    assert put(env, ALICE).status_code == 200
    monkeypatch.setattr(get_settings(), "kaji_protected_vmids", "101")
    before = len(pve.who)
    assert env.request("DELETE", "/api/connections/1/guests/n1/qemu/101", params={"confirm": "true", "name": "101"}).status_code >= 400
    assert len(pve.who) == before
    row = entries()[-1]
    assert row.status == "error" and who(row) == (None, None)


def test_a_token_registration_refused_before_proxmox_is_empty_and_one_checked_at_proxmox_names_the_checked_token(env, pve):
    assert put(env, ("root@pam", "x", "secret-root-000009")).status_code == 422
    assert who(entries()[-1]) == (None, None)
    pve.info[name(ALICE)] = {"privsep": 0, "expire": int(DAYS(30).timestamp())}      # refusé APRÈS lecture chez Proxmox, avec ce jeton
    assert put(env, ALICE).status_code == 422
    assert who(entries()[-1]) == (name(ALICE), "personal")
    pve.info.pop(name(ALICE))
    assert put(env, ALICE).status_code == 200
    assert who(entries()[-1]) == (name(ALICE), "personal")
    assert env.delete("/api/me/proxmox-tokens/1").status_code == 204                 # retirer de Kaji ne touche pas Proxmox
    assert who(entries()[-1]) == (None, None)
    no_secret_anywhere()


def test_an_unreachable_proxmox_still_names_the_identity_the_call_was_made_with(env, pve):
    pve.down = True
    assert start(env).status_code >= 500
    row = entries()[-1]
    assert row.status == "error" and who(row) == (name(SHARED), "shared")


def test_nothing_leaks_from_one_request_to_the_next(env, pve):
    assert start(env).status_code in (200, 202)
    assert env.post("/api/auth/logout").status_code in (200, 204)
    assert env.post("/api/auth/login", json={"username": "alice", "password": "mauvais-mot-de-passe-9"}).status_code == 401
    assert who(entries()[-1]) == (None, None)
    assert pveidentity.current() == (None, None)


# ---------------------------------------------------------------- session administrateur

def test_the_admin_session_with_a_pasted_token_is_audited_as_admin_session(env, pve):
    r = env.post("/api/connections/1/admin-session", json={"user": ADMIN[0], "token_id": ADMIN[1], "secret": ADMIN[2]})
    assert r.status_code == 201, r.text
    assert who(entries("admin-session-open")[-1]) == (name(ADMIN), "admin_session")
    r = env.post("/api/connections/1/access/groups", json={"groupid": "kajiessai", "comment": "", "confirm": True, "type_name": "kajiessai"})
    assert r.status_code == 201, r.text
    assert who(entries("group-create")[-1]) == (name(ADMIN), "admin_session")      # l'écriture faite ensuite par la session
    assert (name(ADMIN), "POST", "/access/groups") in pve.who
    assert env.delete("/api/connections/1/admin-session").status_code in (200, 204)
    assert who(entries("admin-session-close")[-1]) == (None, None)
    no_secret_anywhere()


def test_the_password_session_names_the_account_never_the_ticket_and_a_bad_password_names_nobody(env, pve):
    assert env.post("/api/connections/1/admin-session/ticket", json={"username": "ops@pve", "password": "faux-mot-de-passe"}).status_code == 403
    assert who(entries("admin-session-open")[-1]) == (None, None)             # seul un appel anonyme est parti
    assert env.post("/api/connections/1/admin-session/ticket", json={"username": "ops@pve", "password": PASSWORD}).status_code == 201
    assert who(entries("admin-session-open")[-1]) == ("ops@pve", "admin_session")
    refused = env.post("/api/connections/1/access/groups", json={"groupid": "kajiessai", "comment": "", "confirm": True})      # identifiant non retapé : refus avant tout appel
    assert refused.status_code == 400 and who(entries("group-create")[-1]) == (None, None)
    r = env.post("/api/connections/1/access/groups", json={"groupid": "kajiessai", "comment": "", "confirm": True, "type_name": "kajiessai"})
    assert r.status_code == 201, r.text
    row = entries("group-create")[-1]
    assert who(row) == ("ops@pve", "admin_session")                          # l'écriture part avec la session, pas avec le jeton partagé
    assert ("ops@pve", "POST", "/access/groups") in pve.who
    no_secret_anywhere()


def test_the_admin_session_opened_with_the_token_of_kaji_names_it(env, pve, monkeypatch):
    monkeypatch.setattr(get_settings(), "kaji_admin_use_kaji_token", True)
    assert env.post("/api/connections/1/admin-session/kaji-token").status_code == 201
    assert who(entries("admin-session-open")[-1]) == (name(SHARED), "admin_session")


def test_the_token_of_kaji_option_sends_the_token_of_kaji_even_with_a_personal_token(env, pve, monkeypatch):
    """Bug constaté en réel le 01/12 : la fabrique remplaçait le jeton de Kaji par le jeton PERSONNEL, à l'ouverture ET pour les écritures de la session."""
    monkeypatch.setattr(get_settings(), "kaji_admin_use_kaji_token", True)
    assert put(env, ALICE).status_code == 200
    before = len(pve.who)
    r = env.post("/api/connections/1/admin-session/kaji-token")
    assert r.status_code == 201 and r.json()["user"] == SHARED[0] and r.json()["token_id"] == SHARED[1]
    assert {w[0] for w in pve.who[before:]} == {name(SHARED)}
    assert who(entries("admin-session-open")[-1]) == (name(SHARED), "admin_session")
    assert env.get("/api/connections/1/admin-session/whoami").status_code == 200
    assert pve.who[-1] == (name(SHARED), "GET", "/access/permissions")
    r = env.post("/api/connections/1/access/groups", json={"groupid": "kajiessai", "comment": "", "confirm": True, "type_name": "kajiessai"})
    assert r.status_code == 201, r.text
    assert [w[0] for w in pve.who if w[1:] == ("POST", "/access/groups")] == [name(SHARED)]
    assert who(entries("group-create")[-1]) == (name(SHARED), "admin_session")
    # hors session administrateur, rien ne change : le jeton personnel reste celui des actions ordinaires
    assert env.delete("/api/connections/1/admin-session").status_code == 204
    assert start(env).status_code in (200, 202) and who(entries()[-1]) == (name(ALICE), "personal")
    no_secret_anywhere()


@pytest.mark.parametrize("role", ["operator", "viewer"])
def test_only_a_kaji_administrator_can_open_or_use_the_session_with_the_token_of_kaji(env, pve, monkeypatch, role):
    monkeypatch.setattr(get_settings(), "kaji_admin_use_kaji_token", True)
    other = make_user(env, "mallory", role)
    assert env.post("/api/connections/1/admin-session/kaji-token").status_code == 201      # la session d'Alice ne sert qu'à Alice
    before = len(pve.who)
    assert other.post("/api/connections/1/admin-session/kaji-token").status_code == 403
    assert other.get("/api/connections/1/admin-session").json() == {"active": False}
    assert other.get("/api/connections/1/admin-session/whoami").status_code == 403
    assert other.post("/api/connections/1/access/groups", json={"groupid": "kajiessai", "comment": "", "confirm": True, "type_name": "kajiessai"}).status_code == 403
    assert pve.who[before:] == []
    second = make_user(env, "carol", "admin")                                               # un AUTRE administrateur n'hérite pas de la session
    assert second.get("/api/connections/1/admin-session").json() == {"active": False}
    assert second.get("/api/connections/1/admin-session/whoami").status_code == 403 and pve.who[before:] == []


def test_a_demoted_administrator_can_no_longer_use_a_session_opened_before(env, pve, monkeypatch):
    monkeypatch.setattr(get_settings(), "kaji_admin_use_kaji_token", True)
    carol = make_user(env, "carol", "admin")
    assert carol.post("/api/connections/1/admin-session/kaji-token").status_code == 201
    uid = next(u["id"] for u in env.get("/api/kaji-users").json() if u["username"] == "carol")
    assert env.put(f"/api/kaji-users/{uid}", json={"role": "viewer"}).status_code == 200
    before = len(pve.who)
    assert carol.get("/api/connections/1/admin-session/whoami").status_code == 403
    assert carol.post("/api/connections/1/access/groups", json={"groupid": "kajiessai", "comment": "", "confirm": True, "type_name": "kajiessai"}).status_code == 403
    assert pve.who[before:] == []


@pytest.mark.parametrize("personal", [True, False])
def test_with_required_personal_tokens_the_token_of_kaji_option_is_refused(env, pve, monkeypatch, personal):
    """La règle « pas de jeton personnel, pas d'accès » reste entière : le jeton partagé n'est jamais envoyé à sa place."""
    monkeypatch.setattr(get_settings(), "kaji_admin_use_kaji_token", True)
    if personal:
        assert put(env, ALICE).status_code == 200
    monkeypatch.setattr(get_settings(), "kaji_require_user_token", True)
    before = len(pve.who)
    assert env.get("/api/connections/1/admin-session/kaji-token").json() == {"allowed": False}
    r = env.post("/api/connections/1/admin-session/kaji-token")
    assert r.status_code == 403 and "KAJI_REQUIRE_USER_TOKEN" in r.json()["detail"] and pve.who[before:] == []
    assert env.get("/api/connections/1/admin-session").json() == {"active": False}
    assert who(entries("admin-session-open")[-1]) == (None, None)
    no_secret_anywhere()


def test_a_pasted_token_session_is_not_turned_into_the_shared_token(env, pve):
    assert put(env, ALICE).status_code == 200
    assert env.post("/api/connections/1/admin-session", json={"user": ADMIN[0], "token_id": ADMIN[1], "secret": ADMIN[2]}).status_code == 201
    assert env.get("/api/connections/1/admin-session/whoami").status_code == 200 and pve.who[-1][0] == name(ADMIN)


@pytest.mark.parametrize("kaji_token", [True, False])
def test_only_the_session_opened_with_the_token_of_kaji_skips_the_token_substitution(env, kaji_token):
    used = []

    def make(label):
        def build(**kw):
            used.append(label)
            return ProxmoxClient(**kw)
        return build

    factory = make("substituante")
    factory.unsubstituted = make("directe")
    s = sessions.open("jti-essai", 1, 1, ADMIN[0], ADMIN[1], SecretStr(ADMIN[2]), kaji_token=kaji_token)
    with Session(get_engine()) as db:
        asyncio.run(admin_client(db, factory, 1, s).aclose())
    assert used == ["directe" if kaji_token else "substituante"]


def test_the_identity_of_the_write_is_kept_even_if_something_is_read_afterwards():
    with pveidentity.scope():
        pveidentity.note("lecteur@pve!a", "shared", write=False)
        pveidentity.note("ecrivain@pve!b", "admin_session", write=True)
        pveidentity.note("lecteur@pve!a", "shared", write=False)
        assert pveidentity.current() == ("ecrivain@pve!b", "admin_session")
        pveidentity.note(None, None, write=True)                              # appel anonyme : n'efface rien
        assert pveidentity.current() == ("ecrivain@pve!b", "admin_session")
    assert pveidentity.current() == (None, None)


@pytest.mark.parametrize("verb", ["post", "put", "delete"])
def test_a_real_client_ranks_its_write_above_a_later_read_by_another_identity(verb):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"data": None}))
    writer = pveidentity.mark(ProxmoxClient(host="h", user="e@pve", token_id="w", token_secret="s", transport=transport), "admin_session")
    reader = pveidentity.mark(ProxmoxClient(host="h", user="l@pve", token_id="r", token_secret="s", transport=transport), "shared")

    async def act():
        await reader.get("/version")
        await getattr(writer, verb)("/access/groups")
        await reader.get("/version")                                          # relecture après coup : elle ne masque pas qui a écrit
        return pveidentity.current()

    with pveidentity.scope():
        assert asyncio.run(act()) == ("e@pve!w", "admin_session")


def test_a_client_never_exposes_its_secret_as_identity():
    token = ProxmoxClient(host="h", user="u@pve", token_id="t", token_secret="TRES-SECRET")
    ticket = ProxmoxClient(host="h", user="u@pve", token_id="", token_secret="", ticket=TICKET, csrf=CSRF)
    anon = ProxmoxClient(host="h", user="", token_id="", token_secret="", anonymous=True)
    assert (token.identity_account, ticket.identity_account, anon.identity_account) == ("u@pve!t", "u@pve", None)


# ---------------------------------------------------------------- connexions et consoles

def test_a_websocket_console_counts_as_a_use_of_the_identity():
    client = pveidentity.mark(ProxmoxClient(host="h", user="u@pve", token_id="t", token_secret="TRES-SECRET"), "personal")
    with pveidentity.scope():
        pveidentity.note("lecteur@pve!a", "shared", write=False)
        client.ws_target("/nodes/n1/vncwebsocket", port=5900, vncticket="PVEVNC:secret")
        assert pveidentity.current() == ("u@pve!t", "personal")
        pveidentity.note("lecteur@pve!a", "shared", write=False)              # ouvrir une console agit : une lecture ensuite ne la masque pas
        assert pveidentity.current() == ("u@pve!t", "personal")

@pytest.mark.connection_audit
def test_testing_typed_credentials_does_not_pretend_to_be_the_shared_token(env, pve):
    with pveidentity.scope():
        from app import deps
        client = deps.personal_factory(factory_for(pve), 1)(host="10.0.0.9", port=8006, user=ADMIN[0], token_id=ADMIN[1], token_secret=ADMIN[2])
        asyncio.run(client.get("/version"))
        assert pveidentity.current() == (name(ADMIN), "entered")


# ---------------------------------------------------------------- tâches de fond

@pytest.mark.connection_audit
def test_typed_credentials_through_the_service_factory_are_not_called_shared(env, pve):
    with pveidentity.scope():
        client = service_factory(factory_for(pve))(host="10.0.0.9", port=8006, user=ADMIN[0], token_id=ADMIN[1], token_secret=ADMIN[2])
        asyncio.run(client.get("/version"))
        assert pveidentity.current() == (name(ADMIN), "entered")

def schedule(**extra):
    with Session(get_engine()) as db:
        db.add(ScheduledAction(conn_id=1, node="n1", gtype="qemu", vmid=extra.pop("vmid", 101), action="start", days="0,1,2,3,4,5,6", time="03:00", timezone="UTC",
                               enabled=True, created_by="alice", **extra))
        db.commit()


NOW = datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc)


def run_schedules(pve):
    with Session(get_engine()) as db:
        asyncio.run(scheduler.run_due(db, service_factory(factory_for(pve)), NOW))


def test_a_scheduled_action_is_audited_with_the_service_token(env, pve):
    add_service_token()
    schedule()
    run_schedules(pve)
    row = entries("schedule-start")[-1]
    assert who(row) == (name(SVC), "service") and pve.who[-1][0] == name(SVC)
    no_secret_anywhere()


def test_without_a_service_token_the_scheduled_action_says_shared(env, pve):
    schedule()
    run_schedules(pve)
    assert who(entries("schedule-start")[-1]) == (name(SHARED), "shared")


def test_a_refused_schedule_does_not_inherit_the_identity_of_the_previous_one(env, pve, monkeypatch):
    add_service_token()
    monkeypatch.setattr(get_settings(), "kaji_protected_vmids", "102")
    schedule()
    schedule(vmid=102)                                                        # refusée avant tout appel, juste après une planification qui a appelé Proxmox
    run_schedules(pve)
    first, second = entries("schedule-start")
    assert who(first) == (name(SVC), "service") and second.status == "error" and who(second) == (None, None)


def test_an_alert_is_audited_with_the_identity_that_read_the_measures(env, pve):
    add_service_token()
    with Session(get_engine()) as db:
        db.add(AlertRule(conn_id=1, name="cpu", kind="cpu", threshold=50, minutes=0, enabled=True, created_by="alice"))
        db.commit()

    async def notifier(*_):
        return True

    with Session(get_engine()) as db:
        asyncio.run(alerts.evaluate(db, service_factory(factory_for(pve)), notifier=notifier))
    assert who(entries("alert-firing")[-1]) == (name(SVC), "service")


# ---------------------------------------------------------------- export, API, migration

def test_the_export_and_the_api_carry_the_two_new_keys_after_the_old_ones(env, pve, tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setattr(get_settings(), "kaji_audit_file", str(path))
    assert start(env).status_code in (200, 202)
    auditexport.flush()
    event = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
    assert list(event) == ["ts", "service", "id", "user", "connection_id", "action", "target", "status", "upid", "detail", "pve_identity", "pve_identity_kind"]
    assert (event["pve_identity"], event["pve_identity_kind"]) == (name(SHARED), "shared")
    last = env.get("/api/audit?limit=1").json()[0]
    assert (last["pve_identity"], last["pve_identity_kind"]) == (name(SHARED), "shared")
    with Session(get_engine()) as db:
        audit.record(db, username="x", connection_id=None, action="hors-proxmox", target="t", status="started")
    auditexport.flush()
    event = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
    assert event["pve_identity"] is None and event["pve_identity_kind"] is None
    assert SHARED[2] not in path.read_text(encoding="utf-8")


def test_a_database_from_rc2_gains_empty_columns_without_inventing_an_identity(tmp_path):
    source = Path(__file__).parent / "fixtures" / "db" / "kaji-v1.0.0-rc2.db"
    path = tmp_path / "kaji.db"
    path.write_bytes(source.read_bytes())
    with sqlite3.connect(path) as c:
        columns = [r[1] for r in c.execute("PRAGMA table_info(audit_log)")]
        assert "pve_identity" not in columns                                  # sinon cet essai ne prouve rien
        before = c.execute(f"SELECT {', '.join(columns)} FROM audit_log ORDER BY id").fetchall()
        assert before
    engine = create_engine(URL.create("sqlite", database=str(path)))
    assert 4 in run_migrations(engine)["applied"]
    with Session(engine) as db:
        assert all(who(r) == (None, None) for r in db.scalars(select(AuditLog)))
        with pveidentity.scope():
            pveidentity.note(name(SHARED), "shared", write=True)
            audit.record(db, username="x", connection_id=1, action="vm-start", target="t", status="started")
        assert who(db.scalars(select(AuditLog).order_by(AuditLog.id.desc())).first()) == (name(SHARED), "shared")
    with sqlite3.connect(path) as c:
        assert c.execute(f"SELECT {', '.join(columns)} FROM audit_log ORDER BY id").fetchall()[:len(before)] == before


def test_registering_a_service_token_is_audited_with_that_token_as_service(env, pve):
    r = env.put("/api/connections/1/service-token", json={"pve_user": SVC[0], "token_id": SVC[1], "secret": SVC[2], "expires_at": DAYS(30).date().isoformat(), "privsep": True})
    assert r.status_code == 200, r.text
    assert who(entries("service-token-set")[-1]) == (name(SVC), "service") and pve.who[-1][0] == name(SVC)
    no_secret_anywhere()
