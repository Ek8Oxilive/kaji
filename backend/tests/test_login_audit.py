"""Les connexions par mot de passe sont auditées (donc exportées vers un SIEM, ticket #445) : elles ne l'étaient pas, alors que le SSO et l'annuaire l'étaient.
Jamais de secret : le texte saisi dans « nom d'utilisateur » n'est recopié que s'il désigne un compte (on y tape souvent son mot de passe)."""
from app import totp

PASSWORD = "mot-de-passe-solide-12"
TYPED = "mon-MOT-DE-PASSE-tape-dans-le-nom"


def _rows(client):
    return client.get("/api/audit?limit=100").json()


def _logins(client):
    return [(r["user"], r["action"], r["status"]) for r in reversed(_rows(client)) if r["action"].startswith("login")]


def test_success_and_failure_are_audited_without_copying_what_was_typed(client):
    assert client.post("/api/auth/setup", json={"username": "admin", "password": PASSWORD}).status_code == 201
    assert client.post("/api/auth/login", json={"username": "admin", "password": "faux-mot-de-passe-1"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": TYPED, "password": "faux-mot-de-passe-2"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD}).status_code == 200
    assert _logins(client) == [("admin", "login", "error"), ("(inconnu)", "login", "error"), ("admin", "login", "started")]
    text = str(_rows(client))
    for value in (PASSWORD, TYPED, "faux-mot-de-passe-1", "faux-mot-de-passe-2"):
        assert value not in text


def test_blocked_attempts_do_not_flood_the_audit(client):
    assert client.post("/api/auth/setup", json={"username": "admin", "password": PASSWORD}).status_code == 201
    assert client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD}).status_code == 200
    codes = [client.post("/api/auth/login", json={"username": "admin", "password": "faux-mot-de-passe-1"}).status_code for _ in range(9)]
    assert codes == [401] * 5 + [429] * 4
    assert [s for _, a, s in _logins(client) if a == "login"].count("error") == 5


def test_the_second_factor_success_is_audited_and_the_password_step_alone_is_not_a_login(client):
    assert client.post("/api/auth/setup", json={"username": "admin", "password": PASSWORD}).status_code == 201
    assert client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD}).status_code == 200
    secret = client.post("/api/auth/totp/setup", json={"password": PASSWORD}).json()["secret"]
    assert client.post("/api/auth/totp/confirm", json={"code": totp.code_at(secret, totp.current_step() - 1)}).status_code == 200
    first = client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD}).json()
    assert [x for x in _logins(client) if x[2] == "started"] == [("admin", "login", "started")]
    code = totp.code_at(secret, totp.current_step())
    assert client.post("/api/auth/login/totp", json={"challenge": first["challenge"], "code": code}).status_code == 200
    assert _logins(client)[-1] == ("admin", "login-totp", "started")
    assert code not in str(_rows(client)) and secret not in str(_rows(client))
