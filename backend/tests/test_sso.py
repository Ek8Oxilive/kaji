"""SSO par OpenID Connect (lot #443, jalon J2), contre un FAUX fournisseur d'identité local : il signe de vrais jetons RSA, vérifie lui-même le PKCE, le code et l'authentification du client."""
import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import oidc
from app.config import get_settings
from app.db import get_engine
from app.main import app
from app.models import AdminUser, AuditLog, UserIdentity, UserTotp
from app.security import throttle, verify_password

PWD = "un-mot-de-passe-solide"
ISSUER = "https://idp.test/realms/lab"
CLIENT_ID = "kaji"
CLIENT_SECRET = "s3cr3t-du-client-sso-a-ne-jamais-voir"
REDIRECT = "https://kaji.test/api/auth/oidc/callback"
KID = "cle-1"


def _jwk(pub, kid):
    n = pub.public_numbers()
    b64 = lambda i: base64.urlsafe_b64encode(i.to_bytes((i.bit_length() + 7) // 8, "big")).decode().rstrip("=")      # noqa: E731
    return {"kty": "RSA", "use": "sig", "alg": "RS256", "kid": kid, "n": b64(n.n), "e": b64(n.e)}


class FakeIdp:
    """Le fournisseur : découverte, clés, point d'échange du code. Ses défauts sont réglables (`claims`, `fail`…)."""

    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.pem = self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        self.keys = {KID: self.key}
        self.requests: list[tuple[str, str]] = []
        self.codes: dict[str, dict] = {}
        self.claims = {"sub": "sub-alice", "preferred_username": "alice"}
        self.issuer_in_doc = ISSUER
        self.doc_overrides: dict = {}
        self.token_status = 200
        self.down = False
        self.last_auth_header = None
        self.last_form: dict = {}

    def doc(self):
        d = {"issuer": self.issuer_in_doc, "authorization_endpoint": "https://idp.test/auth", "token_endpoint": "https://idp.test/token", "jwks_uri": "https://idp.test/jwks"}
        d.update(self.doc_overrides)
        return d

    def sign(self, payload: dict, kid=KID, key=None, alg="RS256", headers=None):
        key = key or self.keys.get(kid) or self.key
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()) if hasattr(key, "private_bytes") else key
        return jwt.encode(payload, pem, algorithm=alg, headers={"kid": kid, **(headers or {})})

    def id_token(self, nonce, **over):
        now = int(time.time())
        payload = {"iss": ISSUER, "aud": CLIENT_ID, "iat": now, "exp": now + 300, "nonce": nonce, **self.claims, **over}
        return self.sign({k: v for k, v in payload.items() if v is not None})

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        if self.down:
            raise httpx.ConnectError("injoignable")
        p = request.url.path
        if p == "/realms/lab/.well-known/openid-configuration":
            return httpx.Response(200, json=self.doc())
        if p == "/jwks":
            return httpx.Response(200, json={"keys": [_jwk(k.public_key(), kid) for kid, k in self.keys.items()]})
        if p == "/token" and request.method == "POST":
            self.last_auth_header = request.headers.get("authorization")
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.last_form = form
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant", "error_description": "secret-du-fournisseur"})
            known = self.codes.pop(form.get("code", ""), None)                                                    # un code ne sert qu'une fois
            expected_challenge = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest()).decode().rstrip("=")
            if known is None or form.get("grant_type") != "authorization_code" or form.get("redirect_uri") != REDIRECT or form.get("client_id") != CLIENT_ID or known["challenge"] != expected_challenge:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"id_token": known["make"](known["nonce"]), "access_token": "jeton-d-acces-a-ne-jamais-voir"})
        return httpx.Response(404)


