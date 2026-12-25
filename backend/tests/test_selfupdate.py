"""Mise à jour de Kaji côté backend : faux GitHub, faux dossier partagé avec l'hôte, faux envois. Refus, rôles, audit, absence de fuite."""
import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.healthreport as HR
import app.routers.kaji_update as R
import app.selfupdate as SU
from app.config import get_settings
from app.crypto import encrypt
from app.db import get_engine
from app.models import AdminUser, AuditLog, HealthReport, RestoreTest, SelfUpdate

PWD = "un-mot-de-passe-solide"
OLD, NEW = "a" * 40, "b" * 40
HOOK = "https://prod.teams.example.org/workflows/abc?sig=secret-sig-xyz"
GH: dict = {}


def _github(request: httpx.Request) -> httpx.Response:
    GH.setdefault("calls", []).append(request)
    if GH.get("down"):
        raise httpx.ConnectError("secret-interne")
    if GH.get("status"):
        return httpx.Response(GH["status"], json={"message": "secret-interne"})
    if "reply" in GH:
        return httpx.Response(200, json=GH["reply"])
    commits = [{"sha": "c" * 40, "commit": {"message": "feat: une chose\n\ndétail"}}, {"sha": "d" * 40, "commit": {"message": "Merge pull request #1"}},
               {"sha": NEW, "commit": {"message": "fix: <b>autre</b> chose"}}]
    return httpx.Response(200, json={"ahead_by": 3, "commits": commits})


@pytest.fixture
def lab(client, tmp_path, monkeypatch):
    GH.clear()
    (tmp_path / "demande").mkdir()
    (tmp_path / "etat").mkdir()
    (tmp_path / "etat/version").write_text(OLD + "\n")
    (tmp_path / "etat/service").write_text("ok\n")
    monkeypatch.setattr(get_settings(), "kaji_update_dir", str(tmp_path))
    monkeypatch.setattr(get_settings(), "kaji_update_check", True)
    monkeypatch.setattr(SU, "get_transport", lambda: httpx.MockTransport(_github))
    monkeypatch.setattr(R, "_last_check", float("-inf"))
    assert client.post("/api/auth/setup", json={"username": "admin", "password": PWD}).status_code == 201
    client.dir = tmp_path
    return client


def audits():
    with Session(get_engine()) as db:
        return [(a.action, a.status, a.detail) for a in db.scalars(select(AuditLog).order_by(AuditLog.id)).all() if a.action.startswith("kaji-update")]


def due(now=None):
    with Session(get_engine()) as db:
        return asyncio.run(SU.run_due(db, now))


def state(lab, **over):
    data = {"etat": "en_cours", "etape": "construction", "de": OLD, "vers": NEW, "debut": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "fin": "", **over}
    (lab.dir / "etat/etat.json").write_text(json.dumps(data))


def test_status_never_calls_github_and_a_check_lists_the_changes(lab):
    body = lab.get("/api/kaji-update").json()
    assert body["version"] == OLD and body["installed"] and body["available"] is None and "calls" not in GH
    body = lab.post("/api/kaji-update/check").json()
    assert body["available"] == 3 and body["latest"] == NEW
    assert body["changes"] == ["fix: <b>autre</b> chose", "feat: une chose"]                       # sans les fusions, du plus récent au plus ancien
    [request] = GH["calls"]
    assert str(request.url) == f"https://api.github.com/repos/Ek8Oxilive/kaji/compare/{OLD}...main"
    assert "authorization" not in request.headers and "cookie" not in request.headers
    assert lab.post("/api/kaji-update/check").status_code == 429 and len(GH["calls"]) == 1


@pytest.mark.parametrize("fault,code", [({"down": True}, "network"), ({"status": 403}, "rate_limit"), ({"status": 404}, "unknown_version"),
                                        ({"status": 500}, "reply"), ({"reply": {"ahead_by": "3"}}, "reply"), ({"reply": {"ahead_by": 1, "commits": [{"sha": "../x"}]}}, "reply")])
def test_github_failures_are_codes_without_any_reply_text(lab, fault, code):
    GH.update(fault)
    r = lab.post("/api/kaji-update/check")
    assert r.json()["error"] == code and r.json()["available"] is None
    assert "secret-interne" not in r.text


def test_the_server_switch_stops_every_request(lab, monkeypatch):
    monkeypatch.setattr(get_settings(), "kaji_update_check", False)
    assert lab.post("/api/kaji-update/check").status_code == 409
    assert due() is False and "calls" not in GH
    assert lab.get("/api/kaji-update").json()["check_allowed"] is False


def test_the_scheduled_check_runs_every_six_hours_and_after_an_update(lab):
    now = datetime.now(timezone.utc)
    assert due(now) and not due(now + timedelta(hours=5)) and due(now + timedelta(hours=7))
    (lab.dir / "etat/version").write_text(NEW)
    assert lab.get("/api/kaji-update").json()["available"] is None                                 # le résultat d'avant la mise à jour ne veut plus rien dire
    assert due(now + timedelta(hours=8))
    lab.put("/api/kaji-update/settings", json={"check_enabled": False, "notify": False})
    assert not due(now + timedelta(days=2)) and len(GH["calls"]) == 3


def test_without_a_known_version_nothing_leaves(lab):
    (lab.dir / "etat/version").write_text("$(reboot)")
    assert lab.get("/api/kaji-update").json()["version"] is None
    assert lab.post("/api/kaji-update/check").status_code == 409 and due() is False and "calls" not in GH


