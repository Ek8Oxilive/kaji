"""Supervision par Zabbix (#639) : jeton dédié, route de lecture seule, mesures en cache, données illisibles ou trop vieilles, modèle Zabbix. Faux Proxmox strict (GET seuls)."""
import asyncio
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.alerts as AL
import app.monitoring as M
import app.routers.monitoring as RM
from app import audit
from app.db import get_engine
from app.deps import get_base_client_factory
from app.main import app
from app.models import AlertEvent, AlertRule, AuditLog, MonitoringToken
from app.proxmox import ProxmoxClient

PWD = "un-mot-de-passe-solide"
SECRET = "s3cr3t-value-xyz"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": SECRET}
URL = "/api/monitoring/status"
CEPH_OK = {"health": {"status": "HEALTH_OK", "checks": {}}, "osdmap": {"num_osds": 3, "num_up_osds": 3, "num_in_osds": 3}, "monmap": {"num_mons": 3}, "quorum_names": ["a", "b", "c"]}
ST: dict = {}
CALLS: list[str] = []
DOWN: set[str] = set()


def state():
    now = datetime.now(timezone.utc)
    return {
        "nodes": [{"node": "n1", "status": "online"}, {"node": "n2", "status": "online"}],
        "status": [{"type": "cluster", "name": "lab", "quorate": 1, "nodes": 2, "version": 3}, {"type": "node", "name": "n1", "online": 1}, {"type": "node", "name": "n2", "online": 1}],
        "ceph": {"cluster": "absent", "n1": "absent", "n2": "absent"},
        "res": [{"type": "node", "node": "n1", "status": "online"}, {"type": "node", "node": "n2", "status": "online"},
                {"type": "qemu", "vmid": 100, "name": "nom-secret-vm", "node": "n1"}, {"type": "lxc", "vmid": 101, "name": "ct", "node": "n2"}],
        "content": [{"volid": "nas:backup/vzdump-qemu-100-2026_01_01-00_00_00.vma.zst", "vmid": 100, "ctime": int((now - timedelta(days=3)).timestamp())}],
        "vms": {"VM.Audit": 1, "VM.Backup": 1}, "storage": {"Datastore.Allocate": 1},
    }


def _handler(request: httpx.Request) -> httpx.Response:
    p, q = request.url.path.removeprefix("/api2/json"), dict(request.url.params)
    CALLS.append(f"{request.method} {p}")
    if request.url.host in DOWN:
        raise httpx.ConnectError("refusé", request=request)
    if request.method != "GET":
        return httpx.Response(400, json={"data": None})
    if ST.get("fail") and p.startswith(ST["fail"]):
        return httpx.Response(ST.get("code", 500), json={"data": None, "message": SECRET})
    parts = p.strip("/").split("/")
    ceph = "cluster" if p == "/cluster/ceph/status" else parts[1] if parts[0] == "nodes" and parts[2:] == ["ceph", "status"] else None
    if ceph and not q:
        v = ST["ceph"][ceph]
        if v == "absent":
            return httpx.Response(500, json={"data": None, "message": "binary not installed: /usr/bin/ceph-mon"})
        return httpx.Response(v, json={"data": None}) if isinstance(v, int) else httpx.Response(200, json={"data": v})
    if p == "/access/permissions" and set(q) == {"path"}:
        return httpx.Response(200, json={"data": {q["path"]: ST["vms"] if q["path"] == "/vms" else ST["storage"]}})
    simple = {"/nodes": "nodes", "/cluster/status": "status", "/cluster/resources": "res"}
    if p in simple and not q:
        return httpx.Response(200, json={"data": ST[simple[p]]})
    if q == {"content": "backup"} and parts[2:] == ["storage"]:
        return httpx.Response(200, json={"data": [{"storage": "nas", "shared": 1, "active": 1, "enabled": 1}]})
    if q == {"content": "backup"} and parts[2:] == ["storage", "nas", "content"]:
        return httpx.Response(200, json={"data": ST["content"]})
    return httpx.Response(400, json={"data": None})