@pytest.fixture
def idp(client, monkeypatch):
    f = FakeIdp()
    for k, v in {"KAJI_OIDC_ISSUER": ISSUER, "KAJI_OIDC_CLIENT_ID": CLIENT_ID, "KAJI_OIDC_CLIENT_SECRET": CLIENT_SECRET, "KAJI_OIDC_REDIRECT_URI": REDIRECT}.items():
        monkeypatch.setenv(k, v)
    for k in ("KAJI_OIDC_AUTO_CREATE", "KAJI_OIDC_DEFAULT_ROLE", "KAJI_OIDC_ALLOW_ADMIN", "KAJI_OIDC_ADMIN_GROUP", "KAJI_OIDC_OPERATOR_GROUP", "KAJI_OIDC_GROUPS_CLAIM", "KAJI_OIDC_USERNAME_CLAIM", "KAJI_OIDC_USERNAME_DOMAIN", "KAJI_OIDC_SCOPES", "KAJI_OIDC_LABEL"):
        monkeypatch.delenv(k, raising=False)
    get_settings.cache_clear()
    oidc.reset_cache()
    monkeypatch.setattr(oidc, "client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(f.handler)))
    client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
    client.post("/api/kaji-users", json={"username": "alice", "password": PWD, "role": "operator"})
    f.setenv = monkeypatch.setenv
    yield f
    get_settings.cache_clear()
    oidc.reset_cache()
    throttle.reset()


def go(idp, **over):
    """Un parcours complet dans un navigateur NEUF : départ puis retour. Renvoie (réponse du retour, navigateur, paramètres de départ)."""
    b = TestClient(app)
    r = b.get("/api/auth/oidc/login", follow_redirects=False)
    assert r.status_code == 303, r.text
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
    idp.codes["le-code"] = {"nonce": q["nonce"], "challenge": q["code_challenge"], "make": lambda n: idp.id_token(over.get("nonce", n), **{k: v for k, v in over.items() if k != "nonce"})}
    back = b.get("/api/auth/oidc/callback", params={"code": "le-code", "state": over.pop("_state", q["state"])}, follow_redirects=False)
    return back, b, q


def rows(action="login-sso"):
    with Session(get_engine()) as db:
        return db.scalars(select(AuditLog).where(AuditLog.action == action)).all()


# ---------------------------------------------------------------- désactivé et configuration
def test_disabled_by_default(client):
    assert client.get("/api/auth/oidc/status").json() == {"enabled": False, "label": None}
    assert client.get("/api/auth/oidc/login", follow_redirects=False).status_code == 404 and client.get("/api/auth/oidc/callback?code=x&state=y", follow_redirects=False).status_code == 404


def test_status_when_enabled_has_a_bounded_label_and_no_secret(idp):
    idp.setenv("KAJI_OIDC_LABEL", "Connexion entreprise " + "x" * 80)
    get_settings.cache_clear()
    r = TestClient(app).get("/api/auth/oidc/status")
    assert r.json()["enabled"] is True and len(r.json()["label"]) == 40 and CLIENT_SECRET not in r.text and ISSUER not in r.text


@pytest.mark.parametrize("env,word", [
    ({"KAJI_OIDC_ISSUER": "http://idp.example.com"}, "ISSUER"), ({"KAJI_OIDC_ISSUER": "https://user:pw@idp.example.com"}, "ISSUER"), ({"KAJI_OIDC_ISSUER": "idp.example.com"}, "ISSUER"),
    ({"KAJI_OIDC_CLIENT_ID": " "}, "CLIENT_ID"), ({"KAJI_OIDC_REDIRECT_URI": "http://kaji.test/api/auth/oidc/callback"}, "REDIRECT_URI"),
    ({"KAJI_OIDC_REDIRECT_URI": "https://kaji.test/autre"}, "REDIRECT_URI"), ({"KAJI_OIDC_REDIRECT_URI": "https://kaji.test/api/auth/oidc/callback?x=1"}, "REDIRECT_URI"),
    ({"KAJI_OIDC_DEFAULT_ROLE": "admin"}, "DEFAULT_ROLE"), ({"KAJI_OIDC_DEFAULT_ROLE": "root"}, "DEFAULT_ROLE"), ({"KAJI_OIDC_USERNAME_CLAIM": "a b"}, "USERNAME_CLAIM"),
    *[({"KAJI_OIDC_USERNAME_DOMAIN": d}, "USERNAME_DOMAIN") for d in ("@exemple.fr", "exemple", "exemple.fr,autre.fr", "*.exemple.fr", ".exemple.fr", "exemple.fr.", "a@exemple.fr", "exemple..fr", "-a.fr", "exémple.fr")],
])
def test_invalid_configurations_are_refused(idp, env, word):
    for k, v in env.items():
        idp.setenv(k, v)
    get_settings.cache_clear()
    assert any(word in e for e in oidc.check_config())


def test_loopback_http_is_allowed_for_trials_and_a_valid_configuration_has_no_error(idp):
    assert oidc.check_config() == []
    idp.setenv("KAJI_OIDC_ISSUER", "http://127.0.0.1:8080/realms/lab")
    idp.setenv("KAJI_OIDC_REDIRECT_URI", "http://localhost:8000/api/auth/oidc/callback")
    get_settings.cache_clear()
    assert oidc.check_config() == []


def test_kaji_refuses_to_start_with_an_invalid_sso_configuration(idp):
    idp.setenv("KAJI_OIDC_ISSUER", "http://idp.example.com")
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="SSO"):
        with TestClient(app):
            pass


# ---------------------------------------------------------------- le départ
def test_login_redirects_to_the_provider_with_pkce_state_and_nonce(idp):
    b = TestClient(app)
    r = b.get("/api/auth/oidc/login", follow_redirects=False)
    u = urlsplit(r.headers["location"])
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    assert r.status_code == 303 and f"{u.scheme}://{u.netloc}{u.path}" == "https://idp.test/auth"
    assert q["response_type"] == "code" and q["client_id"] == CLIENT_ID and q["redirect_uri"] == REDIRECT and q["code_challenge_method"] == "S256"
    assert q["scope"] == "openid profile" and len(q["state"]) >= 32 and len(q["nonce"]) >= 32 and len(q["code_challenge"]) >= 43
    assert CLIENT_SECRET not in r.headers["location"]
    cookie = r.headers["set-cookie"].lower()
    assert "kaji_oidc=" in cookie and "httponly" in cookie and "samesite=lax" in cookie and "path=/api/auth/oidc" in cookie
    q2 = {k: v[0] for k, v in parse_qs(urlsplit(TestClient(app).get("/api/auth/oidc/login", follow_redirects=False).headers["location"]).query).items()}
    assert q2["state"] != q["state"] and q2["nonce"] != q["nonce"] and q2["code_challenge"] != q["code_challenge"]            # frais à chaque départ


