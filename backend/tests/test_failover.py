"""Adresses de secours (#668), côté client : VRAIES connexions TLS locales, car la règle « on ne bascule que si rien n'est parti » dépend de ce que fait la pile réseau."""
import json
import socket
import ssl
import tempfile
import threading
from pathlib import Path

import httpx
import pytest

from app import failover
from app.db import Base, get_engine
from app.proxmox import ProxmoxClient
from tests.test_tls_pin import make_cert, pem

SECRET = "s3cr3t-value-xyz"


class Node:
    """Faux nœud : TLS réel, note chaque requête reçue en entier. `mode` : "ok", un code HTTP, ou "cut" (lit la requête puis coupe sans répondre)."""

    def __init__(self, mode="ok"):
        self.mode, self.seen = mode, []
        self.cert, key = make_cert("pve-test")
        d = Path(tempfile.mkdtemp())
        (d / "c.pem").write_text(pem(self.cert))
        from cryptography.hazmat.primitives import serialization
        (d / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(d / "c.pem", d / "k.pem")
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                raw, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(raw,), daemon=True).start()

    def _one(self, raw):
        try:
            with self.ctx.wrap_socket(raw, server_side=True) as tls:
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = tls.recv(4096)
                    if not chunk:
                        return
                    data += chunk
                self.seen.append(data.split(b" ")[0].decode())
                if self.mode == "cut":
                    return
                code = 200 if self.mode == "ok" else self.mode
                body = json.dumps({"data": {"port": self.port}}).encode()
                tls.sendall(f"HTTP/1.1 {code} X\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
        except (ssl.SSLError, OSError):
            pass

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)          # sinon l'`accept` en attente garde le port ouvert
        except OSError:
            pass
        self.sock.close()


