"""Tests du logo d'entreprise optionnel (`/api/branding`)."""


def _setup_admin(client, username="admin", password="Phrase-Kaji-7412!"):
    r = client.post("/api/auth/setup", json={"username": username, "password": password})
    assert r.status_code in (200, 201), r.text


def _create_user_and_login(client, username, role="operator", password="Phrase-Kaji-7412!"):
    r = client.post("/api/kaji-users", json={"username": username, "password": password, "role": role})
    assert r.status_code in (200, 201), r.text
    client.post("/api/auth/logout")
    r2 = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r2.status_code == 200, r2.text


def test_branding_requires_auth_and_admin_to_write(client):
    assert client.get("/api/branding").status_code == 401
    assert client.put("/api/branding", json={"logo_url": "https://example.com/logo.png"}).status_code == 401

    _setup_admin(client)
    assert client.get("/api/branding").json() == {"logo_url": None, "logo_height": 48}

    _create_user_and_login(client, "bob", role="operator")
    assert client.get("/api/branding").status_code == 200
    assert client.put("/api/branding", json={"logo_url": "https://example.com/logo.png"}).status_code == 403
    assert client.delete("/api/branding").status_code == 403


def test_branding_crud_and_validation(client):
    _setup_admin(client)

    # Data URL PNG valide + taille personnalisée
    png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    r1 = client.put("/api/branding", json={"logo_url": png, "logo_height": 96})
    assert r1.status_code == 200, r1.text
    assert r1.json() == {"logo_url": png, "logo_height": 96}
    assert client.get("/api/branding").json() == {"logo_url": png, "logo_height": 96}

    # Hauteur hors bornes refusée
    assert client.put("/api/branding", json={"logo_url": png, "logo_height": 5}).status_code == 422
    assert client.put("/api/branding", json={"logo_url": png, "logo_height": 500}).status_code == 422

    # URL HTTPS valide
    r2 = client.put("/api/branding", json={"logo_url": "https://cdn.example.com/acme-logo.png"})
    assert r2.status_code == 200
    assert client.get("/api/branding").json()["logo_url"] == "https://cdn.example.com/acme-logo.png"

    # SVG ou javascript: refusés
    assert client.put("/api/branding", json={"logo_url": "data:image/svg+xml;base64,PHN2Zz4="}).status_code == 422
    assert client.put("/api/branding", json={"logo_url": "javascript:alert(1)"}).status_code == 422

    # Suppression
    rd = client.delete("/api/branding")
    assert rd.status_code == 200
    assert client.get("/api/branding").json() == {"logo_url": None, "logo_height": 48}
