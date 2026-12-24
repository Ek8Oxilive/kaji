"""Rapport de santé hebdomadaire (#628) : faux Proxmox strict (lecture seule), faux serveur SMTP local (STARTTLS compris), faux webhook Teams."""
import asyncio
import base64
import datetime as dt
import email
import json
import socket
import ssl
import threading
from datetime import datetime, timezone

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.alerts as AL
import app.healthreport as HR
import app.healthsend as HS
import app.routers.health_report as R
from app.config import get_settings
from app.crypto import decrypt
from app.db import get_engine
from app.deps import get_base_client_factory
from app.main import app
from app.models import AuditLog, HealthReport
from app.proxmox import ProxmoxClient

PWD = "un-mot-de-passe-solide"
SECRET = "s3cr3t-value-xyz"
SMTP_PASSWORD = "mot-de-passe-smtp-tres-secret"
HOOK = "https://prod.teams.example.org/workflows/abc?api-version=1&sig=secret-sig-xyz"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": SECRET}
MONDAY = datetime(2026, 11, 16, 7, 0, tzinfo=timezone.utc)          # lundi 08:00 à Paris
ST: dict = {}
CALLS: list[tuple[str, str]] = []


def stamp(days: int, now: datetime = MONDAY) -> int:
    return int((now + dt.timedelta(days=days, hours=1)).timestamp())


def disk(dev="/dev/sda", health="PASSED", wearout=95, model="SSD-A"):
    return {"devpath": dev, "health": health, "wearout": wearout, "model": model, "size": 1000, "type": "ssd"}


def cert(days=300, file="pveproxy-ssl.pem"):
    return {"filename": file, "notafter": stamp(days, datetime.now(timezone.utc)), "subject": "CN=x", "issuer": "CN=y"}


def _handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path.removeprefix("/api2/json")
    CALLS.append((request.method, p))
    if request.method != "GET" or (request.url.query and not p.startswith(("/access/", "/nodes/enzo/storage", "/nodes/enzo2/storage"))):
        return httpx.Response(400, json={"data": None})
    if ST.get("down"):
        return httpx.Response(500, json={"data": None, "message": SECRET})
    if p == "/nodes":
        return httpx.Response(200, json={"data": ST.get("nodes", [{"node": "enzo", "status": "online"}, {"node": "enzo2", "status": "online"}])})
    if p == "/cluster/resources":
        return httpx.Response(200, json={"data": ST.get("resources", [{"type": "node", "node": "enzo", "status": "online"}, {"type": "qemu", "vmid": 101, "node": "enzo", "name": "web"}])})
    if p == "/access/permissions":
        path = request.url.params["path"]
        if path == "/storage":
            return httpx.Response(200, json={"data": {path: ST.get("root", {})}})
        return httpx.Response(200, json={"data": {path: ST.get("rights", {"Datastore.Allocate": 1, "VM.Backup": 1})}})
    if p == "/nodes/enzo/storage" or p == "/nodes/enzo2/storage":
        return httpx.Response(200, json={"data": ST.get("storages", [{"storage": "backups", "shared": 1, "active": 1, "enabled": 1}])})
    if p.endswith("/storage/backups/content"):
        ts = int((datetime.now(timezone.utc) - dt.timedelta(days=ST.get("backup_age", 1), hours=1)).timestamp())
        return httpx.Response(200, json={"data": [{"volid": "backups:backup/vzdump-qemu-101-x.vma.zst", "vmid": 101, "ctime": ts, "subtype": "qemu"}]})
    parts = p.split("/")
    if len(parts) == 5 and parts[1] == "nodes":
        node, what = parts[2], f"{parts[3]}/{parts[4]}"
        if (node, what) in ST.get("forbidden", ()):
            return httpx.Response(403, json={"data": None})
        defaults = {"disks/list": [disk()], "certificates/info": [cert()], "apt/update": []}
        if what in defaults:
            return httpx.Response(200, json={"data": ST.get((node, what), defaults[what])})
    return httpx.Response(404, json={"data": None})


