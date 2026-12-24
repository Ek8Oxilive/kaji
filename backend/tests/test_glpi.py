"""Tickets GLPI (#640) : file d'envoi, unicité, essais espacés, plafond, suivi de résolution, client HTTP. Faux GLPI strict (`fake_glpi.py`), aucun réseau sauf un serveur TLS local."""
import asyncio
import datetime as dt
import logging
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.alerts as AL
from app import glpi, glpiclient
from app.config import get_settings
from app.crypto import encrypt
from app.db import get_engine
from app.models import AlertEvent, AuditLog, GlpiSettings, GlpiTicket
from tests.fake_glpi import APP, USER, FakeGlpi, serve
from tests.test_alerts import BODY, PWD, ST, factory, node, notifier, rule

T0 = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
URL = "https://glpi.example.org"


def at(minutes):
    return T0 + timedelta(minutes=minutes)


def new_db():
    return Session(get_engine())


def configure(**over):
    key = get_settings().kaji_secret_key
    row = dict(id=1, enabled=True, url=URL, app_token_enc=encrypt(key, APP), user_token_enc=encrypt(key, USER), kaji_url="https://kaji.example.org", max_per_hour=10)
    with new_db() as db:
        db.merge(GlpiSettings(**{**row, **over}))
        db.commit()


@pytest.fixture
def fake(client, monkeypatch):
    ST.clear()
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    f = FakeGlpi()
    f.cid = client.post("/api/connections", json=BODY).json()["id"]
    f.client = client

    async def public(host):
        return "192.0.2.10"
    monkeypatch.setattr(AL, "safe_address", public)
    monkeypatch.setattr(glpiclient, "_transport", lambda ca: f.transport())
    configure()
    return f


def evaluate(now):
    with new_db() as db:
        return asyncio.run(AL.evaluate(db, factory, now, notifier))


def send(now):
    with new_db() as db:
        return asyncio.run(glpi.run_pass(db, now))


def rows():
    with new_db() as db:
        out = list(db.scalars(select(GlpiTicket).order_by(GlpiTicket.id)))
        db.expunge_all()
        return out


def fire(fake, names=("enzo",), start=0, **over):
    """Déclenche une alerte par nœud à `start` + 5 min."""
    over = {"open_ticket": True, **over}
    rid = rule(fake.cid, **over)
    ST["res"] = [node(n, cpu=0.93) for n in names]
    evaluate(at(start)); evaluate(at(start + 5))
    return rid


# ------------------------------------------------------------------ cas nominal
def test_a_firing_alert_opens_exactly_one_ticket_whatever_the_number_of_passes(fake):
    fire(fake)
    assert not fake.calls                                         # l'évaluation n'envoie rien elle-même
    for m in (5, 6, 7, 60, 600):
        evaluate(at(m)); send(at(m))
    assert len(fake.tickets) == 1 and fake.logins == 1 and not fake.sessions          # une seule session, fermée
    t = fake.tickets[101]
    [row] = rows()
    assert t["name"].startswith("[Kaji] ALERTE CPU haut : CPU 93 % sur enzo") and t["name"].endswith(f"[{row.ref}]") and "lab" in t["name"]
    for part in ("Connexion Proxmox : lab", "Sujet : enzo", "Mesure : 93 %", "Seuil : 80 %", "24/12/2026 12:05 UTC", 'href="https://kaji.example.org/#/tasks"', row.ref):
        assert part in t["content"], part
    assert (row.state, row.ticket_id, row.attempts, row.error) == ("created", 101, 0, None) and "entities_id" not in row.content


def test_no_ticket_without_the_box_or_without_glpi(fake):
    fire(fake, open_ticket=False)
    assert send(at(6)) == 0 and rows() == []
    configure(enabled=False)
    fire(fake, names=("autre",), start=10)
    assert send(at(20)) == 0 and rows() == [] and not fake.calls


def test_a_pending_alert_that_falls_back_never_reaches_glpi(fake):
    rule(fake.cid, open_ticket=True)
    ST["res"] = [node(cpu=0.95)]
    evaluate(at(0))
    ST["res"] = [node(cpu=0.1)]
    evaluate(at(2))
    assert send(at(3)) == 0 and rows() == []


