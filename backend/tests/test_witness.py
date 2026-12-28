"""Nœud témoin : réglage (admin, audité, réversible) et REFUS serveur sur chaque route qui place une machine (faux Proxmox strict : toute écriture est notée)."""
from urllib.parse import parse_qs

import httpx
import pytest

from app.deps import get_client_factory
from app.main import app
from app.proxmox import ProxmoxClient
from app.witness import REFUSAL, placed_on

PWD = "un-mot-de-passe-solide"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": "s3cr3t-value-xyz"}
UPID = "UPID:enzo:0001A2B3:00C4D5E6:67890ABC:qmigrate:100:kaji@pve!kaji:"
W = "temoin"
VOLID = "local:backup/vzdump-qemu-100-2026_11_02-02_00_01.vma.zst"
TPL = "local:vztmpl/debian-12-standard_12.12-1_amd64.tar.zst"
WRITES: list = []
ST: dict = {}


def _handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path.removeprefix("/api2/json")
    ok = lambda data: httpx.Response(200, json={"data": data})      # noqa: E731
    if request.method != "GET":
        WRITES.append((request.method, p, {k: v[0] for k, v in parse_qs(request.content.decode()).items()}))
        return ok(UPID)
    if p == "/cluster/status":
        return ok([{"type": "cluster", "name": "lab", "quorate": 1}] + [{"type": "node", "name": n, "online": 1} for n in ("enzo", "enzo2", W)])
    if p == "/nodes":
        return ok([{"node": n, "status": "online"} for n in ("enzo", "enzo2", W)])
    if p == "/cluster/resources":
        return ok(ST["guests"])
    if p == "/cluster/nextid":
        return ok("300")
    if p == "/cluster/ha/resources":
        return ok([{"sid": "vm:100", "type": "vm", "state": "started"}])
    if p == "/cluster/ha/rules":
        return ok(ST["rules"])
    if p == "/cluster/replication":
        return ok([])
    if p == "/storage":
        return ok([{"storage": "tank", "type": "zfspool"}])
    if p.endswith("/config"):
        return ok({"name": "web", "scsi0": "tank:vm-100-disk-0,size=8G"})
    if p.endswith("/status/current"):
        return ok({"status": "stopped"})
    if p.endswith("/migrate"):
        return ok({"allowed_nodes": ["enzo2", W], "local_disks": [], "local_resources": []})
    if p.endswith("/content"):
        return ok([{"volid": VOLID, "content": "backup"}])
    return httpx.Response(501, json={"data": None})


def guest(vmid, node, status="stopped"):
    return {"vmid": vmid, "type": "qemu", "node": node, "name": f"vm{vmid}", "status": status, "id": f"qemu/{vmid}"}


@pytest.fixture
def api(client):
    WRITES.clear(); ST.clear(); ST.update(guests=[guest(100, "enzo"), guest(105, W)], rules=[])
    app.dependency_overrides[get_client_factory] = lambda: (lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(_handler)))
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    cid = client.post("/api/connections", json=BODY).json()["id"]
    yield client, f"/api/connections/{cid}"
    app.dependency_overrides.clear()


def mark(c, base, node=W, confirm=True):
    return c.put(f"{base}/witness-nodes/{node}", json={"confirm": confirm})


def audit_of(c, action):
    return [(e["target"], e["status"], e["detail"]) for e in c.get("/api/audit").json() if e["action"] == action]


