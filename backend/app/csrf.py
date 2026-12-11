"""Contrôle de l'origine des requêtes qui modifient quelque chose (pentest #450, F9) : `SameSite=Strict` ne doit pas être la seule protection contre le CSRF.

Une écriture (POST, PUT, PATCH, DELETE sous `/api/`) est refusée (403) quand le navigateur dit qu'elle vient d'un autre site :
- `Sec-Fetch-Site` présent et différent de `same-origin` / `none` ;
- sinon `Origin` présent dont le NOM d'hôte diffère de celui de l'en-tête `Host` (le port est ignoré : nginx relaie `Host` sans port).
Un client sans `Origin` ni `Sec-Fetch-Site` (curl, script, jeton de service) n'est pas un navigateur : il passe, il n'a pas de cookie à abuser."""
import json
from urllib.parse import urlsplit

WRITE = frozenset({"POST", "PUT", "PATCH", "DELETE"})
BODY = json.dumps({"detail": "Requête refusée : elle ne vient pas de cette page de Kaji."}).encode()


def _hostname(netloc: str) -> str:
    try:
        return (urlsplit("//" + netloc).hostname or "").lower()
    except ValueError:
        return ""


def cross_site(headers: dict[bytes, bytes]) -> bool:
    fetch_site = headers.get(b"sec-fetch-site", b"").decode("latin-1").lower()
    if fetch_site:
        return fetch_site not in ("same-origin", "none")
    origin = headers.get(b"origin", b"").decode("latin-1")
    if not origin:
        return False
    if origin == "null":
        return True
    try:
        parts = urlsplit(origin)
    except ValueError:
        return True
    host = _hostname(headers.get(b"host", b"").decode("latin-1"))
    return not parts.hostname or not host or parts.hostname.lower() != host


class OriginGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] in WRITE and scope.get("path", "").startswith("/api/") and cross_site(dict(scope["headers"])):
            await send({"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(BODY)).encode())]})
            await send({"type": "http.response.body", "body": BODY})
            return
        await self.app(scope, receive, send)