def test_entity_and_category_are_used(fake):
    configure(entity_id=2, category_id=5)
    fire(fake); send(at(6))
    assert (fake.tickets[101]["entities_id"], fake.tickets[101]["itilcategories_id"]) == (2, 5)
    configure(entity_id=0)                                        # l'entité racine est un choix valable, pas « vide »
    fire(fake, names=("n2",), start=10); send(at(16))
    assert "POST changeActiveEntities" in fake.calls and fake.tickets[102]["entities_id"] == 0


def test_hostile_text_is_neutralised(fake):
    fire(fake, name='<img src=x onerror="a()"> &lt;b&gt;')
    send(at(6))
    t = fake.tickets[101]
    assert "<img" not in t["content"] + t["name"] and "&lt;" not in t["content"] + t["name"] and "‹img src=x onerror=&quot;a()&quot;›" in t["content"]


def test_a_long_title_keeps_the_reference(fake):
    fire(fake, names=("n" * 60,), name="r" * 80)
    with new_db() as db:
        row = db.scalars(select(GlpiTicket)).one()
        assert len(row.title) <= 250 and row.title.endswith(f"[{row.ref}]")
        ev = db.get(AlertEvent, row.event_id)
        r = db.get(AL.AlertRule, row.rule_id)
        glpi.on_alert(db, r, ev, "firing", "x" * 900, at(6))
        db.commit()
        row = db.scalars(select(GlpiTicket)).one()                # toujours une seule ligne par alerte
        assert len(row.title) <= 250 and row.title.endswith(f"[{row.ref}]")


def test_failed_tasks_open_a_ticket_without_follow_up(fake):
    rule(fake.cid, open_ticket=True, kind="task_failed", threshold=0, cursor=5)
    ST["tasks"] = [{"type": "vzdump", "id": "100", "node": "enzo", "status": "job errors", "endtime": 10}]
    evaluate(at(0)); send(at(0)); evaluate(at(1)); send(at(1))
    assert len(fake.tickets) == 1 and "job errors" in fake.tickets[101]["content"] and "Mesure" not in fake.tickets[101]["content"] and not fake.followups


def test_age_rules_show_days_and_an_unreadable_measure_shows_none():
    for kind in ("backup", "snapshot"):
        r = AL.AlertRule(kind=kind, threshold=7)
        assert glpi._measure(r, 12) == [("Mesure", "12 j"), ("Seuil", "7 j")] and glpi._measure(r, 0) == [("Seuil", "7 j")]
    assert glpi._measure(AL.AlertRule(kind="node_offline", threshold=0), 0) == []


# ------------------------------------------------------------------ résolution
def test_resolution_adds_one_follow_up_and_leaves_the_ticket_open(fake):
    fire(fake); send(at(6))
    ST["res"] = [node(cpu=0.1)]
    for m in (7, 8, 9):
        evaluate(at(m)); send(at(m))
    [f] = fake.followups
    assert f["items_id"] == 101 and "RÉSOLU" in f["content"] and rows()[0].ref + "-FIN" in f["content"] and fake.tickets[101]["status"] == 1
    assert rows()[0].followup == "done"


def test_an_alert_resolved_before_the_ticket_left_gets_both(fake):
    fire(fake)
    fake.down = True
    send(at(5))
    ST["res"] = [node(cpu=0.1)]
    evaluate(at(6))
    fake.down = False
    send(at(8))
    assert len(fake.tickets) == 1 and len(fake.followups) == 1


def test_a_lost_follow_up_answer_does_not_write_it_twice(fake):
    fire(fake); send(at(6))
    ST["res"] = [node(cpu=0.1)]
    evaluate(at(7))
    fake.lose = {"ITILFollowup"}
    send(at(7))
    assert rows()[0].followup == "queued"
    send(at(10))
    assert len(fake.followups) == 1 and rows()[0].followup == "done"


