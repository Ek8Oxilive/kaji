"""Prévision de capacité : calculs (historique insuffisant, tendance, RAM après perte d'un nœud) et routes avec un faux Proxmox strict."""
import httpx
import pytest

from app.capacityspec import DAY, forecast, memory
from app.deps import get_client_factory
from app.main import app
from app.proxmox import ProxmoxClient

PWD = "un-mot-de-passe-solide"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": "s3cr3t-value-xyz"}
T0 = 1_790_000_000
G = 1024 ** 3


def series(days, start, per_day, step=1.0):
    n = int(days / step) + 1
    return [{"time": T0 + int(i * step * DAY), "used": start + per_day * i * step, "total": 1000 * G} for i in range(n)]


def test_filling_storage():
    out = forecast(series(30, 100 * G, 10 * G), 400 * G, 1000 * G)
    assert out == {"status": "filling", "days_left": 60, "per_day": 10 * G, "history_days": 30.0}


@pytest.mark.parametrize("rows", [None, [], {"x": 1}, series(6, 0, G), series(30, 0, G, step=10),
                                  [{"time": T0 + i * DAY} for i in range(30)], [{"time": T0 + i * DAY, "used": None} for i in range(30)]])
def test_insufficient_history_gives_no_number(rows):
    out = forecast(rows, 10 * G, 1000 * G)
    assert (out["status"], out["days_left"], out["per_day"]) == ("insufficient", None, None)


def test_seven_days_are_enough():
    assert forecast(series(7, 0, G), 10 * G, 1000 * G)["status"] == "filling"


@pytest.mark.parametrize("per_day", [0, -G, 1024])
def test_no_foreseeable_filling(per_day):
    out = forecast(series(30, 500 * G, per_day), 500 * G, 1000 * G)
    assert (out["status"], out["days_left"]) == ("stable", None)


def test_full_storage_needs_no_history():
    assert forecast([], 1000 * G, 1000 * G)["status"] == "full"


def test_irregular_trend_is_said():
    rows = [{"time": T0 + i * DAY, "used": (100 + i + (0 if i % 2 else 200)) * G} for i in range(30)]
    assert forecast(rows, 300 * G, 1000 * G)["status"] == "irregular"


def test_old_purge_does_not_hide_current_filling():
    rows = series(20, 800 * G, 0) + [{"time": T0 + d * DAY, "used": (100 + 20 * (d - 21)) * G} for d in range(21, 31)]
    out = forecast(rows, 280 * G, 1000 * G)
    assert (out["status"], out["days_left"], out["per_day"]) == ("irregular", 36, 20 * G)


def node(name, total=32, used=8, status="online"):
    return {"type": "node", "node": name, "status": status, "maxmem": total * G, "mem": used * G}


def vm(vmid, on, maxmem, status="running"):
    return {"type": "qemu", "vmid": vmid, "name": f"vm{vmid}", "node": on, "status": status, "maxmem": maxmem * G}


def test_memory_left_when_a_node_fails():
    out = memory([node("a"), node("b"), vm(100, "a", 10), vm(101, "a", 4, "stopped"), vm(102, "b", 6)], set())
    a = out["failures"][0]
    assert a == {"node": "a", "status": "ok", "guests": 1, "needed": 10 * G, "free": 24 * G, "remaining": 14 * G,
                 "remaining_allocated": 16 * G, "unplaced": []}


def test_witness_is_neither_a_refuge_nor_a_failure():
    out = memory([node("a"), node("b", used=30), node("w", used=0), vm(100, "a", 10)], {"w"})
    assert [f["node"] for f in out["failures"]] == ["a", "b"]
    a = out["failures"][0]
    assert (a["status"], a["free"], a["remaining"]) == ("short", 2 * G, -8 * G)
    assert [n["witness"] for n in out["nodes"]] == [False, False, True]


def test_a_machine_must_fit_on_one_node():
    out = memory([node("a"), node("b", used=24), node("c", used=24), vm(100, "a", 12)], set())
    a = out["failures"][0]
    assert (a["status"], a["remaining"], a["unplaced"]) == ("short", 4 * G, [{"vmid": 100, "name": "vm100"}])


def test_offline_alone_and_unreadable_nodes():
    out = memory([node("a"), node("b", status="offline"), vm(100, "a", 2)], set())
    assert [(f["node"], f["status"]) for f in out["failures"]] == [("a", "no_survivor")]
    out = memory([node("a"), {"type": "node", "node": "b", "status": "online"}, vm(100, "a", 2)], set())
    assert (out["failures"][0]["status"], out["failures"][0]["remaining"]) == ("unknown", None)