@pytest.fixture
def cid(client):
    ST.clear(); ST.update(state()); CALLS.clear(); DOWN.clear()
    M.reset(); RM.READS.reset(); RM.FAILURES.reset(); AL.LAST_EVALUATED.clear(); audit._REFUSALS.clear(); audit._REFUSAL_USER.clear()
    app.dependency_overrides[get_base_client_factory] = lambda: lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler))
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    yield client.post("/api/connections", json=BODY).json()["id"]
    app.dependency_overrides.pop(get_base_client_factory, None)
    M.reset()


@pytest.fixture
def token(client, cid):
    r = client.post("/api/monitoring/tokens", json={"name": "zabbix"})
    assert r.status_code == 201
    return r.json()["token"]


def read(client, token, **params):
    client.cookies.clear()                                       # comme Zabbix : aucune session
    return client.get(URL, params=params, headers={"Authorization": f"Bearer {token}"})


def lab(r):
    assert r.status_code == 200, r.text
    return r.json()["connections"][0]


def age(store, **delta):
    for snap in store.values():
        snap.at -= timedelta(**delta)


# ------------------------------------------------------------------ jeton

def test_closed_without_any_token(client, cid):
    assert client.get(URL).status_code == 401                    # même un administrateur connecté : seul un jeton de supervision ouvre la route
    assert client.get(URL, headers={"Authorization": f"Bearer {M.new_token()}"}).status_code == 401
    assert not CALLS


@pytest.mark.parametrize("header", ["", "Bearer", "Bearer ", "Bearer kajimon_faux", "Basic {t}", "{t}", "Bearer {t}x", "Bearer x{t}", "Bearer " + "kajimon_" + "a" * 5000])
def test_wrong_tokens_are_refused(client, token, header):
    client.cookies.clear()
    r = client.get(URL, headers={"Authorization": header.format(t=token)})
    assert r.status_code == 401 and token not in r.text and not CALLS


def test_token_in_the_address_is_refused(client, token):
    client.cookies.clear()
    for name in ("token", "access_token", "authorization"):
        assert client.get(URL, params={name: token}).status_code == 401


def test_the_token_opens_no_other_route(client, cid, token):
    client.cookies.clear()
    h = {"Authorization": f"Bearer {token}"}
    paths = [(m.upper(), p) for p, item in app.openapi()["paths"].items() for m in item if m in ("get", "post", "put", "delete") and p != URL and "monitoring" in p or p in ("/api/audit", "/api/connections")]
    assert len(paths) >= 4
    for method, path in {*paths, ("GET", f"/api/connections/{cid}/nodes")}:
        if method in ("GET", "POST", "DELETE"):
            assert client.request(method, path.replace("{token_id}", "1"), headers=h).status_code == 401, path
    client.cookies.set("kaji_session", token)                     # ni comme session
    assert client.get("/api/connections").status_code == 401


def test_only_the_hash_is_stored_and_the_secret_is_shown_once(client, token):
    with Session(get_engine()) as db:
        row = db.scalars(select(MonitoringToken)).one()
        assert row.token_hash == M.digest(token) and token not in str(vars(row))
        assert not [a for a in db.scalars(select(AuditLog)) if token in f"{a.target}{a.detail}"]
        assert [a.action for a in db.scalars(select(AuditLog))].count("monitoring-token-create") == 1
    listed = client.get("/api/monitoring/tokens")
    assert token not in listed.text and M.digest(token) not in listed.text
    assert listed.json()["tokens"][0]["name"] == "zabbix" and listed.json()["tokens"][0]["last_used_at"] is None
    assert token.startswith("kajimon_") and len(token) > 45


def test_revoked_token_stops_working(client, token):
    tid = client.get("/api/monitoring/tokens").json()["tokens"][0]["id"]
    assert client.delete(f"/api/monitoring/tokens/{tid}").status_code == 400          # confirmation exigée
    other = client.post("/api/monitoring/tokens", json={"name": "autre"}).json()["token"]
    assert client.delete(f"/api/monitoring/tokens/{tid}?confirm=true").status_code == 200
    assert client.delete(f"/api/monitoring/tokens/{tid}?confirm=true").status_code == 404
    assert read(client, token).status_code == 401
    assert read(client, other).status_code == 200                                     # l'autre jeton n'est pas touché