def test_a_refused_follow_up_is_given_up_and_shown(fake):
    fire(fake); send(at(6))
    fake.tickets[101]["status"] = 6                               # ticket clos
    ST["res"] = [node(cpu=0.1)]
    evaluate(at(7))
    for m in range(7, 2000, 5):
        send(at(m))
    [row] = rows()
    assert (row.state, row.followup) == ("created", "failed") and "refusé" in row.error and fake.calls.count("POST ITILFollowup") == glpi.MAX_ATTEMPTS


# ------------------------------------------------------------------ unicité : réponse perdue, redémarrage
def test_a_lost_answer_after_creation_finds_the_ticket_instead_of_creating_another(fake):
    fire(fake)
    fake.lose = {"Ticket"}
    send(at(5))
    [row] = rows()
    assert (row.state, row.attempts, row.ticket_id) == ("queued", 1, None) and row.posted_at and len(fake.tickets) == 1 and "délai" in row.error
    assert send(at(6)) == 0                                       # pas de nouvel essai avant l'heure
    send(at(8))
    assert len(fake.tickets) == 1 and rows()[0].ticket_id == 101 and rows()[0].state == "created"


def test_the_search_covers_other_entities_and_an_edited_title(fake):
    fire(fake)
    fake.lose, fake.move_to = {"Ticket"}, 2                       # une règle métier de GLPI a déplacé le ticket
    send(at(5))
    fake.tickets[101]["name"] = "titre refait par un technicien"
    send(at(8))
    assert len(fake.tickets) == 1 and rows()[0].ticket_id == 101


def test_nothing_is_created_when_the_search_itself_fails(fake):
    fire(fake)
    fake.lose = {"Ticket"}
    send(at(5))
    fake.refuse["GET Ticket"] = (401, ["ERROR_RIGHT_MISSING", "x"])
    send(at(8))
    assert fake.calls.count("POST Ticket") == 1 and rows()[0].attempts == 2 and rows()[0].state == "queued"


def test_a_crash_during_the_post_is_recovered_after_restart(fake, monkeypatch):
    fire(fake)
    real = glpiclient.GlpiSession.add

    async def crash(self, *a):
        await real(self, *a)
        raise KeyboardInterrupt                                   # le processus meurt juste après la création
    monkeypatch.setattr(glpiclient.GlpiSession, "add", crash)
    with pytest.raises(KeyboardInterrupt):
        send(at(5))
    monkeypatch.setattr(glpiclient.GlpiSession, "add", real)
    assert rows()[0].posted_at is not None and rows()[0].state == "queued" and len(fake.tickets) == 1
    assert send(at(6)) == 0                                       # GLPI a le temps de finir avant la recherche
    send(at(8))
    assert len(fake.tickets) == 1 and rows()[0].ticket_id == 101


def test_the_queue_row_is_saved_with_the_alert_even_if_the_webhook_kills_the_process(fake):
    rule(fake.cid, open_ticket=True, webhook_enc=encrypt(get_settings().kaji_secret_key, "https://hooks.example.org/x"))
    ST["res"] = [node(cpu=0.93)]
    evaluate(at(0))

    async def dies(*a):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt), new_db() as db:
        asyncio.run(AL.evaluate(db, factory, at(5), dies))
    assert len(rows()) == 1
    evaluate(at(6)); send(at(6)); evaluate(at(7)); send(at(7))
    assert len(fake.tickets) == 1


def test_a_reused_event_id_does_not_inherit_an_old_ticket(fake):
    rid = fire(fake); send(at(6))
    with new_db() as db:                                          # alerte supprimée sans sa ligne d'envoi : SQLite réutilise l'identifiant
        db.delete(db.scalars(select(AlertEvent)).one()); db.commit()
    old = rows()[0]
    evaluate(at(10)); evaluate(at(15))
    [row] = rows()
    assert row.event_id == old.event_id and row.ref != old.ref and row.state == "queued" and row.rule_id == rid