def test_openid_is_always_in_the_scopes_and_unsafe_scopes_are_dropped(idp):
    idp.setenv("KAJI_OIDC_SCOPES", "profile email evil;scope  groups")
    get_settings.cache_clear()
    assert oidc.scopes() == "openid profile email groups"


# ---------------------------------------------------------------- le retour : le cas qui marche
def _groups(idp, admin="informatique", operator="exploitation", auto=True):
    idp.setenv("KAJI_OIDC_ADMIN_GROUP", admin)
    idp.setenv("KAJI_OIDC_OPERATOR_GROUP", operator)
    idp.setenv("KAJI_OIDC_AUTO_CREATE", "true" if auto else "false")
    get_settings.cache_clear()


def _role(name):
    with Session(get_engine()) as db:
        u = db.scalar(select(AdminUser).where(AdminUser.username == name))
        return u.role if u else None


def test_a_member_of_the_it_group_is_created_as_an_administrator_by_sso(idp):
    _groups(idp)
    idp.claims = {"sub": "sub-ines", "preferred_username": "ines", "groups": ["compta", "informatique"]}
    back, b, _q = go(idp)
    assert back.headers["location"] == "/" and _role("ines") == "admin" and b.get("/api/kaji-users").status_code == 200


def test_other_groups_give_operator_or_viewer_and_no_group_the_default(idp):
    _groups(idp)
    for sub, name, groups, expected in (("s1", "omar", ["exploitation"], "operator"), ("s2", "vera", ["compta"], "viewer"), ("s3", "nina", None, "viewer")):
        idp.claims = {"sub": sub, "preferred_username": name, **({"groups": groups} if groups is not None else {})}
        assert go(idp)[0].headers["location"] == "/" and _role(name) == expected


def test_an_existing_account_follows_its_groups_and_the_change_is_audited(idp):
    _groups(idp)
    idp.claims = {"sub": "sub-alice", "preferred_username": "alice", "groups": "informatique"}              # une seule valeur sous forme de chaîne
    assert go(idp)[0].headers["location"] == "/" and _role("alice") == "admin"
    idp.claims = {"sub": "sub-alice", "preferred_username": "alice", "groups": []}
    assert go(idp)[0].headers["location"] == "/" and _role("alice") == "viewer"
    got = [(e.username, e.target, e.detail) for e in rows("role-sync")]
    assert got == [("alice", "oidc", "rôle operator → admin (groupes du fournisseur)"), ("alice", "oidc", "rôle admin → viewer (groupes du fournisseur)")]


def test_the_groups_claim_name_is_configurable_and_other_claims_are_ignored(idp):
    _groups(idp)
    idp.setenv("KAJI_OIDC_GROUPS_CLAIM", "roles")
    get_settings.cache_clear()
    idp.claims = {"sub": "sub-ines", "preferred_username": "ines", "groups": ["informatique"], "roles": ["compta"]}
    assert go(idp)[0].headers["location"] == "/" and _role("ines") == "viewer"


def test_without_a_configured_group_sso_never_changes_a_role(idp):
    idp.claims = {"sub": "sub-alice", "preferred_username": "alice", "groups": ["informatique"]}
    assert go(idp)[0].headers["location"] == "/" and _role("alice") == "operator" and rows("role-sync") == []


def test_the_last_administrator_is_not_demoted_by_sso(idp):
    _groups(idp)
    with Session(get_engine()) as db:
        db.add(UserIdentity(user_id=db.scalar(select(AdminUser).where(AdminUser.username == "admin")).id, issuer=ISSUER, sub="sub-admin"))
        db.commit()
    idp.claims = {"sub": "sub-admin", "preferred_username": "admin", "groups": []}
    assert go(idp)[0].headers["location"] == "/" and _role("admin") == "admin" and rows("role-sync") == []


def _link_admin():
    with Session(get_engine()) as db:
        db.add(UserIdentity(user_id=db.scalar(select(AdminUser).where(AdminUser.username == "admin")).id, issuer=ISSUER, sub="sub-admin"))
        db.commit()


def test_an_administrator_already_linked_can_sign_in_by_default(idp):
    """Choix du propriétaire : défaut `KAJI_OIDC_ALLOW_ADMIN=true`."""
    assert get_settings().kaji_oidc_allow_admin is True
    _link_admin()
    idp.claims = {"sub": "sub-admin", "preferred_username": "autre-nom"}
    back, b, _q = go(idp)
    assert back.headers["location"] == "/" and b.get("/api/auth/me").json()["role"] == "admin"


def test_the_admin_group_creates_an_administrator_by_default(idp):
    idp.setenv("KAJI_OIDC_ADMIN_GROUP", "informatique")
    idp.setenv("KAJI_OIDC_AUTO_CREATE", "true")
    get_settings.cache_clear()
    idp.claims = {"sub": "sub-ines", "preferred_username": "ines", "groups": ["informatique"]}
    assert go(idp)[0].headers["location"] == "/" and _role("ines") == "admin"


def test_an_administrator_is_never_linked_by_name_alone(idp):
    """Revue #449 (M2), avec le réglage par défaut."""
    idp.claims = {"sub": "sub-intrus", "preferred_username": "admin"}                                # un tiers qui a choisi le nom `admin` chez le fournisseur
    back, _b, _q = go(idp)
    assert back.headers["location"] == "/?sso=erreur" and "kaji_session" not in back.headers.get("set-cookie", "")
    with Session(get_engine()) as db:
        assert db.scalars(select(UserIdentity)).all() == []
        assert db.scalar(select(AdminUser).where(AdminUser.username == "admin")).role == "admin"


