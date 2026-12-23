"""Hachage des mots de passe, jetons de session et limitation des tentatives."""
import ipaddress
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_ph = PasswordHasher()
# Hash factice : on vérifie quand même un mot de passe si l'utilisateur n'existe pas
# pour ne pas révéler son existence par le temps de réponse.
_DUMMY_HASH = _ph.hash("kaji-dummy-password")


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    try:
        return _ph.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, InvalidHashError):
        return False


def _signing_key(secret_key: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"kaji-session-v1").derive(
        secret_key.encode()
    )


def create_session_token(secret_key: str, user_id: int, hours: int, jti: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user_id), "jti": jti, "iat": now, "exp": now + timedelta(hours=hours)}
    return jwt.encode(payload, _signing_key(secret_key), algorithm="HS256")


def decode_session(secret_key: str, token: str) -> tuple[int, str] | None:
    """(identifiant utilisateur, identifiant de session), ou None. Un jeton sans jti est refusé."""
    try:
        data = jwt.decode(token, _signing_key(secret_key), algorithms=["HS256"])
        jti = data["jti"]
        if not isinstance(jti, str) or not jti:
            return None
        return int(data["sub"]), jti
    except (jwt.PyJWTError, KeyError, ValueError):
        return None


CHALLENGE_SECONDS = 300


def _challenge_key(secret_key: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"kaji-totp-challenge-v1").derive(secret_key.encode())      # clé DISTINCTE de celle des sessions


def _fingerprint(password_hash: str) -> str:
    import hashlib
    return hashlib.sha256(password_hash.encode()).hexdigest()[:16]


def create_totp_challenge(secret_key: str, user_id: int, password_hash: str) -> str:
    """Jeton de 5 minutes remis APRÈS un mot de passe correct, pour la seconde étape (le code TOTP). Ce n'est pas une session : il n'ouvre rien tout seul.
    Lié à l'empreinte du mot de passe : changer le mot de passe l'invalide."""
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user_id), "purpose": "totp", "pwf": _fingerprint(password_hash), "jti": secrets.token_urlsafe(12), "iat": now, "exp": now + timedelta(seconds=CHALLENGE_SECONDS)}
    return jwt.encode(payload, _challenge_key(secret_key), algorithm="HS256")


def decode_totp_challenge(secret_key: str, token: str) -> tuple[int, str] | None:
    """(identifiant utilisateur, empreinte du mot de passe) ou None (expiré, falsifié, d'un autre usage, d'une session)."""
    try:
        data = jwt.decode(token, _challenge_key(secret_key), algorithms=["HS256"])
        if data.get("purpose") != "totp" or not isinstance(data.get("pwf"), str):
            return None
        return int(data["sub"]), data["pwf"]
    except (jwt.PyJWTError, KeyError, ValueError):
        return None


def challenge_id(secret_key: str, token: str) -> str | None:
    """Identifiant unique d'un défi valide (pour le rendre à usage unique), ou None."""
    try:
        jti = jwt.decode(token, _challenge_key(secret_key), algorithms=["HS256"]).get("jti")
    except jwt.PyJWTError:
        return None
    return jti if isinstance(jti, str) and 8 <= len(jti) <= 40 else None


def challenge_matches(password_hash: str, fingerprint: str) -> bool:
    import hmac
    return hmac.compare_digest(_fingerprint(password_hash), fingerprint)


def client_ip(request, trust_proxy: bool = False) -> str:
    """IP du client. Derrière un proxy de confiance : la dernière valeur de X-Forwarded-For (celle qu'il a ajoutée)."""
    if trust_proxy:
        last = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
        try:
            ipaddress.ip_address(last)
            return last
        except ValueError:
            pass
    return request.client.host if request.client else "unknown"


RESERVED_PREFIXES = ("~", "^")                  # espaces de clés des limiteurs à fenêtre longue (TOTP)


class LoginThrottle:
    """Limite les échecs de connexion par clé (adresse IP, `setup:IP`…), **de façon persistante** (table `login_failures`, lot #446) : un redémarrage de Kaji ne remet pas le compteur à zéro.

    `max_failures` échecs dans la fenêtre `window` (secondes) bloquent la clé ; les échecs plus vieux sont ignorés puis supprimés (la table ne grossit pas : une clé bloquée n'ajoute plus de ligne,
    car les routes refusent avant de vérifier). Ne garde que la clé et l'heure, jamais un identifiant ni un mot de passe. `session_factory` : tests (une autre base)."""

    def __init__(self, max_failures: int = 5, window: int = 300, session_factory=None, prefix: str = ""):
        """`prefix` : espace de clés à part (`~`, `^`…) pour une fenêtre plus longue : la purge d'une instance ne touche pas aux clés des autres (verrous croissants du TOTP)."""
        self.max_failures, self.window, self.prefix = max_failures, window, prefix
        self._session_factory = session_factory

    def _key(self, key: str) -> str:
        return (self.prefix + key)[:80]

    def _own_rows(self):
        """Les lignes dont cette instance est responsable : son préfixe, ou (sans préfixe) toutes sauf les espaces réservés aux autres."""
        from sqlalchemy import not_, or_

        from .models import LoginFailure
        if self.prefix:
            return LoginFailure.key.startswith(self.prefix)
        return not_(or_(*[LoginFailure.key.startswith(p) for p in RESERVED_PREFIXES]))

    def _session(self):
        if self._session_factory is not None:
            return self._session_factory()
        from sqlalchemy.orm import Session

        from .db import get_engine
        return Session(get_engine())

    def _cutoff(self) -> datetime:
        return datetime.now(timezone.utc) - timedelta(seconds=self.window)

    def blocked(self, key: str) -> bool:
        from sqlalchemy import func, select

        from .models import LoginFailure
        with self._session() as db:
            n = db.scalar(select(func.count()).select_from(LoginFailure).where(LoginFailure.key == self._key(key), LoginFailure.ts > self._cutoff()))
        return (n or 0) >= self.max_failures

    def fail(self, key: str) -> None:
        from sqlalchemy import delete

        from .models import LoginFailure
        with self._session() as db:
            db.execute(delete(LoginFailure).where(LoginFailure.ts <= self._cutoff(), self._own_rows()))          # purge de tout ce qui est hors fenêtre
            db.add(LoginFailure(key=self._key(key), ts=datetime.now(timezone.utc)))
            db.commit()

    def reset(self, key: str | None = None) -> None:
        from sqlalchemy import delete

        from .models import LoginFailure
        with self._session() as db:
            db.execute(delete(LoginFailure).where(self._own_rows()) if key is None else delete(LoginFailure).where(LoginFailure.key == self._key(key)))
            db.commit()


def account_key(prefix: str, name: str) -> str:
    """Clé de limiteur « par compte » (indépendante de l'adresse). Le nom est haché : la table ne garde jamais un identifiant (ni, souvent, un mot de passe saisi dans le mauvais champ)."""
    import hashlib
    return f"{prefix}:{hashlib.sha256(name.strip().lower().encode()).hexdigest()[:16]}"


throttle = LoginThrottle()
