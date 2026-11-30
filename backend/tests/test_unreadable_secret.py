"""Clé perdue ou changée sans rotation : un secret enregistré illisible donne un refus CLAIR (409), jamais un 500, et n'interrompt pas le planificateur.
Défaut vu avec le vrai Docker (2026-11-30, `tools/essai_docker.sh rotations`, runbook § 6.3) : « Tester » la connexion répondait « Internal Server Error »."""
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app import scheduler, totp
from app.crypto import encrypt
from app.db import get_engine
from app.models import Connection, ScheduledAction, UserTotp

OTHER_KEY = "une-tout-autre-cle-de-plus-de-32-caracteres-xyz"
SECRET = "SECRET-DE-JETON-JAMAIS-AFFICHE"
PASSWORD = "mot-de-passe-solide-12"


def _login(client):
    assert client.post("/api/auth/setup", json={"username": "admin", "password": PASSWORD}).status_code == 201
    assert client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD}).status_code == 200


def _connection(client, name="pve"):
    r = client.post("/api/connections", json={"name": name, "host": "10.0.0.1", "user": "kaji@pve", "token_id": name, "token_secret": SECRET})
    assert r.status_code == 201
    return r.json()["id"]


def _lose_key(cid):
    with Session(get_engine()) as db:
        db.get(Connection, cid).token_secret_enc = encrypt(OTHER_KEY, SECRET)
        db.commit()


def test_testing_or_reading_an_unreadable_connection_says_what_to_do(client):
    _login(client)
    cid = _connection(client)
    _lose_key(cid)
    for method, path in (("post", f"/api/connections/{cid}/test"), ("get", f"/api/connections/{cid}/nodes")):
        r = getattr(client, method)(path)
        assert r.status_code == 409, (path, r.status_code, r.text)
        assert "ressaisis son secret" in r.json()["detail"] and SECRET not in r.text and OTHER_KEY not in r.text
    assert client.patch(f"/api/connections/{cid}", json={"token_secret": SECRET}).status_code == 200      # la sortie annoncée marche


def test_an_unreadable_totp_secret_is_refused_clearly_and_not_with_a_500(client):
    _login(client)
    secret = client.post("/api/auth/totp/setup", json={"password": PASSWORD}).json()["secret"]
    assert client.post("/api/auth/totp/confirm", json={"code": totp.code_at(secret, totp.current_step() - 1)}).status_code == 200
    with Session(get_engine()) as db:
        db.query(UserTotp).one().secret_enc = encrypt(OTHER_KEY, secret)
        db.commit()
    first = client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD}).json()
    r = client.post("/api/auth/login/totp", json={"challenge": first["challenge"], "code": totp.code_at(secret, totp.current_step())})
    assert r.status_code == 409 and "code de secours" in r.json()["detail"] and secret not in r.text


def test_one_unreadable_connection_does_not_stop_the_other_schedules(client):
    import asyncio

    _login(client)
    bad, good = _connection(client, "bad"), _connection(client, "good")
    _lose_key(bad)
    now = datetime(2026, 11, 30, 2, 0, tzinfo=timezone.utc)           # lundi 03:00 à Paris
    with Session(get_engine()) as db:
        for conn_id in (bad, good):
            db.add(ScheduledAction(conn_id=conn_id, node="n1", gtype="qemu", vmid=101, action="start", days="0", time="03:00", timezone="Europe/Paris", enabled=True, created_by="admin"))
        db.commit()
        asked = []

        class Pve:
            def __init__(self, **kw):
                asked.append(kw["token_id"])

            async def get(self, path, **kw):
                return {"status": "running"}

            async def aclose(self):
                pass

        done = asyncio.run(scheduler.run_due(db, Pve, now))
    assert [d["status"] for d in done] == ["error", "skipped"], done
    assert "illisible" in done[0]["detail"] and asked == ["good"]
