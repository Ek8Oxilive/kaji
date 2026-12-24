"""Client de l'API REST de GLPI (#640) : `apirest.php`, présente de GLPI 9.4 à 11 (la nouvelle API OAuth2, `api.php`, n'existe qu'à partir de la 11).

Une session par usage (`initSession` puis `killSession`). Mêmes règles d'adresse que les webhooks (`alerts.safe_address`) : connexion à l'adresse validée, certificat vérifié sur le NOM saisi,
aucune redirection suivie, aucun proxy, délais courts, réponse bornée. Aucune erreur ne contient de jeton, ni de texte venu de GLPI (seulement son code `ERROR_…`).

Vérifié dans le code source de GLPI (9.4, 9.5, 10.0, 11.0) :
- `changeActiveEntities` convertit `entities_id` en entier : pour « toutes les entités », il faut OMETTRE le champ (« all » deviendrait l'entité 0) ; un refus répond 200 avec `false` ;
- `searchText[champ]` cherche un morceau de texte, limité aux entités actives de la session.
"""
import asyncio
import json
import re
import ssl
from urllib.parse import urlsplit, urlunsplit

import certifi
import httpx

from . import alerts

CONNECT_TIMEOUT = 5
CALL_TIMEOUT = 10                                   # un appel entier, lecture comprise : un serveur qui répond au goutte-à-goutte ne tient pas plus longtemps
CLOSE_TIMEOUT = 3
MAX_BODY = 2_000_000
CODE = re.compile(r"ERROR_[A-Z0-9_]{2,60}")
VERSION = re.compile(r"([0-9]{1,3}\.[0-9]{1,3}(?:\.[0-9]{1,3})?)[A-Za-z0-9.+\-]{0,30}")          # « 10.0.18 », « 11.0.0-rc1 »
REASONS = {
    "ERROR_GLPI_LOGIN_USER_TOKEN": "jeton utilisateur refusé par GLPI",
    "ERROR_GLPI_LOGIN": "compte refusé par GLPI",
    "ERROR_LOGIN_PARAMETERS_MISSING": "jeton utilisateur refusé par GLPI",
    "ERROR_LOGIN_WITH_TOKEN_DISABLED": "la connexion par jeton externe est désactivée dans GLPI (Configuration > Générale > API)",
    "ERROR_WRONG_APP_TOKEN_PARAMETER": "jeton d'application (App-Token) refusé par GLPI",
    "ERROR_APP_TOKEN_PARAMETERS_MISSING": "GLPI exige un jeton d'application (App-Token)",
    "ERROR_NOT_ALLOWED_IP": "GLPI n'autorise pas l'adresse IP de Kaji (client de l'API)",
    "ERROR_RIGHT_MISSING": "droits insuffisants du compte GLPI",
    "ERROR_ITEM_NOT_FOUND": "élément introuvable dans GLPI",
    "ERROR_GLPI_ADD": "GLPI a refusé l'ajout (droits, ticket clos ou champ obligatoire du gabarit)",
}


class GlpiError(Exception):
    """`str(e)` : raison affichable, sans secret. `sessionless` : aucune session n'a pu s'ouvrir, inutile d'essayer les autres lignes maintenant."""

    def __init__(self, message: str, code: str = "", sessionless: bool = False):
        super().__init__(message)
        self.code, self.sessionless = code, sessionless


def tls_context(ca_pem: str | None) -> ssl.SSLContext:
    """Vérification stricte : autorités publiques, celles du système, et l'autorité interne saisie dans les réglages."""
    ctx = ssl.create_default_context(cafile=certifi.where())
    ctx.load_default_certs()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if ca_pem:
        ctx.load_verify_locations(cadata=ca_pem)
    return ctx


def _transport(ca_pem: str | None) -> httpx.AsyncBaseTransport:
    """Remplaçable dans les tests."""
    return httpx.AsyncHTTPTransport(verify=tls_context(ca_pem), trust_env=False)


def _is_tls_error(e: BaseException | None) -> bool:
    while e is not None:
        if isinstance(e, ssl.SSLError):
            return True
        e = e.__cause__ or e.__context__
    return False


def _code_of(data) -> str:
    """Erreur de GLPI : `["ERROR_CODE", "message"]`."""
    first = data[0] if isinstance(data, list) and data else None
    return first if isinstance(first, str) and CODE.fullmatch(first) else ""


