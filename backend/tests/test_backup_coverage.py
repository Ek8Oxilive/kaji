"""VM et conteneurs sans sauvegarde récente (#625) : faux Proxmox strict (méthode et paramètres exacts), liste, périmètre, alerte, fuites."""
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.alerts as AL
from app.db import get_engine
from app.deps import get_client_factory
from app.main import app
from app.models import AlertEvent, AlertRule, UserScope, AdminUser
from app.proxmox import ProxmoxClient

PWD = "un-mot-de-passe-solide"
SECRET = "s3cr3t-value-xyz"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": SECRET}
NOW = datetime.now(timezone.utc)
ST: dict = {}
CALLS: list[str] = []
SENT: list[str] = []


def ago(days: float) -> int:
    return int((NOW - timedelta(days=days)).timestamp())


def guest(vmid, kind="qemu", node="n1", **over):
    return {"type": kind, "vmid": vmid, "name": f"m{vmid}", "node": node, "status": "running", **over}


def vz(vmid, days, kind="qemu", storage="nas"):
    ext = "vma.zst" if kind == "qemu" else "tar.zst"
    return {"volid": f"{storage}:backup/vzdump-{kind}-{vmid}-2026_01_01-00_00_00.{ext}", "content": "backup", "vmid": vmid, "ctime": ago(days)}


def state():
    return {
        "res": [{"type": "node", "node": "n1", "status": "online"}, {"type": "node", "node": "n2", "status": "online"},
                guest(100), guest(101), guest(102, "lxc", "n2"), guest(103, node="n2"), guest(900, template=1)],
        "storages": {"n1": [{"storage": "nas", "shared": 1, "active": 1, "enabled": 1}, {"storage": "local", "shared": 0, "active": 1, "enabled": 1}],
                     "n2": [{"storage": "nas", "shared": 1, "active": 1, "enabled": 1}, {"storage": "local", "shared": 0, "active": 1, "enabled": 1},
                            {"storage": "off", "shared": 0, "active": 0, "enabled": 0}]},
        "content": {("n1", "nas"): [vz(100, 1), vz(101, 30), vz(101, 12), vz(900, 1)], ("n1", "local"): [],
                    ("n2", "local"): [{"volid": "local:backup/ct/102/2026-01-01T00:00:00Z", "vmid": 102, "ctime": ago(2)}]},
        "notin": [{"vmid": 103, "type": "qemu"}],
        "rights": {"vms": ["VM.Audit", "VM.Backup"], "storage": ["Datastore.Allocate"]},
    }


def _handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path.removeprefix("/api2/json")
    q = dict(request.url.params)
    CALLS.append(f"{request.method} {p}")
    if request.method != "GET":
        return httpx.Response(400, json={"data": None})
    parts = p.strip("/").split("/")
    if p == "/access/permissions" and set(q) == {"path"}:
        if q["path"] == "/storage":                              # la racine : ce qui dit si la liste des stockages est complète
            return httpx.Response(200, json={"data": {q["path"]: ST["rights"].get("root", {})}})
        held = ST["rights"].get(q["path"].split("/")[1], [])
        return httpx.Response(200, json={"data": {q["path"]: {name: 1 for name in held}}})
    if p == "/cluster/resources" and not q:
        return httpx.Response(200, json={"data": ST["res"]})
    if p == "/cluster/backup-info/not-backed-up" and not q:
        return httpx.Response(403 if ST.get("notin") is None else 200, json={"data": ST.get("notin")})
    if parts[:1] == ["nodes"] and parts[2:] == ["storage"] and q == {"content": "backup"}:
        return httpx.Response(200, json={"data": ST["storages"][parts[1]]})
    if parts[:1] == ["nodes"] and len(parts) == 5 and parts[4] == "content" and q == {"content": "backup"}:
        data = ST["content"].get((parts[1], parts[3]))
        return httpx.Response(500 if data is None else 200, json={"data": data, "message": SECRET})
    return httpx.Response(400, json={"data": None})


def factory(**kw):
    return ProxmoxClient(**kw, transport=httpx.MockTransport(_handler))


async def notifier(url, text, payload):
    SENT.append(text)
    return True


@pytest.fixture
def cid(client):
    ST.clear(); ST.update(state()); CALLS.clear(); SENT.clear(); AL._BACKUPS.clear()
    app.dependency_overrides[get_client_factory] = lambda: factory
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    yield client.post("/api/connections", json=BODY).json()["id"]
    app.dependency_overrides.pop(get_client_factory, None)


def get(client, cid, **params):
    return client.get(f"/api/connections/{cid}/backup-coverage", params=params)


def summary(r):
    return {i["vmid"]: (i["status"], i["age_days"], i["in_job"]) for i in r.json()["items"]}