HA = {"confirm": True, "acknowledge_live": True, "acknowledge_cut_access": True, "type_name": "COUPURE POSSIBLE"}
# (méthode, chemin, corps) : TOUTES les routes qui placent une machine, ici vers le témoin
PLACEMENTS = {
    "migration": ("POST", "/guests/enzo/qemu/100/migrate", {"target_node": W}),
    "migration-ct": ("POST", "/guests/enzo/lxc/100/migrate", {"target_node": W}),
    "migration-en-masse": ("POST", "/nodes/enzo/bulk", {"action": "migrateall", "vmids": [100], "target": W, "confirm": True, "type_name": "enzo"}),
    "creation-vm": ("POST", f"/nodes/{W}/qemu", {"name": "neuve"}),
    "creation-ct": ("POST", f"/nodes/{W}/lxc", {"hostname": "neuf", "template": TPL, "disk": {"storage": "local-lvm", "size_gb": 2}}),
    "clone-vers": ("POST", "/guests/enzo/qemu/100/clone", {"name": "copie", "target_node": W}),
    "clone-sur-place": ("POST", f"/guests/{W}/qemu/105/clone", {"name": "copie"}),
    "restauration": ("POST", f"/nodes/{W}/restore", {"volid": VOLID, "storage": "local-lvm", "vmid": 300}),
    "ha-migration": ("POST", "/ha/resources/vm:100/migrate", {"node": W, **HA}),
    "ha-relocalisation": ("POST", "/ha/resources/vm:100/relocate", {"node": W, **HA}),
    "ha-regle": ("POST", "/ha/rules", {"rule": "r1", "type": "node-affinity", "resources": ["vm:100"], "nodes": [{"node": "enzo"}, {"node": W}], **HA}),
    "replication": ("POST", "/replication", {"guest": 100, "target": W, "confirm": True}),
}


@pytest.mark.parametrize("name", PLACEMENTS)
def test_every_placement_route_refuses_a_witness(api, name):
    c, base = api
    assert mark(c, base).status_code == 200
    method, path, body = PLACEMENTS[name]
    r = c.request(method, base + path, json=body)
    assert r.status_code == 409 and REFUSAL in r.json()["detail"], r.text
    assert WRITES == []
    assert any(e["status"] == "error" and REFUSAL in (e["detail"] or "") for e in c.get("/api/audit").json())


@pytest.mark.parametrize("name", PLACEMENTS)
def test_the_same_request_goes_through_without_the_setting(api, name):
    """Le refus vient bien du témoin, pas d'un corps invalide : sans réglage, l'écriture part (ou Proxmox factice ne la « confirme » pas, en 502)."""
    c, base = api
    method, path, body = PLACEMENTS[name]
    r = c.request(method, base + path, json=body)
    assert r.status_code in (200, 202, 502) and len(WRITES) == 1, r.text


@pytest.mark.parametrize("path,body", [("/nodes/enzo/bulk", PLACEMENTS["migration-en-masse"][2]), ("/ha/resources/vm:100/migrate", PLACEMENTS["ha-migration"][2]),
                                       ("/ha/resources/vm:100/relocate", PLACEMENTS["ha-relocalisation"][2]), ("/ha/rules", PLACEMENTS["ha-regle"][2]),
                                       ("/replication", PLACEMENTS["replication"][2])])
def test_dry_run_also_says_no(api, path, body):
    c, base = api
    mark(c, base)
    r = c.post(base + path, json={**body, "dry_run": True})
    assert REFUSAL in str(r.json().get("blocked") or r.json().get("detail")), r.text


def test_reenabling_a_rule_that_names_a_witness_is_refused(api):
    c, base = api
    ST["rules"] = [{"rule": "r1", "type": "node-affinity", "resources": "vm:100", "nodes": f"enzo,{W}:2", "disable": 1}]
    mark(c, base)
    for dry in (True, False):
        r = c.put(base + "/ha/rules/r1", json={"type": "node-affinity", "clear": ["disable"], "dry_run": dry, **HA})
        assert r.status_code == 409 and REFUSAL in r.json()["detail"], r.text
    assert WRITES == []
    # la laisser désactivée (ou retirer le témoin) reste possible
    r = c.put(base + "/ha/rules/r1", json={"type": "node-affinity", "comment": "x", "dry_run": True})
    assert r.status_code == 200, r.text


def test_preflight_never_offers_the_witness(api):
    c, base = api
    mark(c, base)
    r = c.get(base + "/guests/enzo/qemu/100/migrate").json()
    assert r["allowed_nodes"] == ["enzo2"] and r["not_allowed"] == [{"node": W, "reasons": ["nœud témoin (vote seulement)"]}]


def test_other_nodes_and_other_connections_are_not_affected(api):
    c, base = api
    mark(c, base)
    assert c.post(base + "/guests/enzo/qemu/100/migrate", json={"target_node": "enzo2"}).status_code == 202
    other = f"/api/connections/{c.post('/api/connections', json={**BODY, 'name': 'autre'}).json()['id']}"
    assert c.post(other + "/guests/enzo/qemu/100/migrate", json={"target_node": W}).status_code == 202
    # sortir une machine du témoin reste permis
    assert c.post(base + f"/guests/{W}/qemu/105/migrate", json={"target_node": "enzo"}).status_code == 202


