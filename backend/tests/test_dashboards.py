"""Tests des tableaux de bord personnalisés et modulaires (`/api/dashboards`)."""
from sqlalchemy.orm import Session

from app.dashboardspec import MAX_DASHBOARDS_PER_USER
from app.db import get_engine
from app.models import AuditLog


def _setup_admin(client, username="admin", password="Tableau-de-bord-Essai-7q!"):
    r = client.post("/api/auth/setup", json={"username": username, "password": password})
    assert r.status_code in (200, 201), r.text


def _create_user_and_login(client, username, role="operator", password="Tableau-de-bord-Essai-7q!"):
    r = client.post("/api/kaji-users", json={"username": username, "password": password, "role": role})
    assert r.status_code in (200, 201), r.text
    client.post("/api/auth/logout")
    r2 = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r2.status_code == 200, r2.text


def test_dashboards_require_auth(client):
    assert client.get("/api/dashboards").status_code == 401
    assert client.post("/api/dashboards", json={"name": "Test", "widgets": []}).status_code == 401


def test_crud_and_default_switch(client):
    _setup_admin(client)
    assert client.get("/api/dashboards").json() == []

    w1 = {
        "id": "w_sum",
        "type": "cluster_summary",
        "title": "Résumé cluster",
        "col_span": 12,
        "config": {"show_nodes": True, "unknown_key": "must_be_stripped"},
    }
    w2 = {
        "id": "w_guests",
        "type": "guests_list",
        "title": "VMs actives",
        "col_span": 6,
        "config": {"state": "running", "kind": "qemu", "show_filters": False},
    }
    r1 = client.post("/api/dashboards", json={"name": "Production", "is_default": True, "widgets": [w1, w2]})
    assert r1.status_code == 201, r1.text
    d1 = r1.json()
    assert d1["name"] == "Production"
    assert d1["is_default"] is True
    assert len(d1["widgets"]) == 2
    assert "unknown_key" not in d1["widgets"][0]["config"]
    assert d1["widgets"][0]["config"]["show_cpu"] is True

    # Créer un second dashboard par défaut doit désactiver le premier
    r2 = client.post("/api/dashboards", json={"name": "Stockage", "is_default": True, "widgets": []})
    assert r2.status_code == 201
    listed = client.get("/api/dashboards").json()
    assert [d["is_default"] for d in listed] == [False, True]

    # Mise à jour
    ru = client.put(
        f"/api/dashboards/{d1['id']}",
        json={"name": "Prod v2", "is_default": False, "widgets": [w1]},
    )
    assert ru.status_code == 200
    assert ru.json()["name"] == "Prod v2"
    assert len(ru.json()["widgets"]) == 1

    # Suppression sans confirm=true refusée
    rd_no = client.delete(f"/api/dashboards/{d1['id']}")
    assert rd_no.status_code == 400

    # Suppression avec confirm=true
    rd_ok = client.delete(f"/api/dashboards/{d1['id']}?confirm=true")
    assert rd_ok.status_code == 200
    assert len(client.get("/api/dashboards").json()) == 1

    # Audit présent
    with Session(get_engine()) as db:
        actions = [a.action for a in db.query(AuditLog).order_by(AuditLog.id).all()]
    assert "dashboard.create" in actions
    assert "dashboard.update" in actions
    assert "dashboard.delete" in actions


def test_widget_validation_rejects_bad_inputs(client):
    _setup_admin(client)
    # Type inconnu
    r = client.post("/api/dashboards", json={
        "name": "Bad",
        "widgets": [{"id": "w1", "type": "hack", "title": "X", "col_span": 6, "config": {}}],
    })
    assert r.status_code == 422

    # col_span invalide
    r = client.post("/api/dashboards", json={
        "name": "Bad span",
        "widgets": [{"id": "w1", "type": "notes_widget", "title": "Note", "col_span": 5, "config": {}}],
    })
    assert r.status_code == 422

    # IDs en double
    r = client.post("/api/dashboards", json={
        "name": "Dup",
        "widgets": [
            {"id": "dup", "type": "notes_widget", "title": "A", "col_span": 6, "config": {}},
            {"id": "dup", "type": "notes_widget", "title": "B", "col_span": 6, "config": {}},
        ],
    })
    assert r.status_code == 422

    # Nom de nœud invalide
    r = client.post("/api/dashboards", json={
        "name": "Bad node",
        "widgets": [{"id": "w1", "type": "node_chart", "title": "CPU", "col_span": 6, "config": {"node": "../etc/passwd"}}],
    })
    assert r.status_code == 422


def test_user_isolation_and_limit(client):
    _setup_admin(client)
    r = client.post("/api/dashboards", json={"name": "Privé admin", "widgets": []})
    assert r.status_code == 201
    admin_dash_id = r.json()["id"]

    _create_user_and_login(client, "alice", role="operator")
    assert client.get("/api/dashboards").json() == []
    assert client.put(f"/api/dashboards/{admin_dash_id}", json={"name": "Volé", "widgets": []}).status_code == 404
    assert client.delete(f"/api/dashboards/{admin_dash_id}?confirm=true").status_code == 404

    for i in range(MAX_DASHBOARDS_PER_USER):
        res = client.post("/api/dashboards", json={"name": f"Dash {i}", "widgets": []})
        assert res.status_code == 201
    over = client.post("/api/dashboards", json={"name": "Trop", "widgets": []})
    assert over.status_code == 400


def test_extended_widgets_and_appearance_options(client):
    _setup_admin(client)
    widgets = [
        {
            "id": "w_sec",
            "type": "section_header",
            "title": "Cluster",
            "col_span": 12,
            "hide_header": True,
            "config": {"description": "Vue générale"},
        },
        {
            "id": "w_kpi",
            "type": "kpi_stat",
            "title": "CPU",
            "col_span": 3,
            "accent": "ok",
            "compact": True,
            "config": {"metric": "cpu_pct", "subtitle": "Charge globale"},
        },
        {
            "id": "w_nodes",
            "type": "nodes_grid",
            "title": "Nœuds",
            "col_span": 6,
            "config": {"nodes": [], "columns": 2},
        },
        {
            "id": "w_guests",
            "type": "guests_list",
            "title": "VMs",
            "col_span": 6,
            "config": {"sort_by": "cpu", "view_mode": "compact"},
        },
        {
            "id": "w_notes",
            "type": "notes_widget",
            "title": "Alerte",
            "col_span": 6,
            "accent": "warn",
            "config": {"content": "Maintenance ce soir", "tone": "warn"},
        },
    ]
    r = client.post("/api/dashboards", json={"name": "Personnalisé+", "widgets": widgets})
    assert r.status_code == 201, r.text
    out = r.json()["widgets"]
    assert out[0]["hide_header"] is True
    assert out[1]["accent"] == "ok"
    assert out[1]["compact"] is True
    assert out[1]["config"] == {"metric": "cpu_pct", "subtitle": "Charge globale"}
    assert out[2]["config"]["columns"] == 2
    assert out[3]["config"]["sort_by"] == "cpu"
    assert out[3]["config"]["view_mode"] == "compact"
    assert out[4]["config"]["tone"] == "warn"

    bad = client.post("/api/dashboards", json={
        "name": "Bad accent",
        "widgets": [{"id": "w1", "type": "kpi_stat", "title": "X", "col_span": 3, "accent": "rainbow", "config": {}}],
    })
    assert bad.status_code == 422