def test_token_management_is_for_admins(client, token):
    client.post("/api/kaji-users", json={"username": "lecteur", "password": PWD, "role": "viewer"})
    client.cookies.clear()
    assert client.get("/api/monitoring/tokens").status_code == 401
    client.post("/api/auth/login", json={"username": "lecteur", "password": PWD})
    assert client.get("/api/monitoring/tokens").status_code == 403
    assert client.post("/api/monitoring/tokens", json={"name": "pirate"}).status_code == 403
    assert client.delete("/api/monitoring/tokens/1?confirm=true").status_code == 403


def test_names_and_number_of_tokens_are_bounded(client, token):
    for bad in ("", "  a ", "x" * 65, "a\nb-c", "a\u202eabc"):
        assert client.post("/api/monitoring/tokens", json={"name": bad}).status_code == 422, bad
    assert client.post("/api/monitoring/tokens", json={"name": "zabbix"}).status_code == 409
    for n in range(4):
        assert client.post("/api/monitoring/tokens", json={"name": f"jeton {n}"}).status_code == 201
    assert client.post("/api/monitoring/tokens", json={"name": "de trop"}).status_code == 409


def test_reads_are_limited_per_token(client, token):
    codes = [read(client, token).status_code for _ in range(31)]
    assert codes == [200] * 30 + [429]


def test_failures_are_limited_but_never_lock_the_real_token_out(client, token):
    client.cookies.clear()
    bad = [client.get(URL, headers={"Authorization": "Bearer kajimon_faux"}).status_code for _ in range(22)]
    assert bad == [401] * 20 + [429] * 2
    assert read(client, token).status_code == 200
    with Session(get_engine()) as db:
        rows = [a for a in db.scalars(select(AuditLog)) if a.action == "monitoring-refused"]
    assert len(rows) == 1 and "kajimon_" not in f"{rows[0].target}{rows[0].detail}"       # une ligne par minute, sans le jeton présenté


# ------------------------------------------------------------------ contenu

def test_healthy_cluster(client, cid, token):
    r = read(client, token)
    c = lab(r)
    assert c["id"] == cid and c["name"] == "lab"
    assert (c["nodes"]["state"], c["nodes"]["total"], c["nodes"]["online"], c["nodes"]["offline"]) == ("ok", 2, 2, 0)
    assert (c["quorum"]["state"], c["quorum"]["quorate"]) == ("ok", True)
    assert c["ceph"]["state"] == "absent" and c["ceph"]["health"] is None
    assert (c["backups"]["state"], c["backups"]["machines"], c["backups"]["missing"], c["backups"]["missing_ids"]) == ("ok", 2, 1, ["CT 101"])
    assert c["alerts"]["state"] == "no_rules"
    assert c["nodes"]["measured_at"] and c["nodes"]["age"] < 5
    assert r.json()["nodes"] == [{"key": f"{cid}/{n}", "connection_id": cid, "connection": "lab", "node": n, "status": "online"} for n in ("n1", "n2")]
    assert all(call.startswith("GET ") for call in CALLS)


def test_nothing_private_in_the_answer(client, token):
    ST["ceph"]["cluster"] = {**CEPH_OK, "health": {"status": "HEALTH_WARN", "checks": {"OSD_DOWN": {"severity": "HEALTH_WARN", "summary": {"message": "détail interne"}}}}}
    text = read(client, token).text
    for word in (SECRET, "10.0.0.5", "kaji@pve", "nom-secret-vm", "détail interne", token):
        assert word not in text
    assert "OSD_DOWN" in text


def test_backup_threshold_is_given_by_the_reader(client, token):
    assert lab(read(client, token, backup_days=2))["backups"]["missing_ids"] == ["VM 100", "CT 101"]
    assert lab(read(client, token, backup_days=30))["backups"]["missing"] == 1
    assert read(client, token, backup_days=0).status_code == 422 and read(client, token, backup_days=366).status_code == 422