def test_lists_guests_without_recent_backup(client, cid):
    r = get(client, cid)
    assert r.status_code == 200
    assert summary(r) == {101: ("old", 12, True), 103: ("none", None, False)}        # 100 récente, 102 (PBS) récente, 900 modèle
    assert r.json()["total"] == 4 and r.json()["complete"] and r.json()["days"] == 7
    assert CALLS.count("GET /nodes/n1/storage/nas/content") + CALLS.count("GET /nodes/n2/storage/nas/content") == 1     # partagé : lu une fois
    assert "GET /nodes/n2/storage/off/content" not in CALLS


def test_threshold_is_adjustable_and_bounded(client, cid):
    assert 101 not in summary(get(client, cid, days=13)) and 101 in summary(get(client, cid, days=11))
    assert 102 in summary(get(client, cid, days=1))
    assert get(client, cid, days=0).status_code == 422 and get(client, cid, days=366).status_code == 422


def test_reused_vmid_of_other_type_does_not_count(client, cid):
    ST["content"][("n1", "nas")] = [vz(100, 1, "lxc")]
    assert summary(get(client, cid))[100][0] == "none"


def test_unreadable_storage_and_offline_node_are_reported_without_leak(client, cid):
    del ST["content"][("n2", "local")]
    ST["res"].append({"type": "node", "node": "n3", "status": "offline"})
    r = get(client, cid)
    assert not r.json()["complete"] and SECRET not in r.text
    assert {(u["node"], u["storage"]) for u in r.json()["unreadable"]} == {("n2", "local"), ("n3", None)}


def test_shared_storage_falls_back_to_the_other_node(client, cid):
    ST["content"][("n2", "nas")] = ST["content"].pop(("n1", "nas"))
    r = get(client, cid)
    assert r.json()["complete"] and 100 not in summary(r)


def test_job_coverage_unknown_when_refused(client, cid):
    ST["notin"] = None
    assert summary(get(client, cid))[103] == ("none", None, None)


def test_restricted_account_sees_only_its_machines(client, cid):
    assert client.post("/api/kaji-users", json={"username": "petit", "password": PWD, "role": "viewer"}).status_code == 201
    with Session(get_engine()) as db:
        uid = db.scalar(select(AdminUser.id).where(AdminUser.username == "petit"))
        db.add(UserScope(user_id=uid, conn_id=cid, vmid=101))
        db.commit()
    del ST["content"][("n2", "local")]
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"username": "petit", "password": PWD}).status_code == 200
    r = get(client, cid)
    assert [i["vmid"] for i in r.json()["items"]] == [101] and r.json()["total"] == 1
    assert r.json()["unreadable"] == [] and not r.json()["complete"]
    assert client.get(f"/api/connections/{cid + 1}/backup-coverage").status_code == 403


# ------------------------------------------------------------------ alerte
def rule(cid, **over):
    with Session(get_engine()) as db:
        r = AlertRule(**{**dict(conn_id=cid, name="Sauvegardes", kind="backup", threshold=7, minutes=5, enabled=True, created_by="admin", cursor=0), **over})
        db.add(r)
        db.commit()
        return r.id


def run(minutes=0):
    with Session(get_engine()) as db:
        return asyncio.run(AL.evaluate(db, factory, NOW + timedelta(minutes=minutes), notifier))


def events():
    with Session(get_engine()) as db:
        return [(e.subject, e.status, e.value, e.detail) for e in db.scalars(select(AlertEvent).order_by(AlertEvent.subject))]


def test_alert_fires_and_resolves_after_a_new_backup(client, cid):
    rule(cid)
    run()
    assert events() == [("VM 101", "pending", 12, "m101"), ("VM 103", "pending", 0, "m103")]
    assert {o["subject"] for o in run(5)} == {"VM 101", "VM 103"}
    ST["content"][("n1", "nas")].append(vz(103, 0))
    assert run(6) == []                                        # en cache : pas de relecture avant 10 minutes
    assert [(o["subject"], o["state"]) for o in run(11)] == [("VM 103", "resolved")]


def test_alert_reads_nothing_when_no_backup_rule(client, cid):
    rule(cid, kind="node_offline", threshold=0)
    run()
    assert CALLS == ["GET /cluster/resources"]


@pytest.mark.parametrize("broken", [{"content": {}}, {"rights": {"vms": ["VM.Audit"], "storage": ["Datastore.Audit"]}}])
def test_blind_read_is_signalled_without_touching_machine_alerts(client, cid, broken):
    rule(cid, minutes=1)
    run(); run(1)
    before = events()
    ST.update(broken)
    run(20)
    assert [o["subject"] for o in run(22)] == ["Lecture impossible"]
    assert [e for e in events() if e[0] != "Lecture impossible"] == before
    ST.update(state())
    assert [(o["subject"], o["state"]) for o in run(40)] == [("Lecture impossible", "resolved")]