def factory(**kw):
    return ProxmoxClient(**kw, transport=httpx.MockTransport(_handler))


@pytest.fixture
def env(client):
    ST.clear(); CALLS.clear(); R._LAST_TEST.clear()
    app.dependency_overrides[get_base_client_factory] = lambda: factory
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    return client.post("/api/connections", json=BODY).json()["id"]


def url(cid, tail=""):
    return f"/api/connections/{cid}/health-report{tail}"


def body(**over):
    return {"enabled": True, "weekday": 0, "time": "08:00", "timezone": "Europe/Paris", "email_enabled": True, "smtp_host": "smtp.example.org", "smtp_port": 587,
            "smtp_security": "starttls", "smtp_user": "kaji", "smtp_password": SMTP_PASSWORD, "mail_from": "kaji@example.org", "mail_to": ["admin@example.org"], **over}


def saved(cid) -> HealthReport:
    with Session(get_engine()) as db:
        row = db.get(HealthReport, cid)
        db.expunge(row)
        return row


def audit_text() -> str:
    with Session(get_engine()) as db:
        return " ".join(f"{a.action} {a.status} {a.target} {a.detail}" for a in db.scalars(select(AuditLog)))


def preview(client, cid, **params):
    r = client.get(url(cid, "/preview"), params=params)
    assert r.status_code == 200, r.text
    return r.json()


def lines(report, key, level=None):
    section = next(s for s in report["sections"] if s["key"] == key)
    return [x["text"] for x in section["lines"] if level in (None, x["level"])]


# --- contenu du rapport

def test_healthy_cluster_says_all_good_and_only_reads(client, env):
    r = preview(client, env)
    assert r["warnings"] == 0 and r["unread"] == 0 and r["summary"] == "Tout va bien."
    assert r["subject"] == "[Kaji] Santé de lab : OK"
    assert "2 disque(s)" in r["text"] and "2 certificat(s)" in r["text"]
    assert CALLS and {m for m, _ in CALLS} == {"GET"}


def test_disks_certificates_and_updates_are_reported(client, env):
    ST[("enzo", "disks/list")] = [disk(health="FAILED"), disk("/dev/sdb", wearout=10), disk("/dev/sdc", health="UNKNOWN"), disk("/dev/sdd", wearout="N/A")]
    ST[("enzo", "certificates/info")] = [cert(10), cert(-3, "old.pem"), cert(31, "fine.pem")]
    ST[("enzo2", "apt/update")] = [{"Package": "pve-manager", "Version": "9.2", "OldVersion": "9.1"}]
    r = preview(client, env)
    disks = " | ".join(lines(r, "disks", "warn"))
    assert "/dev/sda" in disks and "FAILED" in disks and "/dev/sdb (SSD-A) : usure 90 %" in disks and "/dev/sdc" not in disks and "/dev/sdd" not in disks
    assert any("/dev/sdc" in x for x in lines(r, "disks", "info"))
    certs = lines(r, "certificates", "warn")
    assert len(certs) == 2 and "expire dans 10 jour(s)" in certs[0] and "EXPIRÉ" in certs[1]
    assert lines(r, "updates", "warn") == ["enzo2 : 1 paquet(s) à mettre à jour (pve-manager)"]
    assert r["warnings"] == 5 and r["subject"].endswith("5 à surveiller")


def test_thresholds_are_settings(client, env):
    ST[("enzo", "disks/list")] = [disk(wearout=40)]
    ST[("enzo", "certificates/info")] = [cert(45)]
    assert preview(client, env)["warnings"] == 0
    assert client.put(url(env), json=body(cert_days=60, wear_percent=60)).status_code == 200
    assert preview(client, env)["warnings"] == 2