def test_offline_node_and_lost_quorum(client, token):
    ST["nodes"][1]["status"] = "offline"
    ST["status"][0]["quorate"] = 0
    r = read(client, token)
    c = lab(r)
    assert c["nodes"]["online"] == 1 and c["nodes"]["offline"] == 1 and c["quorum"] | {"measured_at": 0, "age": 0} == {"state": "ok", "quorate": False, "measured_at": 0, "age": 0}
    assert [n["status"] for n in r.json()["nodes"]] == ["online", "offline"]


def test_unknown_node_status_is_not_online(client, token):
    ST["nodes"][1]["status"] = "bizarre"
    r = read(client, token)
    assert lab(r)["nodes"]["online"] == 1 and lab(r)["nodes"]["offline"] == 0
    assert r.json()["nodes"][1]["status"] == "unknown"


def test_single_node_has_no_quorum_to_lose(client, token):
    ST["status"] = [{"type": "node", "name": "n1", "online": 1}]
    assert lab(read(client, token))["quorum"]["state"] == "single"
    M.reset(); ST["status"] = []
    assert lab(read(client, token))["quorum"]["state"] == "unreadable"


def test_quorum_not_given_is_unreadable(client, token):
    del ST["status"][0]["quorate"]
    c = lab(read(client, token))
    assert c["quorum"]["state"] == "unreadable" and c["quorum"]["quorate"] is None


@pytest.mark.parametrize("answers,expected,health", [
    ({"cluster": CEPH_OK}, "ok", "HEALTH_OK"),
    ({"n2": CEPH_OK}, "ok", "HEALTH_OK"),                                              # le nœud interrogé n'a pas Ceph (témoin), un autre l'a
    ({"cluster": {**CEPH_OK, "health": {"status": "HEALTH_ERR"}}}, "ok", "HEALTH_ERR"),
    ({"cluster": {"health": {}}}, "unreadable", None),                                 # santé inconnue : jamais « saine »
    ({"cluster": 500}, "unreadable", None),                                            # en panne, pas « absent »
    ({"n2": 500}, "unreadable", None),                                                 # un nœud muet empêche de conclure « absent »
    ({"cluster": 403}, "unreadable", None),
    ({}, "absent", None),
])
def test_ceph_absent_is_not_ceph_broken(client, token, answers, expected, health):
    ST["ceph"].update(answers)
    c = lab(read(client, token))["ceph"]
    assert (c["state"], c["health"]) == (expected, health)


def test_absent_ceph_is_not_asked_again_every_minute(client, token):
    read(client, token)
    age(M._STATE, minutes=2); CALLS.clear()
    assert lab(read(client, token))["ceph"]["state"] == "absent"
    assert "GET /nodes" in CALLS and not [c for c in CALLS if "ceph" in c]


def test_ceph_refused_is_not_asked_to_every_node(client, token):
    ST["ceph"].update(cluster=403, n1=CEPH_OK)
    assert lab(read(client, token))["ceph"]["state"] == "unreadable"
    assert [c for c in CALLS if "ceph" in c] == ["GET /cluster/ceph/status"]


# ------------------------------------------------------------------ illisible, trop vieux

def test_ceph_is_not_asked_when_the_cluster_is_silent(client, token):
    DOWN.add("10.0.0.5")
    assert lab(read(client, token))["ceph"]["state"] == "unreadable"
    assert "GET /nodes" in CALLS and not [c for c in CALLS if "ceph" in c]


def test_unreachable_connection_is_never_ok_and_does_not_hide_the_others(client, token):
    other = client.post("/api/connections", json={**BODY, "name": "coupé", "host": "10.0.0.9"}).json()["id"]
    DOWN.add("10.0.0.9")
    r = read(client, token)
    c = next(c for c in r.json()["connections"] if c["id"] == other)
    assert {k: c[k]["state"] for k in ("nodes", "quorum", "ceph", "backups")} == dict.fromkeys(("nodes", "quorum", "ceph", "backups"), "unreadable")
    assert all(v is None for k in ("nodes", "quorum", "ceph", "backups") for n, v in c[k].items() if n not in ("state", "measured_at", "age"))
    assert lab(r)["nodes"]["state"] == "ok"