SEEN: list = []


def _storage(name, node_, shared=0, status="available"):
    return {"type": "storage", "storage": name, "node": node_, "shared": shared, "status": status, "disk": 400 * G,
            "maxdisk": 1000 * G, "plugintype": "dir", "content": "images"}


def _handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path.removeprefix("/api2/json")
    q = dict(request.url.params)
    SEEN.append((request.method, p, q))
    ok = lambda data: httpx.Response(200, json={"data": data})      # noqa: E731
    if request.method == "GET" and p == "/cluster/status":
        return ok([{"type": "cluster", "name": "lab", "quorate": 1}, {"type": "node", "name": "a", "online": 1}, {"type": "node", "name": "b", "online": 1}])
    if request.method == "GET" and p == "/cluster/resources":
        storages = [_storage("local", "a"), _storage("local", "b"), _storage("nas", "a", 1, "unknown"), _storage("nas", "b", 1),
                    _storage("vide", "a", status="unknown"), _storage("refus", "a")]
        if q == {"type": "storage"}:
            return ok(storages)
        if q == {"type": "vm"}:
            return ok([vm(100, "a", 4)])
        if not q:
            return ok(storages + [node("a"), node("b"), vm(100, "a", 4)])
    if request.method == "GET" and p.endswith("/rrddata"):
        if q != {"timeframe": "month", "cf": "AVERAGE"}:
            return httpx.Response(400, json={"data": None})
        if p == "/nodes/a/storage/refus/rrddata":
            return httpx.Response(403, json={"data": None})
        return ok(series(30, 100 * G, 10 * G))
    return httpx.Response(501, json={"data": None})


@pytest.fixture
def base(client):
    SEEN.clear()
    app.dependency_overrides[get_client_factory] = lambda: (lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler)))
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    cid = client.post("/api/connections", json=BODY).json()["id"]
    yield f"/api/connections/{cid}"
    app.dependency_overrides.pop(get_client_factory, None)


def test_storage_route(client, base):
    body = client.get(f"{base}/capacity/storage").json()
    assert body["min_days"] == 7
    got = [(s["storage"], s["node"], s["status"], s["days_left"]) for s in body["storages"]]
    assert got == [("local", "a", "filling", 60), ("local", "b", "filling", 60), ("nas", None, "filling", 60),
                   ("refus", "a", "unreadable", None), ("vide", "a", "inactive", None)]
    histories = sorted(p for _, p, _ in SEEN if p.endswith("/rrddata"))
    assert histories == [f"/nodes/{n}/storage/{s}/rrddata" for n, s in (("a", "local"), ("a", "refus"), ("b", "local"), ("b", "nas"))]
    assert {m for m, _, _ in SEEN} == {"GET"}


def test_memory_route_ignores_the_witness(client, base):
    assert client.get(f"{base}/capacity/memory").json()["failures"][0]["remaining"] == 20 * G
    assert client.put(f"{base}/witness-nodes/b", json={"confirm": True}).status_code == 200
    body = client.get(f"{base}/capacity/memory").json()
    assert [(f["node"], f["status"]) for f in body["failures"]] == [("a", "no_survivor")]


def test_viewer_reads_and_restricted_account_does_not(client, base):
    uid = client.post("/api/kaji-users", json={"username": "vera", "password": PWD, "role": "viewer"}).json()["id"]
    cid = int(base.rsplit("/", 1)[1])

    def login(name):
        client.post("/api/auth/logout")
        assert client.post("/api/auth/login", json={"username": name, "password": PWD}).status_code == 200

    login("vera")
    for what in ("storage", "memory"):
        assert client.get(f"{base}/capacity/{what}").status_code == 200
    login("admin")
    assert client.put(f"/api/kaji-users/{uid}/scope", json={"entries": [{"conn_id": cid, "vmids": [100]}]}).status_code == 200
    login("vera")
    SEEN.clear()
    for what in ("storage", "memory"):
        assert client.get(f"{base}/capacity/{what}").status_code == 403
    assert SEEN == []


def test_routes_need_a_session_and_a_known_connection(client, base):
    assert client.get("/api/connections/999/capacity/memory").status_code == 404
    client.post("/api/auth/logout")
    for what in ("storage", "memory"):
        assert client.get(f"{base}/capacity/{what}").status_code == 401
