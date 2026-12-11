"""Pentest #450 (F6) : la longueur ne suffit pas."""
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.passwordpolicy import check

GOOD = ["un-mot-de-passe-solide", "autre-phrase-de-passe-1", "Cheval-Agrafe-Pile-Bleu", "n0uveau-mot-de-passe!", "ma-phrase-secrete-2026"]
BAD = ["passwordpassword", "aaaaaaaaaaaa", "abcabcabcabc", "123456789012", "abcdefghijkl", "password1234", "Azertyuiop2026", "MotDePasse!!", "administrator1", "ab" * 8, "9876543210987", "1111-1111-1111"]


@pytest.mark.parametrize("pw", GOOD)
def test_good_passwords_pass(pw):
    assert check(pw) == pw


@pytest.mark.parametrize("pw", BAD)
def test_trivial_passwords_are_refused(pw):
    with pytest.raises(ValueError) as e:
        check(pw)
    assert pw not in str(e.value)


def test_the_account_name_is_refused():
    with pytest.raises(ValueError):
        check("administrateur-kaji", "administrateur.kaji")


def test_every_entry_point_applies_the_policy(client):
    r = client.post("/api/auth/setup", json={"username": "admin", "password": "passwordpassword"})
    assert r.status_code == 422 and "passwordpassword" not in r.text
    assert client.post("/api/auth/setup", json={"username": "admin", "password": "un-mot-de-passe-solide"}).status_code == 201
    assert client.post("/api/kaji-users", json={"username": "lea", "password": "123456789012", "role": "viewer"}).status_code == 422
    assert client.post("/api/auth/password", json={"current_password": "un-mot-de-passe-solide", "new_password": "abcabcabcabc"}).status_code == 422
    assert client.post("/api/kaji-users", json={"username": "lea", "password": "autre-phrase-de-passe-1", "role": "viewer"}).status_code == 201
    uid = [u["id"] for u in client.get("/api/kaji-users").json() if u["username"] == "lea"][0]
    assert client.put(f"/api/kaji-users/{uid}", json={"password": "passwordpassword"}).status_code == 422