def test_mark_unmark_and_audit(api):
    c, base = api
    ST["guests"] = [guest(100, "enzo")]
    assert c.get(base + "/witness-nodes").json() == {"nodes": []}
    assert mark(c, base, confirm=False).json() == {"nodes": [W], "guests": 0}
    assert c.delete(f"{base}/witness-nodes/{W}").json() == {"nodes": []}
    assert c.delete(f"{base}/witness-nodes/{W}").status_code == 404
    assert c.post(base + "/guests/enzo/qemu/100/migrate", json={"target_node": W}).status_code == 202
    assert [x[1] for x in audit_of(c, "witness-set")] == ["started"]
    assert [x[1] for x in audit_of(c, "witness-unset")] == ["error", "started"]
    assert {m for m, p, _ in WRITES} == {"POST"} and len(WRITES) == 1          # le réglage n'écrit rien chez Proxmox


def test_a_node_with_guests_needs_confirmation(api):
    c, base = api
    r = mark(c, base, confirm=False)
    assert r.status_code == 409 and "porte déjà des machines" in r.json()["detail"] and c.get(base + "/witness-nodes").json() == {"nodes": []}
    assert mark(c, base).json() == {"nodes": [W], "guests": 1}


def test_one_node_must_stay_usable(api):
    c, base = api
    ST["guests"] = []
    assert mark(c, base, "enzo").status_code == 200 and mark(c, base, "enzo2").status_code == 200      # plusieurs témoins possibles
    r = mark(c, base, W)
    assert r.status_code == 409 and "au moins un" in r.json()["detail"]
    assert c.get(base + "/witness-nodes").json() == {"nodes": ["enzo", "enzo2"]}


def test_unknown_or_malformed_node(api):
    c, base = api
    assert mark(c, base, "inconnu").status_code == 404
    assert mark(c, base, "a;b").status_code == 422
    assert c.get("/api/connections/999/witness-nodes").status_code == 404
    assert c.put(f"/api/connections/999/witness-nodes/{W}", json={}).status_code == 404


def test_only_an_admin_writes(api):
    c, base = api
    for role in ("operator", "viewer"):
        assert c.post("/api/kaji-users", json={"username": role, "password": PWD, "role": role}).status_code in (200, 201)
    mark(c, base)
    for role in ("operator", "viewer"):
        c.post("/api/auth/logout"); c.post("/api/auth/login", json={"username": role, "password": PWD})
        assert c.get(base + "/witness-nodes").json() == {"nodes": [W]}
        assert mark(c, base, "enzo").status_code == 403 and c.delete(f"{base}/witness-nodes/{W}").status_code == 403


def test_deleting_the_connection_forgets_its_witnesses(api):
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from app.db import get_engine
    from app.models import WitnessNode

    c, base = api
    mark(c, base)
    assert c.delete(base).status_code == 204
    with Session(get_engine()) as db:
        assert db.scalars(select(WitnessNode)).all() == []


@pytest.mark.parametrize("method,path,params,expected", [
    ("post", "/nodes/a/qemu", {}, ["a"]), ("post", "/nodes/a/lxc", {}, ["a"]), ("post", "/nodes/a/qemu/1/clone", {}, ["a"]),
    ("post", "/nodes/a/lxc/1/clone", {"target": "b"}, ["b"]), ("post", "/nodes/a/qemu/1/migrate", {"target": "b"}, ["b"]),
    ("post", "/nodes/a/migrateall", {"target": "b"}, ["b"]), ("post", "/cluster/replication", {"target": "b"}, ["b"]),
    ("post", "/cluster/ha/resources/vm:1/relocate", {"node": "b"}, ["b"]), ("put", "/cluster/ha/rules/r", {"nodes": "a:2,b"}, ["a", "b"]),
    ("get", "/nodes/a/qemu", {}, []), ("post", "/nodes/a/qemu/1/status/start", {}, []), ("post", "/nodes/a/startall", {}, []),
    ("delete", "/cluster/ha/rules/r", {}, []), ("put", "/nodes/a/qemu/1/config", {}, []),
])
def test_placed_on(method, path, params, expected):
    assert placed_on(method, path, params) == expected