def dead_port() -> int:
    s = socket.create_server(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(autouse=True)
def _clean():
    failover.reset()
    Base.metadata.create_all(get_engine())
    yield
    failover.reset()


@pytest.fixture
def switches(monkeypatch):
    seen = []
    monkeypatch.setattr(failover, "_audit_switch", lambda spec, to, primary: seen.append(to.port if to else None))
    return seen


@pytest.fixture
def nodes():
    made = []

    def make(mode="ok"):
        made.append(Node(mode))
        return made[-1]

    yield make
    for n in made:
        n.close()


def client(primary_port, *fallbacks, pin=None, verify=False, **kw):
    spec = failover.Failover(1, "lab", tuple(failover.Endpoint("127.0.0.1", n.port, pem(n.cert)) for n in fallbacks))
    return ProxmoxClient("127.0.0.1", "kaji@pve", "kaji", SECRET, port=primary_port, pinned_cert=pin, verify_ssl=verify, failover=spec, **kw)


async def call(c, method="get"):
    try:
        return await getattr(c, method)("/version")
    finally:
        await c.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("method", ["get", "post", "put", "delete"])
async def test_an_unreachable_primary_is_replaced_and_the_request_sent_once(nodes, switches, method):
    spare = nodes()
    assert (await call(client(dead_port(), spare), method))["port"] == spare.port
    assert spare.seen == [method.upper()] and switches == [spare.port]


@pytest.mark.anyio
@pytest.mark.parametrize("method", ["post", "put", "delete", "get"])
async def test_a_request_that_reached_the_primary_is_never_replayed(nodes, switches, method):
    primary, spare = nodes("cut"), nodes()
    with pytest.raises(httpx.RemoteProtocolError):
        await call(client(primary.port, spare), method)
    assert primary.seen == [method.upper()] and spare.seen == [] and switches == []


@pytest.mark.anyio
@pytest.mark.parametrize("code", [401, 403, 500, 595])
async def test_an_http_error_is_an_answer_not_a_failure(nodes, switches, code):
    primary, spare = nodes(code), nodes()
    with pytest.raises(httpx.HTTPStatusError):
        await call(client(primary.port, spare))
    assert spare.seen == [] and switches == []


@pytest.mark.anyio
async def test_a_wrong_certificate_on_the_primary_is_an_error_not_a_switch(nodes, switches):
    primary, spare, other = nodes(), nodes(), make_cert("autre")[0]
    with pytest.raises(httpx.ConnectError) as e:
        await call(client(primary.port, spare, pin=pem(other)))
    assert failover.is_cert_error(e.value)
    assert primary.seen == [] and spare.seen == [] and switches == []


@pytest.mark.anyio
async def test_a_spare_with_another_certificate_never_receives_the_token(nodes, switches):
    bad, good = nodes(), nodes()
    bad.cert = make_cert("autre")[0]                       # l'épingle enregistrée ne correspond pas à ce que le serveur présente
    assert (await call(client(dead_port(), bad, good)))["port"] == good.port
    assert bad.seen == []
    with pytest.raises(httpx.ConnectError) as e:           # plus aucune bonne adresse : c'est le certificat qui est signalé
        good.close()
        await call(client(dead_port(), bad, good))
    assert bad.seen == []
    assert failover.is_cert_error(e.value)


@pytest.mark.anyio
async def test_a_spare_without_a_pin_is_never_used(nodes, switches):
    spare = nodes()
    c = ProxmoxClient("127.0.0.1", "kaji@pve", "kaji", SECRET, port=dead_port(),
                      failover=failover.Failover(1, "lab", (failover.Endpoint("127.0.0.1", spare.port, None),)))
    with pytest.raises(httpx.ConnectError):
        await call(c)
    assert spare.seen == []


@pytest.mark.anyio
async def test_the_switch_is_kept_then_the_primary_comes_back(nodes, switches, monkeypatch):
    spare, primary = nodes(), nodes()
    port = dead_port()
    await call(client(port, spare))
    primary.sock.close()
    primary.sock = socket.create_server(("127.0.0.1", port))          # le nœud principal est de retour sur son adresse
    primary.port = port
    threading.Thread(target=primary._serve, daemon=True).start()
    await call(client(port, spare))
    assert primary.seen == [] and switches == [spare.port]            # pas encore l'heure de le réessayer
    monkeypatch.setattr(failover.time, "monotonic", lambda: 10**9)
    assert (await call(client(port, spare)))["port"] == port
    assert primary.seen == ["GET"] and switches == [spare.port, None]


@pytest.mark.anyio
async def test_while_switched_a_primary_with_a_bad_certificate_is_not_taken_back(nodes, switches, monkeypatch):
    spare, primary = nodes(), nodes()
    state = failover.state_of(1, "127.0.0.1", primary.port)
    state.current = ("127.0.0.1", spare.port)
    other = make_cert("autre")[0]
    assert (await call(client(primary.port, spare, pin=pem(other))))["port"] == spare.port
    assert primary.seen == [] and state.problems[("127.0.0.1", primary.port)] == failover.BAD_CERT


@pytest.mark.anyio
async def test_a_connect_timeout_switches_and_the_wait_is_short():
    seen = []

    def handler(r: httpx.Request):
        seen.append((r.url.host, r.headers["host"], r.extensions["timeout"]["connect"]))
        if r.url.host == "10.0.0.1":
            raise httpx.ConnectTimeout("muet", request=r)
        return httpx.Response(200, json={"data": 1})

    spec = failover.Failover(1, "lab", (failover.Endpoint("10.0.0.2", 8006, "x"),))
    c = ProxmoxClient("10.0.0.1", "kaji@pve", "kaji", SECRET, failover=spec, transport=httpx.MockTransport(handler))
    assert await call(c) == 1
    assert seen == [("10.0.0.1", "10.0.0.1:8006", failover.CONNECT_TIMEOUT), ("10.0.0.2", "10.0.0.2:8006", failover.CONNECT_TIMEOUT)]


@pytest.mark.anyio
async def test_the_console_uses_the_address_in_use_with_its_certificate(nodes, switches):
    spare = nodes()
    port = dead_port()
    other = make_cert("principal")[0]
    before = client(port, spare, pin=pem(other)).ws_target("/nodes/n/vncwebsocket", port=5900)[0]
    assert before.startswith(f"wss://127.0.0.1:{port}/")
    await call(client(port, spare, pin=pem(other)))
    url, headers, ctx = client(port, spare, pin=pem(other)).ws_target("/nodes/n/vncwebsocket", port=5900)
    assert url.startswith(f"wss://127.0.0.1:{spare.port}/") and "port=5900" in url and SECRET in headers["Authorization"]
    with socket.create_connection(("127.0.0.1", spare.port)) as raw, ctx.wrap_socket(raw) as tls:      # le contexte accepte CE certificat
        assert tls.version()