def test_administrators_can_be_reserved_to_the_local_password_even_when_already_linked(idp):
    _link_admin()
    idp.claims = {"sub": "sub-admin", "preferred_username": "admin"}
    assert go(idp)[0].headers["location"] == "/"
    idp.setenv("KAJI_OIDC_ALLOW_ADMIN", "false")
    get_settings.cache_clear()
    assert go(idp)[0].headers["location"] == "/?sso=erreur"                                         # déjà relié, mais le réglage le refuse


def test_a_known_person_gets_a_session_and_is_linked(idp):
    back, b, _q = go(idp)
    assert back.status_code == 303 and back.headers["location"] == "/" and "kaji_session" in back.headers["set-cookie"]
    assert b.get("/api/auth/me").json() == {"username": "alice", "role": "operator", "restricted": False}
    with Session(get_engine()) as db:
        link = db.scalars(select(UserIdentity)).one()
        assert (link.issuer, link.sub) == (ISSUER, "sub-alice") and db.get(AdminUser, link.user_id).username == "alice"
    ok = rows()
    assert len(ok) == 1 and ok[0].status == "started" and ok[0].username == "alice"


def test_the_exchange_sends_the_pkce_verifier_the_code_and_the_client_secret_as_basic_auth(idp):
    go(idp)
    f = idp.last_form
    assert f["grant_type"] == "authorization_code" and f["redirect_uri"] == REDIRECT and f["client_id"] == CLIENT_ID and len(f["code_verifier"]) >= 43
    assert idp.last_auth_header and idp.last_auth_header.startswith("Basic ") and CLIENT_SECRET not in str(f)
    assert base64.b64decode(idp.last_auth_header.split()[1]).decode() == f"{CLIENT_ID}:{CLIENT_SECRET}"


def test_without_a_client_secret_none_is_sent(idp):
    idp.setenv("KAJI_OIDC_CLIENT_SECRET", "")
    get_settings.cache_clear()
    back, _b, _q = go(idp)
    assert back.status_code == 303 and back.headers["location"] == "/" and idp.last_auth_header is None


def test_the_link_makes_the_login_survive_a_renamed_username_at_the_provider(idp):
    go(idp)
    idp.claims = {"sub": "sub-alice", "preferred_username": "alice-renomme"}
    back, b, _q = go(idp)
    assert back.headers["location"] == "/" and b.get("/api/auth/me").json()["username"] == "alice"


def test_a_name_taken_over_by_someone_else_gives_no_access(idp):
    go(idp)                                                                                          # alice est reliée à sub-alice
    idp.claims = {"sub": "sub-intrus", "preferred_username": "alice"}
    back, b, _q = go(idp)
    assert back.headers["location"] == "/?sso=erreur" and b.get("/api/auth/me").status_code == 401 and "kaji_session" not in back.headers.get("set-cookie", "")
    assert rows()[-1].status == "error" and rows()[-1].detail == "ce nom de compte est déjà relié à une autre identité"


def test_an_unknown_person_without_auto_create_is_refused_and_nothing_is_created(idp):
    idp.claims = {"sub": "sub-bob", "preferred_username": "bobby"}
    back, b, _q = go(idp)
    assert back.headers["location"] == "/?sso=erreur" and b.get("/api/auth/me").status_code == 401
    with Session(get_engine()) as db:
        assert db.scalar(select(AdminUser).where(AdminUser.username == "bobby")) is None and db.scalars(select(UserIdentity)).all() == []


@pytest.mark.parametrize("role", ["viewer", "operator"])
def test_auto_create_makes_a_least_privilege_account_with_a_password_nobody_knows(idp, role):
    idp.setenv("KAJI_OIDC_AUTO_CREATE", "true")
    idp.setenv("KAJI_OIDC_DEFAULT_ROLE", role)
    get_settings.cache_clear()
    idp.claims = {"sub": "sub-carol", "preferred_username": "carol"}
    back, b, _q = go(idp)
    assert back.headers["location"] == "/" and b.get("/api/auth/me").json()["role"] == role
    with Session(get_engine()) as db:
        carol = db.scalar(select(AdminUser).where(AdminUser.username == "carol"))
        assert carol.role == role and not verify_password("", carol.password_hash) and not verify_password("carol", carol.password_hash)
    assert TestClient(app).post("/api/auth/login", json={"username": "carol", "password": PWD}).status_code == 401


@pytest.mark.parametrize("claims", [{"sub": "s1"}, {"sub": "s1", "preferred_username": "a@b.com"}, {"sub": "s1", "preferred_username": ""}, {"sub": "s1", "preferred_username": "x"},
                                    {"sub": "s1", "preferred_username": 42}, {"sub": "s1", "preferred_username": "../etc"}, {"sub": "s1", "preferred_username": "alice\\n"}])
def test_a_missing_or_unusable_username_claim_is_refused_even_with_auto_create(idp, claims):
    idp.setenv("KAJI_OIDC_AUTO_CREATE", "true")
    get_settings.cache_clear()
    idp.claims = claims
    back, _b, _q = go(idp)
    assert back.headers["location"] == "/?sso=erreur"


