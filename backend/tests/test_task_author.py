"""Auteur d'une tâche (`app/taskauthor.py`) : le compte de Kaji qui l'a lancée, dans `GET /api/connections/{id}/tasks`."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import audit
from app.db import get_engine
from app.deps import get_client_factory
from app.main import app
from app.models import ScheduledAction
from app.proxmox import ProxmoxClient

PWD = "un-mot-de-passe-solide"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": "s3cr3t-value-xyz"}
START = "UPID:pve1:00013111:09C0335D:6AEE209A:qmstart:100:kaji@pve!kaji:"
STOP = "UPID:pve1:00013112:09C0335D:6AEE209B:qmstop:100:kaji@pve!kaji:"
CALLS: list[tuple[str, str]] = []


def _handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path.removeprefix("/api2/json")
    CALLS.append((request.method, p))
    if p == "/nodes":
        return httpx.Response(200, json={"data": [{"node": "pve1", "status": "online"}]})
    if p == "/nodes/pve1/tasks":
        return httpx.Response(200, json={"data": [{"upid": u, "node": "pve1", "type": "qmstart", "id": "100", "user": "kaji@pve", "tokenid": "kaji", "status": "OK",
                                                   "starttime": 1700000100 + i, "endtime": 1700000110 + i} for i, u in enumerate((START, STOP))]})
    if p == f"/nodes/pve1/tasks/{START}/status":
        return httpx.Response(200, json={"data": {"status": "running", "type": "qmstart", "id": "100"}})
    if request.method == "DELETE" and p == f"/nodes/pve1/tasks/{START}":
        return httpx.Response(200, json={"data": None})
    if p.endswith("/status/current") or p.endswith("/config"):
        return httpx.Response(200, json={"data": {"status": "stopped"}})
    if request.method == "POST" and p == "/nodes/pve1/qemu/100/status/start":
        return httpx.Response(200, json={"data": START})
    return httpx.Response(404, json={"data": None})


@pytest.fixture
def api(client):
    CALLS.clear()
    app.dependency_overrides[get_client_factory] = lambda: (lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler)))
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    cid = client.post("/api/connections", json=BODY).json()["id"]
    yield client, cid
    app.dependency_overrides.clear()


def account(admin, name, role):
    assert admin.post("/api/kaji-users", json={"username": name, "password": PWD, "role": role}).status_code == 201
    c = TestClient(app, base_url=str(admin.base_url), headers=dict(admin.headers))
    assert c.post("/api/auth/login", json={"username": name, "password": PWD}).status_code == 200
    return c


def write(cid, username, action, upid=START, st="started", detail=None):
    with Session(get_engine()) as db:
        audit.record(db, username=username, connection_id=cid, action=action, target="qemu/100@pve1", status=st, upid=upid, detail=detail)


def schedule(cid, by="alice", created=None):
    with Session(get_engine()) as db:
        s = ScheduledAction(conn_id=cid, node="pve1", gtype="qemu", vmid=100, action="start", days="0", time="07:30", created_by=by,
                            created_at=created or datetime.now(timezone.utc) - timedelta(days=1))
        db.add(s)
        db.commit()
        return s.id


def who(c, cid, upid=START):
    t = next(t for t in c.get(f"/api/connections/{cid}/tasks").json()["tasks"] if t["upid"] == upid)
    return t["kaji_user"], t["scheduled"]


def test_the_account_that_launched_the_task_is_named_without_another_proxmox_call(api):
    c, cid = api
    bob = account(c, "bob", "operator")
    assert bob.post(f"/api/connections/{cid}/guests/pve1/qemu/100/start").status_code == 202
    CALLS.clear()
    assert who(c, cid) == ("bob", False)
    assert CALLS == [("GET", "/nodes"), ("GET", "/nodes/pve1/tasks")]


def test_a_task_kaji_did_not_launch_has_no_name(api):
    c, cid = api
    write(cid, "alice", "start")
    assert who(c, cid, STOP) == (None, False)


def test_stopping_a_task_does_not_make_you_its_author(api):
    c, cid = api
    bob = account(c, "bob", "operator")
    bob.post(f"/api/connections/{cid}/guests/pve1/qemu/100/start")
    assert c.delete(f"/api/connections/{cid}/tasks/pve1/{START}?confirm=true").status_code == 200
    assert who(c, cid) == ("bob", False)


def test_a_stop_line_carrying_the_upid_is_ignored_and_the_first_line_wins(api):
    c, cid = api
    write(cid, "carl", "task-stop")
    assert who(c, cid) == (None, False)
    write(cid, "alice", "start")
    write(cid, "carl", "autre")
    assert who(c, cid) == ("alice", False)


def test_the_same_upid_on_another_connection_gives_no_name(api):
    c, cid = api
    write(cid + 1, "alice", "start")
    assert who(c, cid) == (None, False)


@pytest.mark.parametrize("role", ["operator", "viewer"])
def test_other_roles_only_see_their_own_name_like_the_audit_log(api, role):
    c, cid = api
    bob = account(c, "bob", role)
    write(cid, "alice", "start", START)
    write(cid, "bob", "stop", STOP)
    assert (who(bob, cid, START), who(bob, cid, STOP)) == ((None, False), ("bob", False))
    assert "alice" not in bob.get(f"/api/connections/{cid}/tasks").text
    assert who(c, cid, START) == ("alice", False)


def test_a_scheduled_task_names_the_author_of_the_schedule_even_when_it_failed(api):
    c, cid = api
    sid = schedule(cid)
    write(cid, "planificateur", "schedule-start", START, detail=f"#{sid} ok : start")
    write(cid, "planificateur", "schedule-stop", STOP, st="error", detail=f"#{sid} error : la tâche Proxmox a échoué")
    assert (who(c, cid, START), who(c, cid, STOP)) == (("alice", True), ("alice", True))
    bob = account(c, "bob", "viewer")
    assert who(bob, cid) == (None, True)


def test_a_schedule_deleted_reused_or_of_another_connection_gives_no_author(api):
    c, cid = api
    write(cid, "planificateur", "schedule-start", detail="#1 ok : start")
    assert who(c, cid) == (None, True)
    sid = schedule(cid, created=datetime.now(timezone.utc) + timedelta(hours=1))     # identifiant redonné à une planification plus récente
    assert sid == 1 and who(c, cid) == (None, True)
    other = schedule(cid + 1)
    write(cid, "planificateur", "schedule-start", STOP, detail=f"#{other} ok : start")
    assert who(c, cid, STOP) == (None, True)


def test_an_account_named_like_the_scheduler_stays_an_account(api):
    c, cid = api
    write(cid, "planificateur", "start")
    write(cid, "alice", "schedule-start", STOP)
    assert (who(c, cid), who(c, cid, STOP)) == (("planificateur", False), ("alice", False))


def test_the_audit_is_read_from_one_day_before_the_oldest_task_only(api):
    from app.models import AuditLog
    c, cid = api
    write(cid, "alice", "start")
    oldest = datetime.fromtimestamp(1700000100, timezone.utc)
    for age, expected in ((timedelta(hours=23), "alice"), (timedelta(hours=25), None)):      # horloges de Kaji et du nœud décalées : toléré jusqu'à un jour
        with Session(get_engine()) as db:
            db.query(AuditLog).filter(AuditLog.upid == START).update({"ts": oldest - age})
            db.commit()
        assert who(c, cid) == (expected, False)


@pytest.mark.parametrize("raw", [None, "", "OK", 12, {"upid": START}, "UPID:" + "x" * 300])
def test_only_an_upid_is_kept_from_a_proxmox_reply(raw):
    assert audit.task_upid(raw) is None and audit.task_upid(START) == START
