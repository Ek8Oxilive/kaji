"""Vieux snapshots (#638) : faux Proxmox strict (méthode et paramètres exacts), liste, taille, lectures impossibles, périmètre, alerte, fuites."""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.alerts as AL
import app.oldsnapshots as OS
from app.db import get_engine
from app.deps import get_client_factory
from app.main import app
from app.models import AdminUser, AlertEvent, AlertRule, UserScope
from app.proxmox import ProxmoxClient

PWD = "un-mot-de-passe-solide"
SECRET = "s3cr3t-value-xyz"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": SECRET}
NOW = datetime.now(timezone.utc)
ST: dict = {}
CALLS: list[str] = []
SENT: list[str] = []
CURRENT = {"name": "current", "description": "You are here!", "running": 1, "digest": "x"}
GIB = 1 << 30


def ago(days: float) -> int:
    return int((NOW - timedelta(days=days)).timestamp())


def guest(vmid, kind="qemu", node="n1", **over):
    return {"type": kind, "vmid": vmid, "name": f"m{vmid}", "node": node, "status": "running", **over}


def snap(name, days, **over):
    return {"name": name, "snaptime": 0 if days is None else ago(days), "description": "", **over}


def state():
    return {
        "res": [{"type": "node", "node": "n1", "status": "online"}, {"type": "node", "node": "n2", "status": "online"},
                guest(100), guest(101), guest(102, "lxc", "n2"), guest(103, node="n2"), guest(900, template=1)],
        "snaps": {100: [CURRENT], 101: [snap("vieux", 120, vmstate=1), snap("moyen", 45, vmstate=0), snap("neuf", 2), CURRENT],
                  102: [snap("avant", 31), CURRENT], 103: [snap("sansdate", None), {"name": "sanschamp"}, CURRENT]},
        "conf": {(101, "vieux"): {"memory": 2048, "vmstate": "local-lvm:vm-101-state-vieux"}},
        "content": {"local-lvm": [{"volid": "local-lvm:vm-101-disk-0", "size": 99 * GIB}, {"volid": "local-lvm:vm-101-state-vieux", "size": 4 * GIB}]},
        "rights": {"VM.Audit": 1},
    }


def _handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path.removeprefix("/api2/json")
    q = dict(request.url.params)
    CALLS.append(f"{request.method} {p}")
    parts = p.strip("/").split("/")
    ok = lambda data: httpx.Response(200, json={"data": data})      # noqa: E731
    if request.method != "GET":
        return httpx.Response(400, json={"data": None})
    if p == "/access/permissions" and q == {"path": "/vms"}:
        return httpx.Response(403, json={"data": None}) if ST["rights"] is None else ok({"/vms": ST["rights"]})
    if p == "/cluster/resources" and not q:
        return ok(ST["res"])
    if len(parts) == 5 and parts[0] == "nodes" and parts[4] == "snapshot" and not q:
        known = any(g.get("vmid") == int(parts[3]) and g["type"] == parts[2] and g["node"] == parts[1] for g in ST["res"])
        data = ST["snaps"].get(int(parts[3])) if known else None
        if isinstance(data, Exception):
            raise data
        return httpx.Response(data, json={"data": None, "message": SECRET}) if isinstance(data, int) else ok(data)
    if len(parts) == 5 and parts[2] == "qemu" and parts[4] == "config" and set(q) == {"snapshot"}:
        data = ST["conf"].get((int(parts[3]), q["snapshot"]))
        return httpx.Response(403, json={"data": None}) if data is None else ok(data)
    if len(parts) == 5 and parts[2] == "storage" and parts[4] == "content" and set(q) == {"content", "vmid"} and q["content"] == "images":
        data = ST["content"].get(parts[3])
        return httpx.Response(500, json={"data": None}) if data is None else ok(data)
    return httpx.Response(400, json={"data": None})


def factory(**kw):
    return ProxmoxClient(**kw, transport=httpx.MockTransport(_handler))


async def notifier(url, text, payload):
    SENT.append(text)
    return True


@pytest.fixture
def cid(client):
    ST.clear(); ST.update(state()); CALLS.clear(); SENT.clear(); AL._SNAPSHOTS.clear(); AL._BACKUPS.clear()
    app.dependency_overrides[get_client_factory] = lambda: factory
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    yield client.post("/api/connections", json=BODY).json()["id"]
    app.dependency_overrides.pop(get_client_factory, None)


def get(client, cid, **params):
    return client.get(f"/api/connections/{cid}/old-snapshots", params=params)


def names(r):
    return [(i["vmid"], i["snapshot"], i["age_days"]) for i in r["items"]]


def reads():
    return sum(c.endswith("/snapshot") for c in CALLS)