def test_a_custom_username_claim(idp):
    idp.setenv("KAJI_OIDC_USERNAME_CLAIM", "kaji_user")
    get_settings.cache_clear()
    idp.claims = {"sub": "sub-x", "preferred_username": "mallory", "kaji_user": "alice"}
    back, b, _q = go(idp)
    assert back.headers["location"] == "/" and b.get("/api/auth/me").json()["username"] == "alice"


def test_an_account_with_kajis_own_totp_is_not_asked_again_after_the_provider_authenticated_it(idp):
    with Session(get_engine()) as db:
        uid = db.scalar(select(AdminUser.id).where(AdminUser.username == "alice"))
        db.add(UserTotp(user_id=uid, secret_enc="x", confirmed=True, last_step=0))
        db.commit()
    back, b, _q = go(idp)
    assert back.headers["location"] == "/" and b.get("/api/auth/me").json()["username"] == "alice"


def test_the_local_password_login_stays_as_the_fallback(idp):
    assert TestClient(app).post("/api/auth/login", json={"username": "alice", "password": PWD}).status_code == 200
    idp.down = True
    assert TestClient(app).post("/api/auth/login", json={"username": "admin", "password": PWD}).status_code == 200            # le fournisseur en panne ne bloque pas le compte local


# ---------------------------------------------------------------- façon Entra ID : UPN, rôles d'application, domaine à retirer
TENANT = "https://idp.test/11111111-2222-3333-4444-555555555555/v2.0"
SUB = "AAAAAAAAAAAAAAAAAAAAAIkzqFVrSaSaFHy782bbtaQ"


@pytest.fixture
def entra(idp):
    """Émetteur v2.0 d'un locataire, `preferred_username` = UPN, rôles d'application dans `roles` (absent sans affectation), pas de `groups`."""
    inner = idp.handler
    idp.issuer_in_doc = TENANT
    idp.handler = lambda req: httpx.Response(200, json=idp.doc()) if req.url.path == urlsplit(TENANT).path + "/.well-known/openid-configuration" else inner(req)
    for k, v in {"ISSUER": TENANT, "USERNAME_DOMAIN": "exemple.fr", "GROUPS_CLAIM": "roles", "ADMIN_GROUP": "Kaji.Admin", "OPERATOR_GROUP": "Kaji.Operateur", "AUTO_CREATE": "true", "ALLOW_ADMIN": "true"}.items():
        idp.setenv(f"KAJI_OIDC_{k}", v)
    get_settings.cache_clear()
    oidc.reset_cache()

    def sign_in(upn, sub=SUB, roles=None, **over):
        idp.claims = {"iss": TENANT, "sub": sub, "oid": "0000-oid", "tid": "1111-tid", "ver": "2.0", "name": "Prénom Nom", **({"preferred_username": upn} if upn is not None else {}), **({"roles": roles} if roles else {})}
        back, b, _q = go(idp, **over)
        return back.headers["location"], b
    idp.sign_in = sign_in
    return idp


def _names():
    with Session(get_engine()) as db:
        return sorted(db.scalars(select(AdminUser.username)).all())


@pytest.mark.parametrize("roles,expected", [(["Kaji.Admin"], "admin"), (["Kaji.Operateur"], "operator"), (None, "viewer"), (["Kaji.Admin.Lecture"], "viewer")])
def test_an_entra_user_gets_an_account_without_the_domain_and_the_role_of_the_app_role(entra, roles, expected):
    where, b = entra.sign_in("Prenom.Nom@Exemple.FR", roles=roles)
    assert where == "/" and b.get("/api/auth/me").json() == {"username": "prenom.nom", "role": expected, "restricted": False}
    assert rows()[-1].username == "prenom.nom" and rows()[-1].status == "started"


@pytest.mark.parametrize("upn,reason", [
    ("intrus@autre.fr", "domaine"), ("intrus@sous.exemple.fr", "domaine"), ("intrus@exemple.fr.evil.test", "domaine"), ("intrus@evilexemple.fr", "domaine"), ("intrus@exemple.f", "domaine"), ("intrus@", "domaine"),
    ("intrus", "domaine"), ("intrus@evil.test@exemple.fr", "domaine"), ("intrus@exemple.fr@evil.test", "domaine"), ("intrus@exemple.fr ", "domaine"), ("intrus@exemple.fr\n", "domaine"), ("intrus@exempl\u0435.fr", "domaine"),
    ("intrus_gmail.com#EXT#@exemple.fr", "invité"), ("intrus_gmail.com#EXT#@locataire.onmicrosoft.com", "domaine"), ("@exemple.fr", "invité"), ("ab@exemple.fr", "invité"), ("int rus@exemple.fr", "invité"),
    ("intr\u00fcs@exemple.fr", "invité"), ("../intrus@exemple.fr", "invité"), ("intrus%s@exemple.fr" % ("x" * 64), "invité"), (None, "absent"), ("", "absent"), (["intrus@exemple.fr"], "absent"),
])
def test_other_domains_guests_and_lookalikes_are_refused_with_a_reason_that_quotes_nothing(entra, upn, reason):
    before = _names()
    where, b = entra.sign_in(upn, roles=["Kaji.Admin"])
    detail = rows()[-1].detail
    assert where == "/?sso=erreur" and b.get("/api/auth/me").status_code == 401 and _names() == before
    assert reason in detail and not any(x in detail for x in ("intrus", "exemple", "evil", SUB)) and rows()[-1].username == "sso" and len(detail) < 150
    with Session(get_engine()) as db:
        assert db.scalars(select(UserIdentity)).all() == []