# ---------- garde pour les routes à venir ----------
# Toute route d'écriture qui CHOISIT un nœud (champ de corps) ou crée une machine sur un nœud doit être classée ici. Une nouvelle route fait échouer ce test :
# si elle place une machine, ajoute-la à PLACEMENTS (et à `app/witness.py::placed_on` si son appel Proxmox n'y est pas reconnu) ; sinon, à NOT_PLACEMENT.
NODE_FIELDS = {"node", "nodes", "target", "target_node", "targetnode"}
_G = "/guests/{node}/{gtype}/{vmid}"
PLACEMENT_ROUTES = {f"POST {_G}/clone", f"POST {_G}/migrate", "POST /ha/resources/{sid}/migrate", "POST /ha/resources/{sid}/relocate", "POST /ha/rules",
                    "PUT /ha/rules/{rule}", "POST /nodes/{node}/bulk", "POST /nodes/{node}/lxc", "POST /nodes/{node}/qemu", "POST /nodes/{node}/restore",
                    "POST /replication"}
NOT_PLACEMENT = {
    "POST /nodes/{node}/maintenance",                                   # `target` : le témoin est écarté au plan puis refusé par `_px` (tests/test_maintenance.py)
    "POST /maintenance/{run_id}/restore",                               # retour au nœud d'origine : même garde (tests/test_maintenance.py)
    "POST /ha-suspensions/{row_id}/restore",                             # remet une règle HA d'origine : un témoin ne peut pas y être ajouté (`_px`)
    "POST /restore-tests", "POST /restore-tests/schedules", "PUT /restore-tests/schedules/{sid}",     # copie temporaire : témoin refusé au plan puis par `_px` (tests/test_restore_tests.py)
    f"POST {_G}/remote-migrate",                                        # vers un AUTRE cluster : Proxmox choisit le nœud contacté (limite documentée)
    "POST /backup-jobs", "PUT /backup-jobs/{job_id}",                   # nœud = d'où l'on sauvegarde
    "POST /schedules", "PUT /schedules/{sid}",                          # nœud où la machine est déjà ; démarrer / arrêter
    "POST /mappings/{mtype}", "PUT /mappings/{mtype}/{mid}",            # matériel d'un nœud
    "POST /notifications/matchers", "PUT /notifications/matchers/{name}",     # cible d'une notification
    "POST /cluster-update",                                            # nœuds à mettre à jour : les machines n'y vont que par le mode maintenance
    "POST /sdn/zones", "PUT /sdn/zones/{zone}", "POST /sdn/controllers", "PUT /sdn/controllers/{controller}",     # réseau
    "POST /storage-config", "PUT /storage-config/{storage}",            # nœuds où un stockage est visible
}


def _write_routes_choosing_a_node() -> set[str]:
    schema = app.openapi()

    def fields(node, seen):
        if isinstance(node, dict):
            if (ref := node.get("$ref")) and ref not in seen:
                seen.add(ref)
                yield from fields(schema["components"]["schemas"][ref.rsplit("/", 1)[1]], seen)
            yield from node.get("properties", {})
            for v in node.values():
                yield from fields(v, seen)
        elif isinstance(node, list):
            for v in node:
                yield from fields(v, seen)

    out = set()
    for path, item in schema["paths"].items():
        for method, op in item.items():
            if method not in ("post", "put", "patch"):
                continue
            body = set(fields(op.get("requestBody", {}), set()))
            creates = path.rsplit("/", 1)[1] in ("qemu", "lxc", "restore", "clone", "migrate", "relocate", "remote-migrate")
            if body & NODE_FIELDS or creates:
                out.add(f"{method.upper()} {path.removeprefix('/api/connections/{conn_id}')}")
    return out


def test_every_route_that_chooses_a_node_is_classified():
    found = _write_routes_choosing_a_node()
    assert not (unclassified := sorted(found - PLACEMENT_ROUTES - NOT_PLACEMENT)), unclassified
    assert not (stale := sorted((PLACEMENT_ROUTES | NOT_PLACEMENT) - found)), stale