# ------------------------------------------------------------------ liste
def test_lists_old_snapshots_oldest_first(client, cid):
    r = get(client, cid)
    assert r.status_code == 200
    d = r.json()
    assert names(d) == [(101, "vieux", 120), (101, "moyen", 45), (102, "avant", 31)]
    assert d["items"][2] | {"date": None} == {"vmid": 102, "type": "lxc", "name": "m102", "node": "n2", "snapshot": "avant", "age_days": 31, "vmstate": False, "state": None, "date": None}
    assert datetime.fromisoformat(d["items"][0]["date"]).timestamp() == ago(120)
    assert d["days"] == 30 and d["total"] == 4 and d["read"] == 4 and d["complete"] and not d["blind"] and not d["hidden"] and d["unreadable"] == []
    assert reads() == 4 and all(c.startswith("GET ") for c in CALLS)                 # une requête par machine, le modèle n'est pas lu


def test_current_entry_and_undated_snapshots_are_not_counted_as_old(client, cid):
    d = get(client, cid, days=1).json()
    assert "current" not in {i["snapshot"] for i in d["items"] + d["undated"]}
    assert [(u["vmid"], u["snapshot"]) for u in d["undated"]] == [(103, "sansdate"), (103, "sanschamp")]
    assert 103 not in {i["vmid"] for i in d["items"]}


def test_threshold_is_adjustable_and_bounded(client, cid):
    assert len(get(client, cid, days=1).json()["items"]) == 4
    assert names(get(client, cid, days=46).json()) == [(101, "vieux", 120)]
    assert get(client, cid, days=0).status_code == 422 and get(client, cid, days=366).status_code == 422


def test_age_equal_to_the_threshold_is_not_old():
    data = {"guests": [guest(100)], "snaps": {100: [{"snapshot": "s", "time": ago(30), "vmstate": False}]}}
    exact = datetime.fromtimestamp(ago(30) + 30 * OS.DAY, timezone.utc)
    assert OS.old(data, 30, exact) == [] and len(OS.old(data, 30, exact + timedelta(seconds=1))) == 1


# ------------------------------------------------------------------ taille : seulement ce que Proxmox donne
def test_size_is_the_memory_state_volume_only(client, cid):
    d = {i["snapshot"]: i["state"] for i in get(client, cid).json()["items"]}
    assert d == {"vieux": {"bytes": 4 * GIB, "kind": "allocated"}, "moyen": None, "avant": None}
    assert sum(c.endswith("/config") for c in CALLS) == 1 and sum(c.endswith("/content") for c in CALLS) == 1


def test_really_used_space_wins_when_given(client, cid):
    ST["content"]["local-lvm"][1]["used"] = GIB
    assert get(client, cid).json()["items"][0]["state"] == {"bytes": GIB, "kind": "used"}
    ST["content"]["local-lvm"][1]["used"] = 0                    # des stockages renvoient 0 faute de mieux : ce n'est pas une place mesurée
    assert get(client, cid).json()["items"][0]["state"] == {"bytes": 4 * GIB, "kind": "allocated"}


@pytest.mark.parametrize("broken", [{"conf": {}}, {"conf": {(101, "vieux"): {"vmstate": "../x:y"}}}, {"conf": {(101, "vieux"): []}}, {"content": {}},
                                    {"content": {"local-lvm": [{"volid": "local-lvm:vm-101-disk-0", "size": 5}]}}, {"content": {"local-lvm": [{"volid": "local-lvm:vm-101-state-vieux"}]}}])
def test_unknown_size_is_never_invented(client, cid, broken):
    ST.update(broken)
    d = get(client, cid).json()
    assert d["items"][0]["snapshot"] == "vieux" and d["items"][0]["state"] is None and d["complete"]


# ------------------------------------------------------------------ lectures impossibles
def test_refused_machine_is_reported_not_declared_clean(client, cid):
    ST["snaps"][101] = 403
    r = get(client, cid)
    d = r.json()
    assert names(d) == [(102, "avant", 31)] and not d["complete"] and not d["blind"] and d["read"] == 3
    assert [(u["vmid"], u["node"]) for u in d["unreadable"]] == [(101, "n1")] and "Droits insuffisants" in d["unreadable"][0]["message"]
    assert SECRET not in r.text


def test_malformed_answer_is_unreadable(client, cid):
    ST["snaps"][101] = {"pas": "une liste"}
    assert [u["vmid"] for u in get(client, cid).json()["unreadable"]] == [101]