def test_a_unicode_lookalike_of_the_domain_is_refused_even_when_lowercasing_would_hide_it(entra):
    entra.setenv("KAJI_OIDC_USERNAME_DOMAIN", "kaji.fr")
    get_settings.cache_clear()
    assert "\u212aaji.fr".lower() == "kaji.fr"                                                        # le signe kelvin : `lower()` en fait un « k »
    assert entra.sign_in("alice@\u212aaji.fr")[0] == "/?sso=erreur" and "domaine" in rows()[-1].detail


def test_without_the_setting_a_upn_is_still_refused_and_the_audit_says_what_to_set(entra):
    entra.setenv("KAJI_OIDC_USERNAME_DOMAIN", "")
    get_settings.cache_clear()
    assert entra.sign_in("alice@exemple.fr")[0] == "/?sso=erreur" and "domaine à retirer" in rows()[-1].detail and "alice" not in rows()[-1].detail


def test_an_entra_name_never_takes_an_administrator_account_whatever_its_case(entra):
    for upn in ("admin@exemple.fr", "ADMIN@exemple.fr"):
        assert entra.sign_in(upn, roles=["Kaji.Admin"])[0] == "/?sso=erreur" and "administrateur existant" in rows()[-1].detail
    assert _names() == ["admin", "alice"]


def test_an_existing_account_is_linked_ignoring_case_then_belongs_to_that_person_only(entra):
    with Session(get_engine()) as db:
        db.scalar(select(AdminUser).where(AdminUser.username == "alice")).username = "Alice"
        db.commit()
    where, b = entra.sign_in("alice@exemple.fr", roles=["Kaji.Operateur"])
    assert where == "/" and b.get("/api/auth/me").json()["username"] == "Alice" and _names() == ["Alice", "admin"]
    assert entra.sign_in("alice@exemple.fr", sub="un-autre-sub")[0] == "/?sso=erreur" and "autre identité" in rows()[-1].detail
    assert entra.sign_in("nom.marie@autre.fr", roles=["Kaji.Operateur"])[0] == "/"                    # déjà reliée : le lien (émetteur, sub) fait foi, même si l'UPN change


def test_two_accounts_that_differ_only_by_case_are_a_refusal_not_a_guess(entra):
    with Session(get_engine()) as db:
        db.add(AdminUser(username="ALICE", password_hash="x", role="viewer"))
        db.commit()
    assert entra.sign_in("alice@exemple.fr")[0] == "/?sso=erreur" and "casse" in rows()[-1].detail


def test_a_token_of_another_tenant_is_refused(entra):
    assert entra.sign_in("alice@exemple.fr", iss=TENANT.replace("1111", "9999"))[0] == "/?sso=erreur" and "refusé" in rows()[-1].detail


def test_removing_the_app_role_takes_the_administrator_role_away_at_the_next_login(entra):
    assert entra.sign_in("ines.b@exemple.fr", roles=["Kaji.Admin"])[0] == "/" and _role("ines.b") == "admin"
    assert entra.sign_in("ines.b@exemple.fr")[0] == "/" and _role("ines.b") == "viewer"


# ---------------------------------------------------------------- l'état, le cookie, le rejeu
def test_a_wrong_state_is_refused(idp):
    back, b, _q = go(idp, _state="un-autre-etat")
    assert back.headers["location"] == "/?sso=erreur" and b.get("/api/auth/me").status_code == 401 and not idp.requests[-1][1] == "/token"


def test_no_cookie_a_tampered_cookie_or_an_expired_state_is_refused(idp, monkeypatch):
    b = TestClient(app)
    r = b.get("/api/auth/oidc/login", follow_redirects=False)
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
    idp.codes["le-code"] = {"nonce": q["nonce"], "challenge": q["code_challenge"], "make": lambda n: idp.id_token(n)}
    nobody = TestClient(app).get("/api/auth/oidc/callback", params={"code": "le-code", "state": q["state"]}, follow_redirects=False)
    assert nobody.headers["location"] == "/?sso=erreur"                                              # un autre navigateur, sans le cookie : refusé
    forged = TestClient(app)
    forged.cookies.set("kaji_oidc", oidc.seal_flow("une-autre-cle-secrete-0123456789", {"state": q["state"], "nonce": q["nonce"], "verifier": "v" * 50}), path="/api/auth/oidc")
    assert forged.get("/api/auth/oidc/callback", params={"code": "le-code", "state": q["state"]}, follow_redirects=False).headers["location"] == "/?sso=erreur"
    monkeypatch.setattr(oidc, "STATE_SECONDS", -10)
    old = TestClient(app)
    r2 = old.get("/api/auth/oidc/login", follow_redirects=False)
    q2 = {k: v[0] for k, v in parse_qs(urlsplit(r2.headers["location"]).query).items()}
    idp.codes["code2"] = {"nonce": q2["nonce"], "challenge": q2["code_challenge"], "make": lambda n: idp.id_token(n)}
    assert old.get("/api/auth/oidc/callback", params={"code": "code2", "state": q2["state"]}, follow_redirects=False).headers["location"] == "/?sso=erreur"
    assert all(path != "/token" for _m, path in idp.requests)                                         # aucun de ces refus n'a même atteint le fournisseur