@pytest.mark.parametrize("key,path", [("disks", "disks/list"), ("certificates", "certificates/info"), ("updates", "apt/update")])
def test_an_unreadable_part_is_never_reported_as_healthy(client, env, key, path):
    ST["forbidden"] = {("enzo", path)}
    r = preview(client, env)
    assert r["unread"] == 1 and "refusée" in lines(r, key, "unread")[0]
    assert r["summary"] != "Tout va bien." and "Tout va bien" not in r["text"] and r["subject"].endswith("incomplet")


def test_offline_node_and_unreachable_cluster(client, env):
    ST["nodes"] = [{"node": "enzo", "status": "online"}, {"node": "enzo2", "status": "offline"}]
    r = preview(client, env)
    assert "enzo2 : hors ligne" in lines(r, "nodes", "warn")[0]
    assert not any("/enzo2/" in p for _, p in CALLS)
    ST["down"] = True
    r = preview(client, env)
    assert r["unread"] == 1 and [s["key"] for s in r["sections"]] == ["nodes"] and "Tout va bien" not in r["text"] and SECRET not in r["text"]


def test_english_preview_does_not_change_the_saved_language(client, env):
    client.put(url(env), json=body())
    assert preview(client, env, lang="en")["summary"] == "All good."
    assert saved(env).lang == "fr"


def test_old_and_missing_backups_are_reported(client, env):
    assert lines(preview(client, env), "backups") == []
    ST["backup_age"] = 12
    r = preview(client, env)
    assert lines(r, "backups", "warn") == ["VM 101 (web) : dernière sauvegarde il y a 12 jour(s)"]
    client.put(url(env), json=body(backup_days=30))
    assert preview(client, env)["warnings"] == 0
    ST["resources"] = [{"type": "qemu", "vmid": 102, "node": "enzo"}, {"type": "node", "node": "enzo", "status": "online"}]
    assert lines(preview(client, env), "backups", "warn") == ["VM 102 : aucune sauvegarde"]


def test_hidden_backups_accuse_no_machine_and_never_say_all_good(client, env):
    ST["rights"], ST["backup_age"] = {}, 90
    r = preview(client, env)
    assert lines(r, "backups", "warn") == [] and any(x.startswith("Lecture impossible") for x in lines(r, "backups", "unread")) and r["summary"] != "Tout va bien." and "Toutes les machines" not in r["text"]


def test_hidden_backup_storages_accuse_no_machine(client, env):
    ST["storages"] = []
    r = preview(client, env)
    assert lines(r, "backups", "warn") == [] and any(x.startswith("Aucun stockage de sauvegarde visible") for x in lines(r, "backups", "unread"))
    assert r["summary"] != "Tout va bien." and "Toutes les machines" not in r["text"]


def test_cluster_without_backup_storage_is_said(client, env):
    ST["storages"], ST["root"] = [], {"Datastore.Audit": 1}
    r = preview(client, env)
    assert lines(r, "backups", "warn") == ["Aucun stockage de sauvegarde configuré sur ce cluster.", "VM 101 (web) : aucune sauvegarde"]


# --- réglages, secrets, rôles

def test_secrets_are_encrypted_and_never_returned(client, env):
    r = client.put(url(env), json=body(teams_enabled=True, teams_url=HOOK))
    assert r.status_code == 200, r.text
    for text in (r.text, client.get(url(env)).text, audit_text()):
        assert SMTP_PASSWORD not in text and "secret-sig-xyz" not in text
    assert r.json()["has_password"] and r.json()["has_webhook"] and r.json()["next_run"]
    row = saved(env)
    key = get_settings().kaji_secret_key
    assert SMTP_PASSWORD not in row.smtp_password_enc and decrypt(key, row.smtp_password_enc) == SMTP_PASSWORD and decrypt(key, row.teams_url_enc) == HOOK


