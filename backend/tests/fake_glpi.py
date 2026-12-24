"""Faux GLPI (#640) : `apirest.php` en mémoire, STRICT (route, méthode, en-têtes et champs exacts, sinon erreur), d'après le code source de GLPI 10.0 / 11.0.

Sert de deux façons : `transport()` pour httpx (tests), ou `serve(...)` pour un vrai serveur HTTPS local (test TLS, essai à l'écran). Pannes réglables : voir `FakeGlpi.__init__`.
"""
import json
import re
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import httpx

APP, USER = "app-token-tres-secret-1234567890", "user-token-tres-secret-1234567890"


class FakeGlpi:
    def __init__(self, prefix: str = ""):
        self.prefix = prefix
        self.tickets: dict[int, dict] = {}
        self.followups: list[dict] = []
        self.sessions: dict[str, dict] = {}
        self.calls: list[str] = []
        self.logins = 0
        self.entities, self.default_entity, self.categories = {0, 1, 2}, 0, {5}
        self.rights = {"ticket": 1 | 4 | 1024, "followup": 1 | 4 | 4096}
        self.version = "10.0.18"
        self.move_to: int | None = None              # règle métier qui déplace le ticket dans une autre entité à la création
        self.down = False                            # aucune réponse (délai dépassé)
        self.lose: set[str] = set()                  # types dont la création RÉUSSIT mais dont la réponse se perd (une fois)
        self.refuse: dict[str, tuple[int, list]] = {}  # « MÉTHODE chemin » : réponse imposée
        self.redirect: str | None = None

    # ------------------------------------------------------------- réponses
    def handle(self, method: str, target: str, headers: dict, body: bytes) -> tuple[int, object]:
        u = urlsplit(target)
        headers = {k.lower(): v for k, v in headers.items()}
        root = f"{self.prefix}/apirest.php/"
        assert u.path.startswith(root), f"chemin inattendu : {u.path}"
        path, q = u.path[len(root):], dict(parse_qsl(u.query, keep_blank_values=True))
        self.calls.append(f"{method} {path}")
        if self.down:
            raise TimeoutError
        assert headers.get("content-type") == "application/json"
        assert method != "GET" or not body, "GET avec un corps : GLPI répond 400"
        if (forced := self.refuse.get(f"{method} {path}")) is not None:
            return forced
        if headers.get("app-token") != APP:
            return 400, ["ERROR_WRONG_APP_TOKEN_PARAMETER", "paramètre app_token invalide"]
        if (method, path) == ("GET", "initSession"):
            self.logins += 1
            if headers.get("authorization") != f"user_token {USER}":
                return 401, ["ERROR_GLPI_LOGIN_USER_TOKEN", f"user_token invalide {headers.get('authorization')}"]
            token = f"session-{self.logins:04d}-abcdef"
            self.sessions[token] = {"entity": self.default_entity, "visible": {self.default_entity}}
            return 200, {"session_token": token}
        s = self.sessions.get(headers.get("session-token", ""))
        if s is None:
            return 401, ["ERROR_SESSION_TOKEN_INVALID", "session_token invalide"]
        assert "authorization" not in headers, "le jeton utilisateur ne sert qu'à initSession"
        data = json.loads(body) if body else {}
        return self._route(method, path, q, data, s, headers["session-token"])

    def _route(self, method, path, q, data, s, token):
        if (method, path) == ("GET", "killSession"):
            del self.sessions[token]
            return 200, None
        if (method, path) == ("POST", "changeActiveEntities"):
            assert set(data) <= {"entities_id", "is_recursive"} and isinstance(data.get("is_recursive", False), bool)
            if "entities_id" not in data:
                s["entity"], s["visible"] = min(self.entities), set(self.entities)
                return 200, True
            e = int(data["entities_id"]) if str(data["entities_id"]).isdigit() else 0            # intval("all") = 0, comme GLPI
            if e not in self.entities:
                return 200, False
            s["entity"], s["visible"] = e, {e}
            return 200, True
        if (method, path) == ("GET", "getActiveProfile"):
            return 200, {"active_profile": {"name": "Kaji", **self.rights}}
        if (method, path) == ("GET", "getGlpiConfig"):
            return 200, {"cfg_glpi": {"version": self.version}}
        if m := re.fullmatch(r"ITILCategory/(\d+)", path):
            return (200, {"id": int(m[1])}) if int(m[1]) in self.categories else (404, ["ERROR_ITEM_NOT_FOUND", "introuvable"])
        if (method, path) == ("GET", "Ticket"):
            unknown = set(q) - {"range", "get_hateoas", "only_id", "searchText[name]", "searchText[content]"}
            assert not unknown, unknown
            if not self.rights["ticket"] & (1 | 1024):
                return 401, ["ERROR_RIGHT_MISSING", "droits"]
            rows = [t for t in self.tickets.values() if t["entities_id"] in s["visible"]]
            for f in ("name", "content"):
                if needle := q.get(f"searchText[{f}]"):
                    rows = [t for t in rows if needle.lower() in t[f].lower()]
            lo, hi = map(int, q["range"].split("-"))
            return 206 if len(rows) > hi else 200, rows[lo:hi + 1]
        if (method, path) == ("POST", "Ticket"):
            i = data["input"]
            assert set(data) == {"input"} and set(i) <= {"name", "content", "type", "entities_id", "itilcategories_id"} and 0 < len(i["name"]) <= 255
            if not self.rights["ticket"] & 4 or i.get("entities_id", s["entity"]) not in s["visible"]:
                return 400, ["ERROR_GLPI_ADD", "You don't have permission to perform this action."]
            new = 100 + len(self.tickets) + 1
            self.tickets[new] = {"id": new, "status": 1, **i, "entities_id": i.get("entities_id", s["entity"]) if self.move_to is None else self.move_to}
            return self._created("Ticket", new)
        if (method, path) == ("POST", "ITILFollowup"):
            i = data["input"]
            assert set(i) == {"itemtype", "items_id", "content", "is_private"} and i["itemtype"] == "Ticket" and i["is_private"] == 0
            if i["items_id"] not in self.tickets or self.tickets[i["items_id"]]["status"] == 6:
                return 400, ["ERROR_GLPI_ADD", "You don't have permission to perform this action."]
            self.followups.append({"id": len(self.followups) + 1, **i})
            return self._created("ITILFollowup", len(self.followups))
        if (m := re.fullmatch(r"Ticket/(\d+)/ITILFollowup", path)) and method == "GET":
            return 200, [f for f in self.followups if f["items_id"] == int(m[1])]
        raise AssertionError(f"route inattendue : {method} {path}")

    def _created(self, itemtype, new):
        if itemtype in self.lose:
            self.lose.discard(itemtype)
            raise TimeoutError
        return 201, {"id": new, "message": ""}

    # ------------------------------------------------------------- branchements
    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            if self.redirect:
                return httpx.Response(302, headers={"Location": self.redirect})
            try:
                status, data = self.handle(request.method, str(request.url), dict(request.headers), request.content)
            except TimeoutError:
                raise httpx.ReadTimeout("lent", request=request) from None
            return httpx.Response(status, content=b"" if data is None else json.dumps(data).encode())
        return httpx.MockTransport(handler)


def serve(glpi: FakeGlpi, cert: str, key: str, port: int = 0, slow: float = 0) -> ThreadingHTTPServer:
    """Vrai serveur HTTPS sur 127.0.0.1 ; `slow` : attente avant chaque réponse."""
    class Handler(BaseHTTPRequestHandler):
        def _do(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            time.sleep(slow)
            try:
                status, data = glpi.handle(self.command, self.path, dict(self.headers), body)
            except TimeoutError:
                return                                 # connexion coupée sans réponse
            raw = b"" if data is None else json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        do_GET = do_POST = _do

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