# ------------------------------------------------------------------ pannes
def test_a_wrong_token_is_retried_with_growing_delays_then_given_up_without_leaking(fake, caplog):
    configure(user_token_enc=encrypt(get_settings().kaji_secret_key, "mauvais-jeton-secret-000"))
    fire(fake, names=("a", "b"))
    with caplog.at_level(logging.DEBUG):
        tries = [m for m in range(5, 1500) if send(at(m))]
    gaps = [b - a for a, b in zip(tries, tries[1:])]
    assert gaps == [int(d.total_seconds()) // 60 + 1 for d in glpi.DELAYS] and fake.logins == glpi.MAX_ATTEMPTS      # (+ 1 : passages à la minute) une connexion par passage, pas une par ticket
    assert {(r.state, r.error) for r in rows()} == {("failed", "jeton utilisateur refusé par GLPI")} and not fake.tickets
    with new_db() as db:
        text = caplog.text + " ".join(f"{a.target} {a.detail}" for a in db.scalars(select(AuditLog))) + " ".join(str(r.error) for r in rows())
    assert "mauvais-jeton" not in text and APP not in text and "user_token" not in text


def test_a_failure_is_visible_in_the_alert_then_the_link(fake):
    fire(fake)
    fake.down = True
    send(at(5))
    ev = fake.client.get(f"/api/connections/{fake.cid}/alerts/events").json()[0]["ticket"]
    assert ev["state"] == "queued" and "délai" in ev["error"] and ev["next_at"].startswith("2026-12-24T12:07") and ev["url"] is None
    fake.down = False
    send(at(8))
    ev = fake.client.get(f"/api/connections/{fake.cid}/alerts/events").json()[0]["ticket"]
    assert ev == {"state": "created", "id": 101, "url": f"{URL}/front/ticket.form.php?id=101", "error": None, "followup": None, "next_at": None}


def test_one_refused_ticket_does_not_block_the_others(fake):
    fire(fake, names=("a", "b"))
    fake.rights["ticket"] = 1
    send(at(5))
    assert fake.calls.count("POST Ticket") == 2 and {r.attempts for r in rows()} == {1} and "refusé" in rows()[0].error


def test_an_unreachable_glpi_never_raises_out_of_the_pass(fake, monkeypatch):
    fire(fake)

    async def nowhere(host):
        return None
    monkeypatch.setattr(AL, "safe_address", nowhere)
    send(at(5))
    assert "KAJI_WEBHOOK_ALLOW_PRIVATE" in rows()[0].error and not fake.calls


def test_the_loop_survives_errors_and_does_not_delay_alerts(fake, monkeypatch):
    """Boucle réelle du planificateur : GLPI bloqué, les alertes continuent d'être évaluées."""
    from app import scheduler
    seen, stuck = [], []

    async def hang(db, now=None):
        stuck.append(1)
        if len(stuck) == 1:
            raise RuntimeError("panne")
        await asyncio.sleep(60)

    async def fake_eval(db, factory):
        seen.append(1)
    monkeypatch.setattr(glpi, "run_pass", hang)
    monkeypatch.setattr(AL, "evaluate", fake_eval)
    real_loop = glpi.loop
    monkeypatch.setattr(glpi, "loop", lambda sf: real_loop(sf, interval=0.01))

    async def main():
        t = asyncio.create_task(scheduler.loop(factory, new_db, interval=0.01, alerts_every=0))
        await asyncio.sleep(0.5)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        await asyncio.sleep(0)
        return [x for x in asyncio.all_tasks() if x is not asyncio.current_task() and not x.done() and not x.cancelling()]
    assert asyncio.run(main()) == [] and len(stuck) == 2 and len(seen) > 3


# ------------------------------------------------------------------ rafale
def test_a_burst_is_capped_signalled_and_resumes_only_for_alerts_still_firing(fake):
    configure(max_per_hour=3)
    names = [f"n{i}" for i in range(8)]
    fire(fake, names=names)
    for m in range(5, 30):
        evaluate(at(m)); send(at(m))
    assert len(fake.tickets) == 3 and [r.state for r in rows()].count("waiting") == 5 and glpi.CAPPED == rows()[-1].error
    with new_db() as db:
        caps = [a.detail for a in db.scalars(select(AuditLog).where(AuditLog.action == "glpi-cap"))]
    assert caps == ["plafond atteint : 5 alerte(s) sans ticket pour l'instant"]
    ST["res"] = [node(n, cpu=0.93 if n in ("n0", "n1", "n2", "n7") else 0.1) for n in names]            # n3 à n6 rentrent dans l'ordre
    evaluate(at(31)); send(at(31))
    assert [r.state for r in rows()].count("skipped") == 4 and len(fake.tickets) == 3 and not fake.followups
    send(at(66))
    assert len(fake.tickets) == 4 and "n7" in fake.tickets[104]["name"]


def test_failed_tasks_over_the_cap_are_not_sent_hours_later(fake):
    configure(max_per_hour=2)
    rule(fake.cid, open_ticket=True, kind="task_failed", threshold=0, cursor=5)
    ST["tasks"] = [{"type": "vzdump", "id": str(i), "node": "enzo", "status": "err", "endtime": 10 + i} for i in range(6)]
    evaluate(at(0)); send(at(0)); send(at(120))
    assert len(fake.tickets) == 2 and [r.state for r in rows()].count("skipped") == 4


def test_the_cap_survives_a_lost_answer_and_counts_unsure_tickets(fake):
    configure(max_per_hour=1)
    fire(fake, names=("a", "b"))
    fake.lose = {"Ticket"}
    send(at(5)); send(at(6)); send(at(8))
    assert len(fake.tickets) == 1 and sorted(r.state for r in rows()) == ["created", "waiting"]


def test_the_cap_counts_the_hour_of_the_last_send_not_of_a_refused_one(fake):
    configure(max_per_hour=1)
    fire(fake, names=("a", "b"))
    fake.rights["ticket"] = 1 | 1024
    send(at(5))
    fake.rights["ticket"] |= 4
    send(at(8)); send(at(66))
    assert len(fake.tickets) == 1
    send(at(69))
    assert len(fake.tickets) == 2


# ------------------------------------------------------------------ réglages qui changent
def test_disabling_drops_what_was_never_sent_and_fixing_the_settings_retries_now(fake):
    fire(fake)
    fake.refuse["GET initSession"] = (401, ["ERROR_GLPI_LOGIN_USER_TOKEN", "x"])
    for m in range(5, 1500, 5):
        send(at(m))
    assert rows()[0].state == "failed"
    fake.refuse.clear()
    with new_db() as db:
        glpi.rearm(db, at(1500)); db.commit()
    send(at(1500))
    assert len(fake.tickets) == 1
    fire(fake, names=("z",), start=1600)
    with new_db() as db:
        glpi.drop_unsent(db); db.commit()
    send(at(1700))
    assert rows()[-1].state == "skipped" and len(fake.tickets) == 1


def test_rearming_keeps_the_delay_of_a_post_that_may_still_be_running(fake):
    fire(fake)
    fake.lose = {"Ticket"}
    send(at(5))
    with new_db() as db:
        glpi.rearm(db, at(6)); db.commit()
    assert send(at(6)) == 0


def test_a_changed_address_never_writes_a_follow_up_in_a_foreign_ticket(fake):
    fire(fake); send(at(6))
    configure(url="https://autre.example.org")
    ST["res"] = [node(cpu=0.1)]
    evaluate(at(7)); send(at(7))
    assert not fake.followups and rows()[0].followup == "failed" and glpi.view(rows()[0])["url"].startswith(URL)


# ------------------------------------------------------------------ client HTTP
def session(url=URL, user=USER, ca=None):
    return glpiclient.GlpiSession(url, APP, user, ca)


async def _open(**kw):
    async with session(**kw):
        pass


@pytest.mark.parametrize("status, data, words", [
    (302, None, "redirige"), (200, {"autre": 1}, "n'est pas l'API"), (503, None, "503"), (400, ["ERROR_NOT_ALLOWED_IP", "secret 10.1.2.3"], "adresse IP"),
    (400, ["ERROR_INCONNUE", "texte de GLPI"], "ERROR_INCONNUE"), (400, ["<b>x</b>"], "400")])
def test_answers_become_reasons_without_glpi_text(fake, status, data, words):
    fake.refuse["GET initSession"] = (status, data)
    with pytest.raises(glpiclient.GlpiError) as e:
        asyncio.run(_open())
    assert words in str(e.value) and "secret" not in str(e.value) and "texte" not in str(e.value) and "<b>" not in str(e.value) and e.value.sessionless


def test_html_page_huge_answer_and_http_are_refused(fake, monkeypatch):
    for content, words in ((b"<html>", "n'est pas l'API"), (b"[" + b"1," * 1_500_000, "trop longue")):
        monkeypatch.setattr(glpiclient, "_transport", lambda ca, c=content: httpx.MockTransport(lambda r: httpx.Response(200, content=c)))
        with pytest.raises(glpiclient.GlpiError, match=words):
            asyncio.run(_open())
    with pytest.raises(glpiclient.GlpiError, match="https"):
        asyncio.run(_open(url="http://glpi.example.org"))


def test_the_request_goes_to_the_checked_address_with_the_real_name(fake, monkeypatch):
    seen = []

    def handler(r):
        seen.append((str(r.url), r.headers["host"], r.extensions.get("sni_hostname")))
        return httpx.Response(503)
    monkeypatch.setattr(glpiclient, "_transport", lambda ca: httpx.MockTransport(handler))
    with pytest.raises(glpiclient.GlpiError):
        asyncio.run(_open(url="https://glpi.example.org:8443/glpi"))
    assert seen == [("https://192.0.2.10:8443/glpi/apirest.php/initSession", "glpi.example.org:8443", "glpi.example.org")]


def make_cert(tmp_path, name="glpi.example.org"):
    """Autorité interne et certificat de serveur qu'elle signe."""
    now = dt.datetime.now(dt.timezone.utc)

    def build(subject, issuer, key, signer, *ext):
        b = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)])).issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer)]))
             .public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=2)))
        for e, critical in ext:
            b = b.add_extension(e, critical)
        return b.sign(signer, hashes.SHA256())
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    usage = x509.KeyUsage(False, False, False, False, False, True, True, False, False)
    ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca = build("CA interne", "CA interne", ca_key, ca_key, (x509.BasicConstraints(True, None), True), (usage, True), (ski, False))
    leaf = build(name, "CA interne", key, ca_key, (x509.SubjectAlternativeName([x509.DNSName(name)]), False), (x509.BasicConstraints(False, None), True),
                 (x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski), False))
    (tmp_path / "c.pem").write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return str(tmp_path / "c.pem"), str(tmp_path / "k.pem"), ca.public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture
def tls(tmp_path, monkeypatch, client):
    async def local(host):
        return "127.0.0.1"
    monkeypatch.setattr(AL, "safe_address", local)
    servers = []

    def start(name="glpi.example.org", slow=0):
        cert, key, ca = make_cert(tmp_path, name)
        f = FakeGlpi("/glpi")
        servers.append(serve(f, cert, key, slow=slow))
        return f, f"https://glpi.example.org:{servers[-1].server_address[1]}/glpi", ca
    yield start
    for s in servers:
        s.shutdown()


def test_real_tls_internal_authority_name_and_verification(tls):
    f, url, ca = tls()
    asyncio.run(_open(url=url, ca=ca))
    assert f.calls == ["GET initSession", "GET killSession"]
    with pytest.raises(glpiclient.GlpiError, match="certificat"):                    # autorité inconnue : aucun jeton n'est parti
        asyncio.run(_open(url=url))
    assert len(f.calls) == 2
    f, url, ca = tls(name="autre.example.org")
    with pytest.raises(glpiclient.GlpiError, match="certificat"):                    # bonne autorité, mauvais nom
        asyncio.run(_open(url=url, ca=ca))
    assert not f.calls


def test_a_slow_server_is_abandoned_quickly(tls, monkeypatch):
    monkeypatch.setattr(glpiclient, "CALL_TIMEOUT", 0.3)
    _, url, ca = tls(slow=2)
    start = time.monotonic()
    with pytest.raises(glpiclient.GlpiError, match="délai"):
        asyncio.run(_open(url=url, ca=ca))
    assert time.monotonic() - start < 1.5


def test_loopback_and_private_addresses_are_refused_without_the_option(client):
    for url in ("https://127.0.0.1", "https://10.0.0.8"):
        with pytest.raises(glpiclient.GlpiError, match="KAJI_WEBHOOK_ALLOW_PRIVATE"):
            asyncio.run(_open(url=url))
