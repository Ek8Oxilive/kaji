"""Pentest #450 (F2) : une réponse Proxmox de forme inattendue donne un 502, jamais un 500."""
import httpx
import pytest

from app.deps import get_client_factory
from app.main import app
from app.proxmox import ProxmoxClient

PWD = "un-mot-de-passe-solide"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": "s3cr3t-value-xyz"}


@pytest.fixture
def api(client):
    handler = lambda request: httpx.Response(200, json={"data": "n'importe quoi"})          # noqa: E731
    app.dependency_overrides[get_client_factory] = lambda: (lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(handler)))
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    cid = client.post("/api/connections", json=BODY).json()["id"]
    yield client, cid
    app.dependency_overrides.clear()


@pytest.mark.parametrize("path", ["nextid", "guests/pve/qemu/100/cloudinit", "guests/pve/qemu/100/config"])
def test_an_unexpected_upstream_shape_is_a_502(api, path):
    c, cid = api
    r = c.get(f"/api/connections/{cid}/{path}")
    assert r.status_code == 502 and "n'importe quoi" not in r.text, (path, r.status_code)