def test_secrets_are_kept_unless_replaced_and_password_never_follows_another_server(client, env):
    client.put(url(env), json=body(teams_enabled=True, teams_url=HOOK))
    assert client.put(url(env), json=body(smtp_password=None, teams_enabled=True)).json()["has_webhook"]
    assert saved(env).smtp_password_enc
    for change in ({"smtp_host": "evil.example.net"}, {"smtp_port": 25}, {"smtp_security": "tls"}, {"smtp_user": "autre"}):
        r = client.put(url(env), json=body(smtp_password=None, **change))
        assert r.status_code == 422 and "mot de passe" in r.json()["detail"], change
    assert saved(env).smtp_host == "smtp.example.org"
    r = client.put(url(env), json=body(smtp_user="", smtp_password=None, clear_teams_url=True))
    assert r.status_code == 200 and not r.json()["has_password"] and not r.json()["has_webhook"]


@pytest.mark.parametrize("over", [
    {"timezone": "Mars/Olympus"}, {"smtp_host": "a b"}, {"smtp_host": "x.org/path"}, {"mail_to": ["a@b.org\r\nBcc: x@y.org"]}, {"mail_from": "pas-une-adresse"},
    {"smtp_user": "a\r\nb"}, {"mail_to": []}, {"smtp_security": "none"}, {"email_enabled": False}, {"teams_enabled": True},
    {"teams_enabled": True, "teams_url": "https://10.0.0.1/hook"}, {"teams_enabled": True, "teams_url": "http://127.0.0.1/hook"}, {"time": "25:00"}, {"mail_to": ["a@b.org"] * 11},
])
def test_bad_settings_are_refused_without_echoing_them(client, env, over):
    r = client.put(url(env), json=body(**over))
    assert r.status_code == 422, r.text
    assert SMTP_PASSWORD not in r.text
    assert not client.get(url(env)).json()["enabled"]


def test_delete_needs_confirmation_and_connection_removal_drops_secrets(client, env):
    client.put(url(env), json=body())
    assert client.delete(url(env)).status_code == 400
    assert client.delete(url(env), params={"confirm": True}).status_code == 200
    client.put(url(env), json=body())
    assert client.delete(f"/api/connections/{env}").status_code == 204
    with Session(get_engine()) as db:
        assert db.get(HealthReport, env) is None


@pytest.mark.parametrize("role", ["viewer", "operator"])
def test_only_administrators(client, env, role):
    client.post("/api/kaji-users", json={"username": "bob", "password": PWD, "role": role})
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"username": "bob", "password": PWD}).status_code == 200
    for method, tail in (("get", ""), ("put", ""), ("delete", "?confirm=true"), ("get", "/preview"), ("post", "/test?channel=email&confirm=true")):
        kw = {"json": body()} if method == "put" else {}
        assert getattr(client, method)(url(env, tail), **kw).status_code == 403, (method, tail)


# --- faux SMTP

class FakeSmtp:
    """Petit serveur SMTP : EHLO, STARTTLS, AUTH PLAIN, MAIL, RCPT, DATA."""

    def __init__(self, context=None, refuse_auth=False):
        self.context, self.refuse_auth = context, refuse_auth
        self.log: list[str] = []
        self.messages: list[bytes] = []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                self._talk(conn)
            except (OSError, ssl.SSLError):
                pass

    def _talk(self, conn):
        f = conn.makefile("rb")
        conn.sendall(b"220 fake\r\n")
        tls = False
        while line := f.readline():
            text = line.decode().strip()
            self.log.append(("TLS " if tls else "CLAIR ") + text)
            verb = text.split(" ")[0].upper()
            if verb == "EHLO":
                extra = [b"AUTH PLAIN"] + ([b"STARTTLS"] if self.context and not tls else [])
                conn.sendall(b"250-fake\r\n" + b"".join(b"250-" + e + b"\r\n" for e in extra) + b"250 OK\r\n")
            elif verb == "STARTTLS" and self.context:
                conn.sendall(b"220 go\r\n")
                conn = self.context.wrap_socket(conn, server_side=True)
                f, tls = conn.makefile("rb"), True
            elif verb == "AUTH":
                conn.sendall(b"535 non\r\n" if self.refuse_auth else b"235 ok\r\n")
            elif verb == "DATA":
                conn.sendall(b"354 go\r\n")
                data = b""
                while (part := f.readline()) != b".\r\n":
                    data += part
                self.messages.append(data)
                conn.sendall(b"250 ok\r\n")
            elif verb == "QUIT":
                conn.sendall(b"221 bye\r\n")
                return
            else:
                conn.sendall(b"250 ok\r\n")