def test_offline_node_is_not_queried(client, cid):
    ST["res"][1]["status"] = "offline"
    d = get(client, cid).json()
    assert [(u["vmid"], u["message"]) for u in d["unreadable"]] == [(102, "Nœud hors ligne"), (103, "Nœud hors ligne")]
    assert not any("/nodes/n2/" in c for c in CALLS)


def test_silent_node_is_not_waited_for_each_machine(client, cid, monkeypatch):
    monkeypatch.setattr(OS, "PARALLEL", 1)
    ST["snaps"][102] = httpx.ReadTimeout("x")
    d = get(client, cid).json()
    assert [u["vmid"] for u in d["unreadable"]] == [102, 103] and reads() == 3


def test_nothing_readable_concludes_nothing(client, cid):
    ST["snaps"] = {v: 500 for v in ST["snaps"]}
    d = get(client, cid).json()
    assert d["blind"] and d["items"] == [] and d["read"] == 0 and len(d["unreadable"]) == 4


@pytest.mark.parametrize("rights", [None, {}, {"VM.Audit": 0}, {"VM.PowerMgmt": 1}])
def test_empty_machine_list_without_audit_right_is_blind(client, cid, rights):
    ST["res"], ST["rights"] = ST["res"][:2], rights              # Proxmox filtre la liste sans erreur
    d = get(client, cid).json()
    assert d["blind"] and d["hidden"] and not d["complete"]


def test_empty_cluster_with_audit_right_is_clean(client, cid):
    ST["res"] = ST["res"][:2]
    d = get(client, cid).json()
    assert d["complete"] and not d["blind"] and d["total"] == 0


def test_partial_visibility_is_said(client, cid):
    ST["rights"] = {}
    d = get(client, cid).json()
    assert d["hidden"] and not d["complete"] and not d["blind"] and len(d["items"]) == 3


def test_malformed_machine_list_is_an_error(client, cid):
    ST["res"] = {"x": 1}
    assert get(client, cid).status_code == 502


def test_time_budget_leaves_machines_unread_not_clean():
    async def px(path, /, **kw):
        return {"/vms": {"VM.Audit": 1}} if path == "/access/permissions" else [CURRENT]
    d = asyncio.run(OS.collect(px, [guest(100), guest(101)], budget=0))
    assert [u["message"] for u in d["unreadable"]] == [OS.TOO_LONG] * 2 and OS.blind(d)


def test_parallel_reads_are_bounded():
    running, peak = 0, 0

    async def px(path, /, **kw):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        running -= 1
        return [CURRENT]
    asyncio.run(OS.collect(px, [guest(v) for v in range(100, 140)]))
    assert peak == OS.PARALLEL


def test_hostile_names_are_cleaned(client, cid):
    ST["snaps"][100] = [snap("a\x00b" + "c" * 90, 90), "x", None, {"name": 5, "snaptime": "abc"}, CURRENT]
    d = get(client, cid).json()
    assert next(i for i in d["items"] if i["vmid"] == 100)["snapshot"] == "a b" + "c" * 37
    assert {"vmid": 100, "snapshot": "?"}.items() <= next(u for u in d["undated"] if u["vmid"] == 100).items()


def test_reader_can_list_but_restricted_account_cannot(client, cid):
    assert client.post("/api/kaji-users", json={"username": "petit", "password": PWD, "role": "viewer"}).status_code == 201
    client.post("/api/auth/logout")
    assert get(client, cid).status_code == 401
    client.post("/api/auth/login", json={"username": "petit", "password": PWD})
    assert get(client, cid).status_code == 200
    with Session(get_engine()) as db:
        db.add(UserScope(user_id=db.scalar(select(AdminUser.id).where(AdminUser.username == "petit")), conn_id=cid, vmid=101))
        db.commit()
    assert get(client, cid).status_code == 403


# ------------------------------------------------------------------ alerte
def rule(cid, **over):
    with Session(get_engine()) as db:
        db.add(AlertRule(**{**dict(conn_id=cid, name="Snapshots", kind="snapshot", threshold=30, minutes=5, enabled=True, created_by="admin", cursor=0), **over}))
        db.commit()


def run(minutes=0):
    with Session(get_engine()) as db:
        return [(o["subject"], o["state"]) for o in asyncio.run(AL.evaluate(db, factory, NOW + timedelta(minutes=minutes), notifier))]


def events():
    with Session(get_engine()) as db:
        return [(e.subject, e.status, e.value, e.detail) for e in db.scalars(select(AlertEvent).order_by(AlertEvent.id))]


def test_alert_fires_once_per_machine_and_resolves_after_deletion(client, cid):
    rule(cid)
    assert run() == []
    assert events() == [("VM 101", "pending", 120, "m101"), ("CT 102", "pending", 31, "m102")]        # l'âge du plus vieux
    assert run(5) == [("VM 101", "firing"), ("CT 102", "firing")]
    ST["snaps"][101] = [CURRENT]
    before = reads()
    assert run(9) == [] and reads() == before                    # pas de relecture avant 10 minutes
    assert run(10) == [("VM 101", "resolved")] and reads() == before + 4