def test_known_nodes_stay_listed_as_unknown_when_the_cluster_goes_silent(client, token):
    read(client, token)
    DOWN.add("10.0.0.5"); age(M._STATE, minutes=2)
    r = read(client, token)
    assert lab(r)["nodes"]["state"] == "unreadable" and lab(r)["nodes"]["online"] is None
    assert [(n["node"], n["status"]) for n in r.json()["nodes"]] == [("n1", "unknown"), ("n2", "unknown")]


@pytest.mark.parametrize("path,part", [("/nodes", "nodes"), ("/cluster/status", "quorum"), ("/cluster/resources", "backups")])
def test_one_refused_read_only_spoils_its_own_part(client, token, path, part):
    ST.update(fail=path, code=403)
    if path == "/nodes":
        ST["fail"] = None; ST["nodes"] = []
    c = lab(read(client, token))
    assert c[part]["state"] == "unreadable"
    assert c["quorum" if part == "nodes" else "nodes"]["state"] == "ok"


def test_masked_backups_are_unreadable_not_missing(client, token):
    ST["storage"] = {}                                           # sans ces droits Proxmox MASQUE les sauvegardes, sans 403
    c = lab(read(client, token))["backups"]
    assert (c["state"], c["missing"], c["machines"]) == ("unreadable", None, None)


def test_masked_machines_are_not_zero_problem(client, token):
    ST["vms"] = {"VM.Backup": 1}
    assert lab(read(client, token))["backups"]["state"] == "partial"
    M.reset(); ST["res"] = [r for r in ST["res"] if r["type"] == "node"]
    c = lab(read(client, token))["backups"]
    assert (c["state"], c["missing"]) == ("unreadable", None)
    M.reset(); ST["vms"] = {"VM.Audit": 1, "VM.Backup": 1}      # le jeton voit tout : il n'y a vraiment aucune machine
    assert lab(read(client, token))["backups"]["missing"] == 0


def test_offline_node_makes_backups_partial(client, token):
    ST["res"][1]["status"] = "offline"
    c = lab(read(client, token))["backups"]
    assert c["state"] == "partial" and c["missing"] == 1


def test_old_measures_are_stale_not_ok(client, token, monkeypatch):
    read(client, token)
    monkeypatch.setattr(M, "_launch", lambda *a: None)           # la relecture ne se fait pas
    age(M._STATE, minutes=6); age(M._BACKUP, minutes=61)
    r = read(client, token)
    c = lab(r)
    assert [c[k]["state"] for k in ("nodes", "quorum", "ceph", "backups")] == ["stale"] * 4
    assert c["nodes"]["online"] is None and c["quorum"]["quorate"] is None and c["backups"]["missing"] is None
    assert c["nodes"]["age"] >= 360 and {n["status"] for n in r.json()["nodes"]} == {"unknown"}


def test_a_silent_cluster_does_not_block_the_answer(client, token, monkeypatch):
    async def forever(*a):
        await asyncio.sleep(30)
    monkeypatch.setattr(M, "WAIT", 0.2); monkeypatch.setattr(M, "_measure_backups", forever)
    start = time.monotonic()
    c = lab(read(client, token))
    assert time.monotonic() - start < 5
    assert c["backups"]["state"] == "pending" and c["backups"]["missing"] is None and c["nodes"]["state"] == "ok"
    (key,) = [k for k in M._RUNNING if k[0] == "backups"]
    running = M._RUNNING[key]
    read(client, token)
    assert M._RUNNING[key] is running and not running.done()                             # la lecture en cours n'est pas doublée