class GlpiSession:
    """`async with GlpiSession(url, app_token, user_token, ca_pem) as g:` ; lève `GlpiError`."""

    def __init__(self, url: str, app_token: str | None, user_token: str, ca_pem: str | None = None):
        self._parts = urlsplit(url)
        self._user_token = user_token
        self._headers = {"Host": self._parts.netloc, "Accept": "application/json", **({"App-Token": app_token} if app_token else {})}
        self._ca = ca_pem
        self._http: httpx.AsyncClient | None = None
        self._base = ""

    def __repr__(self) -> str:
        return "GlpiSession(…)"

    async def __aenter__(self) -> "GlpiSession":
        host = (self._parts.hostname or "").rstrip(".")
        if self._parts.scheme != "https" or not host:
            raise GlpiError("adresse de GLPI invalide (https obligatoire)", sessionless=True)
        try:
            ip = await asyncio.wait_for(alerts.safe_address(host), CONNECT_TIMEOUT)
        except TimeoutError:
            ip = None
        if ip is None:
            raise GlpiError("adresse de GLPI introuvable ou refusée (réseau interne : KAJI_WEBHOOK_ALLOW_PRIVATE=true)", sessionless=True)
        netloc = f"[{ip}]" if ":" in ip else ip
        if self._parts.port:
            netloc += f":{self._parts.port}"
        self._base = urlunsplit(("https", netloc, self._parts.path.rstrip("/") + "/apirest.php/", "", ""))
        self._sni = host
        try:
            transport = _transport(self._ca)
        except (ssl.SSLError, ValueError):
            raise GlpiError("autorité de certification illisible", sessionless=True) from None
        self._http = httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False, timeout=httpx.Timeout(CALL_TIMEOUT, connect=CONNECT_TIMEOUT))
        try:
            data = await self.call("GET", "initSession", headers={"Authorization": f"user_token {self._user_token}"})
            token = data.get("session_token") if isinstance(data, dict) else None
            if not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]{8,2000}", token):
                raise GlpiError("réponse inattendue : cette adresse n'est pas l'API de GLPI")
        except BaseException as e:
            await self._http.aclose()
            if isinstance(e, GlpiError):
                e.sessionless = True
            raise
        self._headers["Session-Token"] = token
        return self

    async def __aexit__(self, *exc) -> None:
        try:
            await asyncio.wait_for(self.call("GET", "killSession"), CLOSE_TIMEOUT)
        except (GlpiError, TimeoutError):
            pass                                    # GLPI ferme lui-même les sessions oubliées
        finally:
            await self._http.aclose()

    async def call(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None, headers: dict | None = None):
        """JSON de la réponse (2xx), sinon `GlpiError`."""
        try:
            async with asyncio.timeout(CALL_TIMEOUT):
                async with self._http.stream(method, self._base + path, params=params, json=body, headers={"Content-Type": "application/json", **self._headers, **(headers or {})},
                                             extensions={"sni_hostname": self._sni}) as r:
                    raw = b""
                    async for chunk in r.aiter_bytes():
                        raw += chunk
                        if len(raw) > MAX_BODY:
                            raise GlpiError("réponse de GLPI trop longue")
                    status = r.status_code
        except GlpiError:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise GlpiError("GLPI ne répond pas (délai dépassé)") from None
        except Exception as e:                      # réseau, TLS, réponse illisible : la cause détaillée n'est jamais recopiée
            raise GlpiError("certificat de GLPI non reconnu" if _is_tls_error(e) else "GLPI est injoignable") from None
        if 300 <= status < 400:
            raise GlpiError("GLPI redirige vers une autre adresse : saisis l'adresse finale")
        try:
            data = json.loads(raw) if raw.strip() else None
        except (ValueError, RecursionError):
            data = None
            if status < 300:
                raise GlpiError("réponse inattendue : cette adresse n'est pas l'API de GLPI") from None
        if not 200 <= status < 300:
            code = _code_of(data)
            raise GlpiError(REASONS.get(code) or f"GLPI a répondu {status}{f' ({code})' if code else ''}", code)
        return data

    async def enter_entity(self, entity_id: int | None) -> None:
        """Entité active de la session ; `None` : toutes celles du compte."""
        body = {"is_recursive": True} if entity_id is None else {"entities_id": entity_id, "is_recursive": False}
        if await self.call("POST", "changeActiveEntities", body=body) is not True:
            raise GlpiError("entité inconnue ou interdite au compte GLPI")

    async def find_ticket(self, ref: str) -> int | None:
        """Ticket qui porte cette référence, dans son titre ou (titre modifié) sa description ; le plus ancien s'il y en a plusieurs."""
        for field in ("name", "content"):
            rows = await self.call("GET", "Ticket", params={f"searchText[{field}]": ref, "range": "0-9", "get_hateoas": "false"})
            ids = [_id(r) for r in rows if isinstance(r, dict) and ref in str(r.get(field, ""))] if isinstance(rows, list) else None
            if ids is None:
                raise GlpiError("réponse inattendue de GLPI à la recherche du ticket")
            if any(ids):
                return min(i for i in ids if i)
        return None

    async def has_followup(self, ticket_id: int, ref: str) -> bool:
        rows = await self.call("GET", f"Ticket/{ticket_id}/ITILFollowup", params={"range": "0-199", "order": "DESC", "get_hateoas": "false"})
        if not isinstance(rows, list):
            raise GlpiError("réponse inattendue de GLPI à la recherche du suivi")
        return any(isinstance(r, dict) and ref in str(r.get("content", "")) for r in rows)

    async def add(self, itemtype: str, fields: dict) -> int:
        data = await self.call("POST", itemtype, body={"input": fields})
        if not (new := _id(data)):
            raise GlpiError("réponse inattendue de GLPI à la création")
        return new


