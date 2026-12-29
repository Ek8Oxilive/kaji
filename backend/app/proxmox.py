import ssl
import uuid
from urllib.parse import quote, urlencode

import httpx

from . import failover as failover_mod
from . import pveidentity
from .tlspin import context_for


class ProxmoxProtocolError(httpx.HTTPError):
    """Proxmox a répondu (200), mais pas avec la forme attendue (`{"data": …}` en JSON) : mauvaise adresse, proxy, portail captif, version incompatible…
    Sous-classe de `httpx.HTTPError` : les routes qui interceptent déjà les erreurs d'appel la traduisent en 502 clair (`http_error`) au lieu d'une erreur 500 brute."""


def _body(r: httpx.Response) -> dict:
    try:
        body = r.json()
    except ValueError as e:
        raise ProxmoxProtocolError("la réponse n'est pas du JSON") from e
    if not isinstance(body, dict):
        raise ProxmoxProtocolError("la réponse JSON n'est pas un objet")
    return body


def _data(r: httpx.Response):
    body = _body(r)
    if "data" not in body:
        raise ProxmoxProtocolError("la réponse n'a pas de champ « data »")
    return body["data"]


class ProxmoxClient:
    """Client async pour l'API REST Proxmox (auth par API token).

    Une instance par connexion enregistrée, créée à la demande.
    """

    def __init__(self, host: str, user: str, token_id: str, token_secret: str,
                 port: int = 8006, verify_ssl: bool = False, pinned_cert: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None, *, ticket: str | None = None, csrf: str | None = None, anonymous: bool = False,
                 failover: failover_mod.Failover | None = None):
        """Authentification : par défaut un jeton d'API. `ticket` + `csrf` : session par ticket (cookie `PVEAuthCookie` + `CSRFPreventionToken`), seule façon
        d'appeler les routes que Proxmox interdit aux jetons (`allowtoken: 0`, comme l'écriture de la double authentification). `anonymous` : aucune
        authentification (seulement pour `POST /access/ticket`, qui interdit justement les jetons)."""
        # Certificat épinglé (PEM) : seul lui est accepté (`app/tlspin.py`) ; il prime sur `verify_ssl`.
        self._pin = pinned_cert
        if anonymous:
            auth_headers: dict[str, str] = {}
        elif ticket is not None:
            auth_headers = {"Cookie": f"PVEAuthCookie={quote(ticket, safe='')}", **({"CSRFPreventionToken": csrf} if csrf else {})}
        else:
            auth_headers = {"Authorization": f"PVEAPIToken={user}!{token_id}={token_secret}"}
        # WebSocket : la même identité que les appels REST (jeton : `Authorization` ; ticket : cookie `PVEAuthCookie`).
        self._ws = (host, port, verify_ssl, {k: v for k, v in auth_headers.items() if k in ("Authorization", "Cookie")})
        # Nom de l'identité (jamais le secret ni le ticket) pour l'audit ; sa nature est dite par qui construit le client (`pveidentity.mark`).
        self.identity_account: str | None = None if anonymous else user if ticket is not None else f"{user}!{token_id}"
        self.identity_kind: str | None = None
        # Adresses de secours (`app/failover.py`) : un transport qui les essaie remplace la vérification unique ci-dessous.
        self._failover = failover
        self._primary = failover_mod.Endpoint(host, port, pinned_cert)
        if failover:
            transport = failover_mod.FailoverTransport(failover, self._primary, verify_ssl, transport)
        self._client = httpx.AsyncClient(
            base_url=f"https://{host}:{port}/api2/json",
            headers=auth_headers,
            verify=context_for(pinned_cert) if pinned_cert else verify_ssl,
            timeout=15,
            transport=transport,
            event_hooks={"request": [self._note_identity]},
        )

    async def _note_identity(self, request: httpx.Request) -> None:
        pveidentity.note(self.identity_account, self.identity_kind, write=request.method not in pveidentity.READ_METHODS)

    def ws_target(self, path: str, /, **params) -> tuple[str, dict[str, str], ssl.SSLContext | None]:
        """`(adresse, en-têtes, contexte TLS)` d'un WebSocket Proxmox (console). Même authentification et même règle de
        vérification du certificat que les appels REST. L'adresse contient un ticket : **ne jamais la journaliser**."""
        host, port, verify, auth = self._ws
        pveidentity.note(self.identity_account, self.identity_kind, write=True)       # la console WebSocket n'est pas un appel httpx : relevée ici
        pin = self._pin
        if self._failover:                                       # l'adresse en cours, avec SON certificat ; une console ouverte ne bascule pas
            ep = failover_mod.current_endpoint(self._failover, self._primary)
            host, port, pin = f"[{ep.host}]" if ":" in ep.host else ep.host, ep.port, ep.pinned_cert
        query = urlencode(params, quote_via=quote)
        if pin:
            ctx = context_for(pin)
        else:
            ctx = ssl.create_default_context()
            if not verify:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
        return f"wss://{host}:{port}/api2/json{path}?{query}", dict(auth), ctx

    async def get(self, path: str, /, **params):
        r = await self._client.get(path, params=params)
        r.raise_for_status()
        return _data(r)

    async def get_envelope(self, path: str, /, **params):
        """Réponse complète de Proxmox (`data` plus les attributs de l'enveloppe, comme `changes` pour le réseau). Lecture seule."""
        r = await self._client.get(path, params=params)
        r.raise_for_status()
        try:
            body = r.json()
        except ValueError as e:
            raise ProxmoxProtocolError("la réponse n'est pas du JSON") from e
        return body if isinstance(body, dict) else {"data": body}

    async def get_with_total(self, path: str, /, **params):
        """Comme `get`, mais renvoie aussi le `total` de l'enveloppe (listes paginées comme le journal système) : `(data, total|None)`."""
        r = await self._client.get(path, params=params)
        r.raise_for_status()
        body = _body(r)
        if "data" not in body:
            raise ProxmoxProtocolError("la réponse n'a pas de champ « data »")
        total = body.get("total")
        return body["data"], (total if isinstance(total, int) and not isinstance(total, bool) and total >= 0 else None)

    async def post(self, path: str, /, **data):
        r = await self._client.post(path, data=data)
        r.raise_for_status()
        return _data(r)

    async def put(self, path: str, /, **data):
        r = await self._client.put(path, data=data)
        r.raise_for_status()
        return _data(r)

    async def delete(self, path: str, /, **params):
        r = await self._client.delete(path, params=params)
        r.raise_for_status()
        return _data(r)

    async def upload(self, path: str, /, *, fields: dict[str, str], filename: str, body, length: int):
        """Envoie un fichier en multipart, **en flux** (jamais chargé en mémoire ni écrit sur le disque de Kaji).
        `body` : itérateur asynchrone d'octets de taille totale `length` ; `fields` : champs texte, placés avant le fichier.
        Le Content-Length est calculé d'avance (pveproxy n'accepte pas l'envoi en morceaux)."""
        boundary = "kajiupload" + uuid.uuid4().hex
        head = b"".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
        head += (f'--{boundary}\r\nContent-Disposition: form-data; name="filename"; filename="{filename}"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n").encode()
        tail = f"\r\n--{boundary}--\r\n".encode()

        async def stream():
            yield head
            async for chunk in body:
                yield chunk
            yield tail

        r = await self._client.post(path, content=stream(), timeout=httpx.Timeout(30, read=None, write=None),
                                    headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                                             "Content-Length": str(len(head) + length + len(tail))})
        r.raise_for_status()
        return _data(r)

    def add_response_hook(self, hook) -> None:
        """Appelle `await hook(response)` à chaque réponse de Proxmox, avant tout traitement (sert à signaler un jeton personnel refusé). Une exception levée par le crochet remonte à l'appelant."""
        self._client.event_hooks["response"].append(hook)

    async def aclose(self):
        await self._client.aclose()