def self_signed(tmp_path, name="smtp.example.org"):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(timezone.utc)
    crt = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key()).serial_number(1)
           .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=2))
           .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
           .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
           .sign(key, hashes.SHA256()))
    pem = tmp_path / "c.pem"
    pem.write_bytes(crt.public_bytes(serialization.Encoding.PEM) + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(pem)
    return server, ssl.create_default_context(cafile=pem)


@pytest.fixture
def smtp(tmp_path, monkeypatch):
    server_context, trust = self_signed(tmp_path)
    fake = FakeSmtp(server_context)

    async def local(host):
        return "127.0.0.1"
    monkeypatch.setattr(AL, "safe_address", local)
    monkeypatch.setattr(HS, "_tls_context", lambda: trust)
    yield fake
    fake.sock.close()


def send_test(client, cid, channel="email"):
    R._LAST_TEST.clear()
    r = client.post(url(cid, "/test"), params={"channel": channel, "confirm": True})
    assert r.status_code == 200, r.text
    return r.json()


def test_mail_goes_out_encrypted_with_authentication(client, env, smtp):
    client.put(url(env), json=body(smtp_port=smtp.port, mail_to=["a@example.org", "b@example.org"]))
    assert send_test(client, env) == {"sent": True, "error": None}
    auth = [x for x in smtp.log if "AUTH" in x.upper() and "EHLO" not in x]
    assert auth and all(x.startswith("TLS ") for x in auth)
    assert base64.b64decode(auth[0].split()[-1]).split(b"\0")[-1].decode() == SMTP_PASSWORD
    assert sum(x.startswith("TLS rcpt") for x in smtp.log) == 2
    msg = email.message_from_bytes(smtp.messages[0])
    assert str(email.header.make_header(email.header.decode_header(msg["Subject"]))).startswith("[TEST] [Kaji] Santé de lab")
    assert "Tout va bien." in msg.get_payload(decode=True).decode()
    assert SMTP_PASSWORD not in audit_text() and "health-report-test started" in audit_text()


def test_no_password_in_clear_when_starttls_is_missing(client, env, smtp):
    smtp.context = None                                      # serveur (ou intermédiaire) qui ne propose pas STARTTLS
    client.put(url(env), json=body(smtp_port=smtp.port))
    out = send_test(client, env)
    assert not out["sent"] and "STARTTLS" in out["error"] and not smtp.messages
    assert not any("AUTH " in x.upper() and "EHLO" not in x for x in smtp.log)


def test_certificate_is_checked_against_the_name(client, env, smtp):
    client.put(url(env), json=body(smtp_port=smtp.port, smtp_host="autre.example.org"))
    out = send_test(client, env)
    assert not out["sent"] and "certificat" in out["error"] and not smtp.messages


def test_refused_password_gives_no_server_text(client, env, smtp):
    smtp.refuse_auth = True
    client.put(url(env), json=body(smtp_port=smtp.port))
    assert send_test(client, env) == {"sent": False, "error": "identifiants refusés par le serveur SMTP"}


@pytest.mark.parametrize("address", ["127.0.0.1", "169.254.169.254", "10.0.0.9"])
def test_smtp_host_resolving_to_a_local_address_is_never_contacted(client, env, monkeypatch, address):
    async def resolve(host):
        return [address]
    monkeypatch.setattr(AL, "_resolve", resolve)

    def boom(*a, **k):
        raise AssertionError("connexion tentée")
    monkeypatch.setattr(HS, "_send", boom)
    client.put(url(env), json=body())
    out = send_test(client, env)
    assert not out["sent"] and "refusée" in out["error"]


def test_test_needs_confirmation_saved_settings_and_is_rate_limited(client, env, smtp):
    assert client.post(url(env, "/test?channel=email&confirm=true")).status_code == 409
    client.put(url(env), json=body(smtp_port=smtp.port))
    assert client.post(url(env, "/test?channel=email")).status_code == 400
    assert client.post(url(env, "/test?channel=teams&confirm=true")).status_code == 409
    assert client.post(url(env, "/test?channel=email&confirm=true")).status_code == 200
    assert client.post(url(env, "/test?channel=email&confirm=true")).status_code == 429
    assert len(smtp.messages) == 1


# --- Teams et planification

@pytest.fixture
def posts(monkeypatch):
    sent: list[tuple[str, dict]] = []

    async def post(target, payload):
        sent.append((target, payload))
        return not ST.get("hook_fails")
    monkeypatch.setattr(AL, "post_json", post)
    return sent


def test_teams_receives_an_adaptive_card(client, env, posts):
    client.put(url(env), json=body(email_enabled=False, teams_enabled=True, teams_url=HOOK))
    assert send_test(client, env, "teams")["sent"]
    target, payload = posts[0]
    assert target == HOOK and payload["type"] == "message" and "Tout va bien." in payload["text"]
    card = payload["attachments"][0]
    assert card["contentType"] == "application/vnd.microsoft.card.adaptive" and card["content"]["type"] == "AdaptiveCard"
    assert card["content"]["body"][0]["text"].startswith("[TEST]")
    assert len(json.dumps(HS.teams_body("s", "x" * 100_000))) < 50_000


def run(now):
    with Session(get_engine()) as db:
        return asyncio.run(HR.run_due(db, factory, now))


def test_weekly_send_happens_once_at_the_set_minute(client, env, posts):
    client.put(url(env), json=body(email_enabled=False, teams_enabled=True, teams_url=HOOK))
    assert run(MONDAY - dt.timedelta(minutes=1)) == [] and run(MONDAY + dt.timedelta(days=1)) == []
    assert run(MONDAY) == [env] and run(MONDAY + dt.timedelta(seconds=30)) == []
    assert len(posts) == 1 and not posts[0][1]["text"].startswith("[TEST]")
    assert saved(env).last_status == "ok" and "health-report-send started" in audit_text()
    assert run(MONDAY + dt.timedelta(days=7)) == [env] and len(posts) == 2


def test_disabled_report_is_not_sent_and_failure_is_recorded(client, env, posts):
    on = body(email_enabled=False, teams_enabled=True, teams_url=HOOK)
    client.put(url(env), json={**on, "enabled": False})
    assert run(MONDAY) == [] and not posts
    client.put(url(env), json=on)
    ST["hook_fails"] = True
    assert run(MONDAY) == [env]
    row = saved(env)
    assert row.last_status == "error" and "Teams" in row.last_detail and "secret-sig-xyz" not in row.last_detail + audit_text()


def test_secret_rotation_reencrypts_the_report_secrets(client, env):
    from app.secretrotate import rotate_secret_key
    client.put(url(env), json=body(teams_enabled=True, teams_url=HOOK))
    old = get_settings().kaji_secret_key
    with Session(get_engine()) as db:
        assert rotate_secret_key(db, "une-nouvelle-cle-bien-longue-0123456789", old).reports == 2
    row = saved(env)
    assert decrypt("une-nouvelle-cle-bien-longue-0123456789", row.smtp_password_enc) == SMTP_PASSWORD
    assert decrypt("une-nouvelle-cle-bien-longue-0123456789", row.teams_url_enc) == HOOK