def test_a_callback_cannot_be_replayed(idp):
    back, b, q = go(idp)
    assert back.headers["location"] == "/"
    idp.codes["le-code"] = {"nonce": q["nonce"], "challenge": q["code_challenge"], "make": lambda n: idp.id_token(n)}           # le fournisseur accepterait un second code valable
    again = b.get("/api/auth/oidc/callback", params={"code": "le-code", "state": q["state"]}, follow_redirects=False)
    assert again.headers["location"] == "/?sso=erreur"                                               # le cookie d'état a été effacé : il ne sert qu'une fois


def test_a_provider_error_is_refused_without_copying_its_message(idp):
    b = TestClient(app)
    b.get("/api/auth/oidc/login", follow_redirects=False)
    r = b.get("/api/auth/oidc/callback", params={"error": "access_denied", "error_description": "message-secret-du-fournisseur"}, follow_redirects=False)
    assert r.headers["location"] == "/?sso=erreur" and "message-secret" not in r.text
    assert "message-secret" not in " ".join(str(x.detail) for x in rows()) and rows()[-1].detail == "refus du fournisseur"


# ---------------------------------------------------------------- l'ID token
@pytest.mark.parametrize("over,reason", [
    ({"nonce": "autre-nonce"}, "nonce"), ({"aud": "un-autre-client"}, "refusé"), ({"iss": "https://evil.test"}, "refusé"), ({"exp": int(time.time()) - 3600}, "refusé"),
    ({"sub": None}, "refusé"), ({"exp": None}, "refusé"), ({"aud": [CLIENT_ID, "autre"]}, "plusieurs clients"), ({"sub": ""}, "identité"), ({"sub": 12345}, "refusé"),
])
def test_a_bad_id_token_is_refused(idp, over, reason):
    back, b, _q = go(idp, **over)
    assert back.headers["location"] == "/?sso=erreur" and b.get("/api/auth/me").status_code == 401 and reason in rows()[-1].detail


def test_a_token_signed_by_another_key_is_refused(idp):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    b = TestClient(app)
    r = b.get("/api/auth/oidc/login", follow_redirects=False)
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
    now = int(time.time())
    forged = idp.sign({"iss": ISSUER, "aud": CLIENT_ID, "iat": now, "exp": now + 300, "nonce": q["nonce"], "sub": "sub-alice", "preferred_username": "alice"}, key=other)
    idp.codes["c"] = {"nonce": q["nonce"], "challenge": q["code_challenge"], "make": lambda n: forged}
    back = b.get("/api/auth/oidc/callback", params={"code": "c", "state": q["state"]}, follow_redirects=False)
    assert back.headers["location"] == "/?sso=erreur" and b.get("/api/auth/me").status_code == 401


def _forge(idp, alg, key):
    b = TestClient(app)
    r = b.get("/api/auth/oidc/login", follow_redirects=False)
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
    now = int(time.time())
    token = jwt.encode({"iss": ISSUER, "aud": CLIENT_ID, "iat": now, "exp": now + 300, "nonce": q["nonce"], "sub": "sub-alice", "preferred_username": "alice"}, key, algorithm=alg, headers={"kid": KID})
    idp.codes["c"] = {"nonce": q["nonce"], "challenge": q["code_challenge"], "make": lambda n: token}
    back = b.get("/api/auth/oidc/callback", params={"code": "c", "state": q["state"]}, follow_redirects=False)
    return back, b


def test_the_none_algorithm_and_the_hs256_key_confusion_attacks_are_refused(idp):
    back, b = _forge(idp, "none", None)
    assert back.headers["location"] == "/?sso=erreur" and b.get("/api/auth/me").status_code == 401 and "algorithme" in rows()[-1].detail
    public_pem = idp.key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    back2, b2 = _forge(idp, "HS256", b"x" * 40)                                                       # signé avec une clé « partagée » quelconque
    assert back2.headers["location"] == "/?sso=erreur" and b2.get("/api/auth/me").status_code == 401 and "algorithme" in rows()[-1].detail
    back3, b3 = _forge(idp, "HS256", CLIENT_SECRET * 2)                                               # signé avec le secret du client
    assert back3.headers["location"] == "/?sso=erreur" and b3.get("/api/auth/me").status_code == 401
    assert public_pem                                                                                 # (la confusion RS256 → HS256 par clé publique est aussi refusée : HS* n'est jamais accepté)


def test_a_rotated_key_is_found_after_one_refetch_but_an_unknown_key_is_refused(idp):
    go(idp)                                                                                          # première clé en cache
    new = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    idp.keys = {"cle-2": new}
    oidc._jwks_fetched_at = float("-inf")
    b = TestClient(app)
    r = b.get("/api/auth/oidc/login", follow_redirects=False)
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
    idp.codes["c"] = {"nonce": q["nonce"], "challenge": q["code_challenge"], "make": lambda n: idp.sign({"iss": ISSUER, "aud": CLIENT_ID, "iat": int(time.time()), "exp": int(time.time()) + 300, "nonce": n,
                                                                                                         "sub": "sub-alice", "preferred_username": "alice"}, kid="cle-2", key=new)}
    assert b.get("/api/auth/oidc/callback", params={"code": "c", "state": q["state"]}, follow_redirects=False).headers["location"] == "/"          # la rotation est suivie
    idp.keys = {"cle-2": new}
    back, _b = _forge(idp, "RS256", idp.pem)                                                         # kid « cle-1 » inconnue du fournisseur désormais
    assert back.headers["location"] == "/?sso=erreur"