def test_partial_read_accuses_no_machine_but_still_resolves(client, cid):
    """Un stockage en panne ou un nœud hors ligne : « pas vue » ne veut pas dire « aucune sauvegarde »."""
    rule(cid, minutes=1)
    run(); run(1)                                              # 101 (ancienne) et 103 (aucune) déclenchées
    del ST["content"][("n2", "local")]                         # la seule sauvegarde de 102 devient illisible
    ST["content"][("n1", "nas")].append(vz(103, 0))
    run(20)
    assert [(o["subject"], o["state"]) for o in run(22)] == [("Lecture impossible", "firing")]
    assert [(s, st) for s, st, _, _ in events()] == [("Lecture impossible", "firing"), ("VM 101", "firing"), ("VM 103", "resolved")]
    assert not any("CT 102" in t for t in SENT)


def test_rights_hiding_backups_are_reported(client, cid):
    ST["rights"] = {"vms": ["VM.Audit"], "storage": ["Datastore.Audit", "Datastore.AllocateSpace"]}
    r = get(client, cid).json()
    assert not r["complete"] and all("Droits insuffisants" in u["message"] for u in r["unreadable"])
    ST["rights"] = {"vms": ["VM.Backup"], "storage": ["Datastore.AllocateSpace"]}
    assert get(client, cid).json()["complete"]


def test_alert_rule_bounds(client, cid):
    def create(**over):
        return client.post(f"/api/connections/{cid}/alerts/rules", json={"name": "Sauvegardes", "kind": "backup", "threshold": 7, **over}).status_code
    assert create() == 201 and create(threshold=365) == 201
    assert create(threshold=0) == 422 and create(threshold=366) == 422
    assert client.post(f"/api/connections/{cid}/alerts/rules", json={"name": "CPU", "kind": "cpu", "threshold": 101}).status_code == 422
    run(); run(5)
    ev = client.get(f"/api/connections/{cid}/alerts/events").json()
    assert ev and {e["kind"] for e in ev} == {"backup"}


# ------------------------------------------------------------------ aucun stockage de sauvegarde visible
def no_storage(root):
    """Proxmox filtre la liste des stockages sans 403 : vide pour un jeton sans droit, vide aussi s'il n'y en a aucun."""
    ST["storages"] = {"n1": [], "n2": []}
    ST["rights"] = {"vms": ["VM.Audit", "VM.Backup"], "storage": [], "root": root}


@pytest.mark.parametrize("root", [{}, {"Datastore.Allocate": 1}, {"Datastore.Audit": 0}, {"Datastore.AllocateSpace": 0}])
def test_no_visible_storage_accuses_no_machine(client, cid, root):
    no_storage(root)                                             # droits absents, insuffisants ou non propagés : des stockages peuvent être cachés
    r = get(client, cid).json()
    assert r["items"] == [] and r["blind"] and not r["complete"] and not r["no_storage"]


@pytest.mark.parametrize("priv", ["Datastore.Audit", "Datastore.AllocateSpace"])
def test_cluster_really_without_backup_storage_is_said(client, cid, priv):
    no_storage({priv: 1})
    r = get(client, cid).json()
    assert r["no_storage"] and not r["blind"] and r["complete"]
    assert {i["vmid"]: i["status"] for i in r["items"]} == {100: "none", 101: "none", 102: "none", 103: "none"}


def test_no_visible_storage_alerts_unreadable_only(client, cid):
    rule(cid, minutes=1)
    no_storage({})
    run(); run(1)
    assert [e[0] for e in events()] == ["Lecture impossible"]


def test_blind_page_lists_no_machine(client, cid):
    ST["rights"] = {"vms": ["VM.Audit"], "storage": ["Datastore.Audit"]}
    r = get(client, cid).json()
    assert r["items"] == [] and r["blind"] and not r["complete"]


def test_offline_node_is_not_taken_for_a_cluster_without_storage(client, cid):
    no_storage({"Datastore.Audit": 1})                           # le stockage est peut-être sur le nœud éteint
    ST["res"].append({"type": "node", "node": "n3", "status": "offline"})
    r = get(client, cid).json()
    assert r["items"] == [] and r["blind"] and not r["no_storage"]


def test_notice_lives_on_the_backups_page_not_the_dashboard():
    src = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages"
    assert "BackupCoverage" not in (src / "Dashboard.tsx").read_text(encoding="utf-8")
    assert '{tab !== "coverage" && <BackupCoverageNotice ' in (src / "Sauvegardes.tsx").read_text(encoding="utf-8")