def _id(row) -> int | None:
    v = row.get("id") if isinstance(row, dict) else None
    if isinstance(v, str) and re.fullmatch(r"[0-9]{1,18}", v):
        v = int(v)
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


async def diagnose(session: GlpiSession, entity_id: int | None, category_id: int | None) -> dict:
    """Test de connexion : LECTURES seulement, aucun ticket créé. `{version, warnings}` ; lève `GlpiError` si un ticket ne pourrait pas s'ouvrir."""
    if entity_id is not None:
        await session.enter_entity(entity_id)
    await session.call("GET", "Ticket", params={"range": "0-0", "get_hateoas": "false", "only_id": "true"})
    if category_id is not None:
        try:
            await session.call("GET", f"ITILCategory/{category_id}", params={"get_hateoas": "false"})
        except GlpiError as e:
            raise GlpiError("catégorie introuvable dans GLPI", e.code) if e.code in ("ERROR_ITEM_NOT_FOUND", "ERROR_RIGHT_MISSING") else e from None
    profile = await session.call("GET", "getActiveProfile")
    rights = profile.get("active_profile") if isinstance(profile, dict) else None
    ticket, followup = (_right(rights, k) for k in ("ticket", "followup"))
    if ticket is not None and not ticket & 4:                                    # CREATE
        raise GlpiError("le compte GLPI n'a pas le droit de créer un ticket")
    warnings = []
    if followup is not None and not followup & (4 | 4096):                       # ADDMYTICKET, ADDALLTICKET
        warnings.append("le compte GLPI n'a pas le droit d'ajouter un suivi : la résolution ne sera pas notée dans le ticket")
    version = None
    try:
        cfg = await session.call("GET", "getGlpiConfig")
        found = cfg.get("cfg_glpi", {}).get("version") if isinstance(cfg, dict) and isinstance(cfg.get("cfg_glpi"), dict) else None
        m = VERSION.fullmatch(found) if isinstance(found, str) else None
        version = m.group(1) if m else None
    except GlpiError:
        pass                                                                     # information de confort
    if version and tuple(int(x) for x in version.split(".")[:2]) < (9, 4):
        warnings.append("version de GLPI antérieure à la 9.4 : le suivi de résolution ne marchera pas")
    return {"version": version, "warnings": warnings}


def _right(rights, name: str) -> int | None:
    v = rights.get(name) if isinstance(rights, dict) else None
    if isinstance(v, str) and v.isdigit() and len(v) < 12:
        v = int(v)
    return v if isinstance(v, int) and not isinstance(v, bool) else None