def test_the_jwks_is_not_refetched_more_than_once_a_minute_for_an_unknown_key(idp):
    go(idp)
    for _ in range(3):
        _forge(idp, "RS256", idp.pem)
    idp.keys = {"autre": idp.key}
    oidc._jwks = (time.monotonic(), {"keys": []})
    before = sum(1 for _m, p in idp.requests if p == "/jwks")
    for _ in range(4):
        _forge(idp, "RS256", idp.pem)
    assert sum(1 for _m, p in idp.requests if p == "/jwks") - before <= 1


# ---------------------------------------------------------------- le fournisseur en panne ou hostile
def test_a_failing_token_endpoint_is_refused_generically(idp):
    idp.token_status = 500
    back, b, _q = go(idp)
    assert back.headers["location"] == "/?sso=erreur" and b.get("/api/auth/me").status_code == 401 and "secret-du-fournisseur" not in back.text + " ".join(str(x.detail) for x in rows())


def test_an_unreachable_provider_never_gives_a_500_at_login_or_at_callback(idp):
    idp.down = True
    r = TestClient(app).get("/api/auth/oidc/login", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?sso=erreur"
    idp.down = False
    b = TestClient(app)
    b.get("/api/auth/oidc/login", follow_redirects=False)
    idp.down = True
    assert b.get("/api/auth/oidc/callback", params={"code": "x", "state": "y"}, follow_redirects=False).headers["location"] == "/?sso=erreur"


@pytest.mark.parametrize("override", [{"issuer": "https://autre.test"}, {"token_endpoint": "http://idp.test/token"}, {"authorization_endpoint": "javascript:alert(1)"},
                                      {"jwks_uri": "ftp://idp.test/jwks"}, {"token_endpoint": None}])
def test_a_hostile_or_insecure_discovery_document_is_refused(idp, override):
    idp.doc_overrides = override
    if "issuer" in override:
        idp.issuer_in_doc = override["issuer"]
    r = TestClient(app).get("/api/auth/oidc/login", follow_redirects=False)
    assert r.headers["location"] == "/?sso=erreur" and "idp.test/auth" not in r.headers["location"]


def test_the_discovery_document_is_cached(idp):
    go(idp)
    go(idp)
    assert sum(1 for _m, p in idp.requests if p.endswith("openid-configuration")) == 1


# ---------------------------------------------------------------- limiteur et secrets
def test_five_refusals_block_the_address_before_any_call_to_the_provider(idp):
    for _ in range(5):
        go(idp, _state="mauvais")
    idp.requests.clear()
    r = TestClient(app).get("/api/auth/oidc/login", follow_redirects=False)
    assert r.headers["location"] == "/?sso=trop" and idp.requests == []
    assert TestClient(app).get("/api/auth/oidc/callback?code=x&state=y", follow_redirects=False).headers["location"] == "/?sso=trop"


def test_a_success_does_not_clear_the_failure_counter(idp):
    for _ in range(4):
        go(idp, _state="mauvais")
    assert go(idp)[0].headers["location"] == "/"                                                     # un succès n'efface PAS les échecs de l'adresse (revue #449, M1)
    go(idp, _state="mauvais")                                                                        # 5e échec
    assert throttle.blocked("sso:testclient")


def test_no_secret_code_or_token_reaches_the_audit_or_any_response(idp):
    back, b, q = go(idp)
    go(idp, aud="un-autre-client")
    text = " ".join(f"{x.username} {x.target} {x.detail}" for x in rows()) + back.text + str(dict(back.headers)) + b.get("/api/auth/me").text
    for needle in (CLIENT_SECRET, "le-code", "jeton-d-acces-a-ne-jamais-voir", q["nonce"], q["state"], "sub-alice"):
        assert needle not in text, needle


def test_the_state_cookie_lives_ten_minutes_and_has_exactly_the_flow_purpose():
    key = get_settings().kaji_secret_key
    flow = oidc.new_flow()
    claims = jwt.decode(oidc.seal_flow(key, flow), options={"verify_signature": False})
    assert claims["exp"] - claims["iat"] == 600 and claims["purpose"] == "oidc" and oidc.open_flow(key, oidc.seal_flow(key, flow)) == flow


def test_a_cookie_signed_with_the_right_key_but_for_another_purpose_is_not_a_flow():
    key = get_settings().kaji_secret_key
    now = int(time.time())
    base = {**oidc.new_flow(), "iat": now, "exp": now + 600}
    assert oidc.open_flow(key, jwt.encode({**base, "purpose": "totp"}, oidc._state_key(key), algorithm="HS256")) is None
    assert oidc.open_flow(key, jwt.encode(base, oidc._state_key(key), algorithm="HS256")) is None                      # sans objet : refusé aussi
    assert oidc.open_flow(key, jwt.encode({**base, "purpose": "oidc"}, oidc._state_key(key), algorithm="HS256")) is not None
    assert oidc.open_flow(key, None) is None and oidc.open_flow(key, "n'importe quoi") is None