def test_a_measure_that_never_ends_is_dropped(client, token, monkeypatch):
    async def forever(*a):
        await asyncio.sleep(30)
    monkeypatch.setattr(M, "READ_TIMEOUT", 0.1); monkeypatch.setattr(M, "_measure_state", forever)
    assert lab(read(client, token))["nodes"]["state"] == "unreadable"


def test_repeated_reads_do_not_reach_proxmox(client, token):
    read(client, token)
    n = len(CALLS)
    for _ in range(10):
        read(client, token)
    assert len(CALLS) == n
    age(M._STATE, minutes=1)
    read(client, token)
    again = CALLS[n:]
    assert "GET /nodes" in again and "GET /cluster/resources" not in again        # les sauvegardes, coûteuses, ne suivent pas ce rythme


def test_failed_backup_read_is_retried_sooner(client, token):
    ST["fail"] = "/cluster/resources"
    assert lab(read(client, token))["backups"]["state"] == "unreadable"
    ST["fail"] = None
    age(M._BACKUP, minutes=3)
    assert lab(read(client, token))["backups"]["state"] == "ok"


def test_a_connection_moved_to_another_server_starts_over(client, cid, token):
    read(client, token)
    client.post("/api/auth/login", json={"username": "admin", "password": PWD})
    DOWN.add("10.0.0.7")
    assert client.patch(f"/api/connections/{cid}", json={"host": "10.0.0.7", "token_secret": SECRET}).status_code == 200
    r = read(client, token)
    assert lab(r)["nodes"]["state"] == "unreadable" and r.json()["nodes"] == []


# ------------------------------------------------------------------ alertes

def _rule(cid, **over):
    with Session(get_engine()) as db:
        rule = AlertRule(conn_id=cid, name="Nœud coupé", kind="node_offline", threshold=0, minutes=1, created_by="admin", **over)
        db.add(rule); db.commit()
        return rule.id


def _evaluate(now=None):
    async def sent(*a):
        return True
    with Session(get_engine()) as db:
        asyncio.run(AL.evaluate(db, lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler)), now, sent))


def test_alerts_follow_the_evaluation(client, cid, token):
    _rule(cid)
    assert lab(read(client, token))["alerts"]["state"] == "pending"              # jamais évaluées : on ne dit pas « 0 alerte »
    _evaluate()
    a = lab(read(client, token))["alerts"]
    assert (a["state"], a["firing"], a["items"]) == ("ok", 0, [])
    ST["res"][1]["status"] = "offline"
    now = datetime.now(timezone.utc)
    _evaluate(now - timedelta(minutes=2)); _evaluate(now)
    a = lab(read(client, token))["alerts"]
    assert a["firing"] == 1 and (a["items"][0]["rule"], a["items"][0]["subject"]) == ("Nœud coupé", "n2")


def test_alerts_that_are_no_longer_evaluated_are_stale(client, cid, token):
    _rule(cid)
    _evaluate()
    AL.LAST_EVALUATED[cid] -= timedelta(minutes=6)
    DOWN.add("10.0.0.5")
    _evaluate()                                                  # cluster injoignable : rien n'est évalué
    a = lab(read(client, token))["alerts"]
    assert a["state"] == "stale" and a["firing"] is None


def test_a_rule_that_fails_does_not_count_as_evaluated(client, cid, token, monkeypatch):
    _rule(cid)

    async def boom(*a):
        raise RuntimeError("x")
    monkeypatch.setattr(AL, "_threshold_rule", boom)
    _evaluate()
    assert cid not in AL.LAST_EVALUATED


def test_disabled_rules_do_not_keep_an_alert_alive(client, cid, token):
    rid = _rule(cid, enabled=False)
    with Session(get_engine()) as db:
        db.add(AlertEvent(rule_id=rid, conn_id=cid, subject="n1", status="firing")); db.commit()
    assert lab(read(client, token))["alerts"]["state"] == "no_rules"
    _rule(cid)                                                   # une autre règle active : l'alerte de la règle désactivée n'est pas comptée
    AL.LAST_EVALUATED[cid] = datetime.now(timezone.utc)
    a = lab(read(client, token))["alerts"]
    assert (a["state"], a["firing"], a["items"]) == ("ok", 0, [])