def test_alert_reads_no_snapshot_without_a_snapshot_rule(client, cid):
    rule(cid, kind="node_offline", threshold=0)
    run()
    assert CALLS == ["GET /cluster/resources"]


@pytest.mark.parametrize("broken", [403, 500, {"x": 1}, httpx.ConnectError("x")])
def test_unread_machine_keeps_its_alert_and_is_signalled(client, cid, broken):
    rule(cid, minutes=1)
    run(); run(1)
    ST["snaps"][101] = broken
    assert run(12) == []
    assert run(14) == [("Lecture impossible", "firing")]
    assert {e[0]: e[1] for e in events()} == {"VM 101": "firing", "CT 102": "firing", "Lecture impossible": "firing"}
    assert events()[-1][3] == "1 machine(s) non lue(s)"
    ST["snaps"][101] = [CURRENT]
    assert sorted(run(16)) == [("Lecture impossible", "resolved"), ("VM 101", "resolved")]


def test_offline_node_does_not_resolve_its_machines(client, cid):
    rule(cid, minutes=1)
    run(); run(1)
    ST["res"][1]["status"] = "offline"
    run(12); run(14)
    assert {e[0]: e[1] for e in events()}["CT 102"] == "firing"


def test_unread_machine_does_not_start_firing(client, cid):
    rule(cid, minutes=15)
    run()
    ST["snaps"][101] = 500
    run(11)
    assert ("VM 101", "firing") not in run(16) and {e[0]: e[1] for e in events()}["VM 101"] == "pending"


def test_machine_vanished_from_a_filtered_list_keeps_its_alert(client, cid):
    rule(cid, minutes=1)
    run(); run(1)
    ST["res"] = [r for r in ST["res"] if r.get("vmid") != 101]
    ST["rights"] = {}                                            # droit perdu : la machine est peut-être seulement cachée
    run(12)
    assert run(24) == [("Lecture impossible", "firing")] and events()[-1][3] == "droits du jeton insuffisants"
    assert {e[0]: e[1] for e in events()}["VM 101"] == "firing"
    ST["rights"] = {"VM.Audit": 1}                               # liste sûre : la machine a vraiment disparu
    assert sorted(run(36)) == [("Lecture impossible", "resolved"), ("VM 101", "resolved")]


def test_failed_collection_touches_no_machine_alert(client, cid, monkeypatch):
    rule(cid, minutes=1)
    run(); run(1)

    async def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(OS, "collect", boom)
    run(12)
    assert run(14) == [("Lecture impossible", "firing")]
    assert {e[0]: e[1] for e in events()} == {"VM 101": "firing", "CT 102": "firing", "Lecture impossible": "firing"}


def test_undated_snapshot_never_alerts(client, cid):
    rule(cid, minutes=1, threshold=1)
    run(); run(1)
    assert "VM 103" not in {e[0] for e in events()}


def test_backup_and_snapshot_rules_keep_their_own_labels(client, cid):
    rule(cid, minutes=1)
    rule(cid, kind="backup", name="Sauvegardes", threshold=7, minutes=1)              # stockages non servis ici : illisibles
    run()
    assert [(e[0], e[3]) for e in events()] == [("VM 101", "m101"), ("CT 102", "m102"), ("Lecture impossible", None)]


def test_messages_name_the_age_and_never_a_percentage(client, cid):
    client.post(f"/api/connections/{cid}/alerts/rules", json={"name": "Vieux", "kind": "snapshot", "threshold": 30, "minutes": 1, "webhook_url": "https://exemple.fr/x"})
    run(); run(1)
    assert SENT[0] == "[Kaji] ALERTE Vieux : VM 101 : snapshot vieux de 120 j (maximum 30 j)"
    ST["snaps"][101] = [CURRENT]; ST["snaps"][103] = 500
    run(12); run(14)
    assert "[Kaji] RÉSOLU Vieux : VM 101 : plus de vieux snapshot" in SENT and any("illisibles" in t for t in SENT) and not any("%" in t for t in SENT)


def test_rule_bounds(client, cid):
    def create(**over):
        return client.post(f"/api/connections/{cid}/alerts/rules", json={"name": "Snapshots", "kind": "snapshot", "threshold": 30, **over}).status_code
    assert create() == 201 and create(threshold=1) == 201 and create(threshold=365) == 201
    assert create(threshold=0) == 422 and create(threshold=366) == 422