def channels():
    with Session(get_engine()) as db:
        for conn in (1, 2):                                                                        # même destinataire deux fois : un seul envoi
            db.add(HealthReport(conn_id=conn, enabled=False, lang="fr", email_enabled=True, smtp_host="smtp.example.org", mail_to="a@example.org", teams_enabled=True,
                                teams_url_enc=encrypt(get_settings().kaji_secret_key, HOOK)))
        db.commit()


def test_notification_uses_the_report_channels_once_and_at_most_daily(lab, monkeypatch):
    sent = []

    async def deliver(row, channel, subject, text):
        sent.append((channel, subject, text))
        return GH.get("delivery")

    monkeypatch.setattr(HR, "deliver", deliver)
    channels()
    now = datetime.now(timezone.utc)
    due(now)
    assert sent == []                                                                             # désactivée par défaut
    lab.put("/api/kaji-update/settings", json={"check_enabled": True, "notify": True})
    GH["delivery"] = "envoi échoué"
    due(now + timedelta(hours=7))
    assert len(sent) == 2                                                                         # échec : pas marqué comme prévenu
    del GH["delivery"]
    sent.clear()
    due(now + timedelta(hours=14))
    assert [c for c, _, _ in sent] == ["email", "teams"]
    assert "nouvelle version" in sent[0][1] and "- feat: une chose" in sent[0][2]
    sent.clear()
    due(now + timedelta(hours=21))
    assert sent == []                                                                             # même version : une seule fois
    GH["reply"] = {"ahead_by": 1, "commits": [{"sha": "e" * 40, "commit": {"message": "x"}}]}
    due(now + timedelta(hours=28))
    assert sent == []                                                                             # autre version, moins de 24 h après
    due(now + timedelta(hours=40))
    assert len(sent) == 2
    assert HOOK not in json.dumps(audits())


def test_start_drops_an_empty_request_and_audits(lab):
    r = lab.post("/api/kaji-update", json={"confirm": True, "ref": "$(reboot)", "repo": "http://ailleurs"})
    assert r.status_code == 200 and r.json()["request"] == "pending"
    assert (lab.dir / "demande/demande").read_bytes() == b""                                      # rien de ce qu'envoie le navigateur n'atteint l'hôte
    assert audits() == [("kaji-update-start", "started", "demande déposée")]
    assert lab.post("/api/kaji-update", json={"confirm": True}).status_code == 409


@pytest.mark.parametrize("body", [{}, {"confirm": False}])
def test_start_needs_confirm(lab, body):
    assert lab.post("/api/kaji-update", json=body).status_code == 400
    assert not (lab.dir / "demande/demande").exists() and audits()[0][:2] == ("kaji-update-start", "error")


@pytest.mark.parametrize("prepare", ["not-installed", "running", "busy"])
def test_start_is_refused_and_audited(lab, prepare):
    if prepare == "not-installed":
        (lab.dir / "etat/service").unlink()
    elif prepare == "running":
        state(lab)
    else:
        with Session(get_engine()) as db:
            db.add(RestoreTest(connection_id=1, source_vmid=101, node="enzo", storage="s", hold_seconds=60, created_by="x", status="running"))
            db.commit()
    assert lab.post("/api/kaji-update", json={"confirm": True}).status_code == 409
    assert not (lab.dir / "demande/demande").exists() and audits()[0][:2] == ("kaji-update-start", "error")


def test_an_ignored_request_and_a_dead_run_do_not_block_forever(lab):
    (lab.dir / "demande/demande").write_text("")
    past = time.time() - 600
    os.utime(lab.dir / "demande/demande", (past, past))
    state(lab, debut="2020-01-01T00:00:00Z")
    body = lab.get("/api/kaji-update").json()
    assert body["request"] == "ignored" and body["run"]["state"] == "interrompue"
    assert lab.post("/api/kaji-update", json={"confirm": True}).json()["request"] == "pending"


def test_only_known_values_of_the_state_file_are_returned(lab):
    state(lab, etat="reussie", de="secret-interne", fin="<script>", libre="secret-interne")
    run = lab.get("/api/kaji-update").json()["run"]
    assert run["state"] == "reussie" and run["from"] is None and run["finished_at"] is None and "libre" not in run
    state(lab, etat="secret-interne")
    assert lab.get("/api/kaji-update").json()["run"] is None
    (lab.dir / "etat/etat.json").write_text("{pas du json")
    assert lab.get("/api/kaji-update").json()["run"] is None


@pytest.mark.parametrize("role", ["operator", "viewer"])
@pytest.mark.parametrize("method,path", [("get", ""), ("post", ""), ("post", "/check"), ("put", "/settings")])
def test_administrators_only(lab, role, method, path):
    with Session(get_engine()) as db:
        db.scalars(select(AdminUser)).one().role = role
        db.commit()
    r = getattr(lab, method)(f"/api/kaji-update{path}", **({} if method == "get" else {"json": {"confirm": True, "check_enabled": True, "notify": True}}))
    assert r.status_code == 403
    assert not (lab.dir / "demande/demande").exists() and "calls" not in GH
    with Session(get_engine()) as db:
        assert db.get(SelfUpdate, 1) is None


def test_compose_gives_the_backend_no_socket_and_a_read_only_state():
    from pathlib import Path
    compose = (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text(encoding="utf-8")
    assert "docker.sock" not in compose and "./maj/etat:/maj/etat:ro" in compose and "./maj/demande:/maj/demande\n" in compose