def test_last_use_is_noted(client, token):
    read(client, token)
    client.post("/api/auth/login", json={"username": "admin", "password": PWD})
    assert client.get("/api/monitoring/tokens").json()["tokens"][0]["last_used_at"]


def test_no_connection_is_an_empty_answer(cid, token):
    with TestClient(app) as c:
        with Session(get_engine()) as db:
            from app.models import Connection
            db.query(Connection).delete(); db.commit()
        r = read(c, token)
    assert r.status_code == 200 and r.json()["connections"] == [] and r.json()["nodes"] == []


# ------------------------------------------------------------------ modèle Zabbix

TEMPLATE = Path(__file__).resolve().parents[2] / "frontend" / "public" / "zabbix" / "kaji-zabbix-7.0.yaml"


def _template():
    export = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))["zabbix_export"]
    assert export["version"] == "7.0"
    return export["templates"][0]


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def test_template_reads_kaji_safely():
    t = _template()
    http = [n for n in _walk(t) if n.get("type") == "HTTP_AGENT"]
    assert len(http) == 1                                        # une seule requête, le reste en dépend
    assert http[0]["url"] == "{$KAJI.URL}" + URL and (http[0]["verify_peer"], http[0]["verify_host"], http[0]["follow_redirects"]) == ("YES", "YES", "NO")
    assert http[0]["headers"] == [{"name": "Authorization", "value": "Bearer {$KAJI.TOKEN}"}] and "TOKEN" not in str(http[0]["query_fields"])
    token = next(m for m in t["macros"] if m["macro"] == "{$KAJI.TOKEN}")
    assert token["type"] == "SECRET_TEXT" and "value" not in token


def test_template_identifiers_are_unique():
    nodes = list(_walk(_template()))
    ids = [n["uuid"] for n in nodes if "uuid" in n]
    assert len(ids) == len(set(ids)) and all(re.fullmatch(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}", i) for i in ids)
    keys = [n["key"] for n in nodes if "uuid" in n and "key" in n]
    assert len(keys) == len(set(keys))
    text = TEMPLATE.read_text(encoding="utf-8")
    assert {k.split("[")[0] for k in re.findall(r"/Kaji by HTTP/(kaji\.[a-z_.]+)", text)} <= {k.split("[")[0] for k in keys}


def test_template_paths_exist_in_the_answer(client, token):
    """Chaque chemin JSON du modèle désigne une valeur que Kaji renvoie vraiment : renommer un champ sans changer le modèle échoue ici."""
    answer = read(client, token).json()
    connection, found = answer["connections"][0], 0
    for step in (n for n in _walk(_template()) if n.get("type") == "JSONPATH"):
        (path,) = step["parameters"]
        if m := re.fullmatch(r"\$\.connections\[\?\(@\.id == \{#CONN\.ID\}\)\]\.(\w+)\.(\w+)\.first\(\)", path):
            assert m.group(2) in connection[m.group(1)], path
            found += 1
        else:
            assert path in ("$.schema", "$.connections.length()", "$.connections", "$.nodes", '$.nodes[?(@.key == "{#NODE.KEY}")].status.first()'), path
    assert found >= 17
    for macro in (m for n in _walk(_template()) for m in n.get("lld_macro_paths", [])):
        assert macro["path"].removeprefix("$.") in {**connection, **answer["nodes"][0]}


def test_template_alerts_on_every_state_that_is_not_reliable():
    """Un état « illisible » ou « trop vieux » n'est jamais classé parmi les bons par un déclencheur."""
    good = {m.group(1): m.group(2).split("|") for n in _walk(_template()) if "expression" in n
            for m in [re.search(r'kaji\.(\w+)\.state\[.*"regexp","\^\(([a-z_|]+)\)\$"\)=0', n["expression"])] if m}
    assert set(good) == set(M.spec.EMPTY)
    assert not {"unreadable", "stale", "pending"} & {s for states in good.values() for s in states}
