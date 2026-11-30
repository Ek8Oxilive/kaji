#!/usr/bin/env python3
"""Rejoue les procédures du runbook (rotations de secrets, restauration, clé perdue, mot de passe perdu) sur une installation Docker JETABLE contenant des données (ticket #461).

Lancé par `tools/essai_docker.sh rotations`, qui prépare `.env`, le fichier Compose de l'essai, et DÉTRUIT tout à la fin. Jamais sur une installation réelle : il réécrit `.env`.
Chaque étape reprend les commandes écrites dans `docs/runbook.md` et `docs/deploiement.md` ; si l'une ne marche pas comme écrit, l'essai échoue. N'est PAS le rejeu par un tiers.
"""
import base64
import hashlib
import hmac
import http.cookiejar
import json
import os
import secrets
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

BASE = "http://127.0.0.1:18080"
ENV = Path(".env")
WORK = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
KEY_FILE = WORK / "token.key"
PASSWORD = "un-mot-de-passe-de-essai-12"
SHARED, PERSONAL, SERVICE, OIDC_SECRET = (f"secret-{n}-{secrets.token_hex(12)}" for n in ("partage", "perso", "service", "oidc"))
WEBHOOK = f"https://hooks.example.com/{secrets.token_hex(12)}"


def ok(text: str) -> None:
    print(f"OK  {text}", flush=True)


def fail(text: str) -> None:
    print(f"ÉCHEC {text}", file=sys.stderr, flush=True)
    sys.exit(1)


def check(cond, text: str) -> None:
    if not cond:
        fail(text)


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method: str, path: str, body=None):
        req = urllib.request.Request(BASE + path, method=method, data=None if body is None else json.dumps(body).encode(), headers={"content-type": "application/json"})
        try:
            with self.opener.open(req, timeout=40) as r:
                raw, code = r.read(), r.status
        except urllib.error.HTTPError as e:
            raw, code = e.read(), e.code
        try:
            return code, json.loads(raw) if raw else None
        except ValueError:
            return code, raw.decode(errors="replace")

    def expect(self, want: int, method: str, path: str, body=None):
        code, data = self.call(method, path, body)
        check(code == want, f"{method} {path} : {code} au lieu de {want} ({str(data)[:300]})")
        return data


def run(*args: str, stdin: bytes | None = None, want: int | None = 0) -> subprocess.CompletedProcess:
    p = subprocess.run(args, input=stdin, capture_output=True)
    out = p.stdout.decode(errors="replace") + p.stderr.decode(errors="replace")
    if want is not None and (p.returncode == 0) != (want == 0):
        fail(f"{' '.join(args)} : code {p.returncode}\n{out}")
    p.out = out
    return p


def compose(*args: str, **kw):
    return run("docker", "compose", *args, **kw)


def admin(*args: str, **kw):
    return compose("exec", "-T", "backend", "python", "-m", "app.admin_cli", *args, **kw)


def env_set(**values) -> None:
    """Réécrit `.env` comme un exploitant le ferait : une ligne par variable ; `None` retire la ligne."""
    lines = [ln for ln in ENV.read_text().splitlines() if ln.split("=", 1)[0] not in values]
    lines += [f"{k}={v}" for k, v in values.items() if v is not None]
    ENV.write_text("\n".join(lines) + "\n")


def env_get(name: str) -> str:
    return next(ln.split("=", 1)[1] for ln in ENV.read_text().splitlines() if ln.startswith(name + "="))


def recreate() -> None:
    compose("up", "-d", "--force-recreate", "--wait", "--wait-timeout", "120", "backend")   # la commande du runbook, plus --wait pour que l'essai attende
    for _ in range(60):                                                                    # nginx doit retrouver le nouveau conteneur
        try:
            if Client().call("GET", "/api/health")[0] == 200:
                return
        except OSError:
            pass
        time.sleep(1)
    fail("Kaji ne répond pas après la recréation du backend")


def totp_code(secret: str, shift: int = 0) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(time.time() // 30) + shift), hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    return str((struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF) % 10**6).zfill(6)


def login(user: str = "admin", password: str = PASSWORD) -> Client:
    c = Client()
    c.expect(200, "POST", "/api/auth/login", {"username": user, "password": password})
    return c


def totp_login(secret: str) -> Client:
    c = Client()
    first = c.expect(200, "POST", "/api/auth/login", {"username": "protege", "password": PASSWORD})
    check(first.get("totp_required") is True, "le compte protégé s'ouvre sans second facteur")
    time.sleep(31 - time.time() % 30)                   # un code déjà accepté est refusé : attendre le pas suivant
    c.expect(200, "POST", "/api/auth/login/totp", {"challenge": first["challenge"], "code": totp_code(secret)})
    return c


def verify_ok(*expected: str) -> None:
    out = admin("verify").out
    for text in ("Résultat : OK", *expected):
        check(text in out, f"verify ne dit pas « {text} » :\n{out}")


def token_state(c: Client, cid: int) -> tuple[str, str]:
    mine = c.expect(200, "GET", "/api/me/proxmox-tokens")
    service = c.expect(200, "GET", f"/api/connections/{cid}/service-token")
    return next(x for x in mine["connections"] if x["conn_id"] == cid)["state"], service["token"]["state"]


ALL_OK = ("jetons déchiffrés : 1/1", "webhooks déchiffrés : 1/1", "Secrets TOTP de connexion : 1 ; déchiffrés : 1/1", "Secrets SSO / annuaire : 1 ; déchiffrés : 1/1")
PERSONAL_OK = ("Jetons Proxmox personnels : 1 ; déchiffrés : 1/1", "Jetons de service : 1 ; déchiffrés : 1/1")


def main() -> None:
    pve = run("docker", "inspect", "-f", '{{(index .NetworkSettings.Networks "kajiessai_default").IPAddress}}', "fakepve").stdout.decode().strip()

    # ---------------------------------------------------------------- données
    a = Client()
    a.expect(201, "POST", "/api/auth/setup", {"username": "admin", "password": PASSWORD})
    a = login()
    cid = a.expect(201, "POST", "/api/connections", {"name": "faux", "host": pve, "port": 8643, "user": "kaji@pve", "token_id": "kaji", "token_secret": SHARED, "verify_ssl": False})["id"]
    expires = (date.today() + timedelta(days=30)).isoformat()
    for path, tid, secret in (("/api/me/proxmox-tokens/%d", "perso", PERSONAL), ("/api/connections/%d/service-token", "service", SERVICE)):
        a.expect(200, "PUT", path % cid, {"pve_user": "alice@pve", "token_id": tid, "secret": secret, "expires_at": expires, "privsep": True})
    a.expect(201, "POST", f"/api/connections/{cid}/alerts/rules", {"name": "essai webhook", "kind": "cpu", "threshold": 100, "minutes": 120, "webhook_url": WEBHOOK})
    a.expect(201, "POST", f"/api/connections/{cid}/schedules", {"node": "n1", "gtype": "qemu", "vmid": 101, "action": "start", "days": [0], "time": "03:00"})
    a.expect(200, "PUT", "/api/auth-settings/oidc", {"values": {"issuer": "https://idp.example.com/realms/essai", "client_id": "kaji", "redirect_uri": "https://kaji.example.com/api/auth/oidc/callback"},
                                                     "secrets": {"client_secret": OIDC_SECRET}, "confirm": True})
    a.expect(201, "POST", "/api/kaji-users", {"username": "protege", "password": PASSWORD, "role": "viewer"})
    p = login("protege")
    totp_secret = p.expect(200, "POST", "/api/auth/totp/setup", {"password": PASSWORD})["secret"]
    recovery = p.expect(200, "POST", "/api/auth/totp/confirm", {"code": totp_code(totp_secret, -1)})["recovery_codes"]
    check(token_state(a, cid) == ("ok", "ok"), f"jetons personnel / de service pas « ok » : {token_state(a, cid)}")
    verify_ok(*ALL_OK, *PERSONAL_OK)
    ok("données créées : connexion, jeton personnel, jeton de service (clé en fichier monté), webhook, planification, secret SSO, compte avec TOTP")

    old_secret, old_token_key = env_get("KAJI_SECRET_KEY"), KEY_FILE.read_text().strip()
    old_env = ENV.read_text()
    run("sh", "tools/backup.sh", str(WORK / "avant"))
    before = next((WORK / "avant").glob("kaji-*.db"))
    ok("sauvegarde d'avant rotation")

    # ---------------------------------------------------------------- runbook § 3.1 : KAJI_SECRET_KEY
    new_secret = secrets.token_urlsafe(48)
    env_set(KAJI_SECRET_KEY=new_secret, KAJI_SECRET_KEY_PREVIOUS=old_secret)
    recreate()
    out = admin("rotate-secret-key", "--yes").out
    check("1 jeton(s) de connexion, 1 webhook(s), 1 secret(s) TOTP et 1 secret(s) SSO" in out, f"nombres inattendus : {out}")
    check("1 webhook(s)" in admin("rotate-secret-key", "--yes").out or "4 déjà à jour" in admin("rotate-secret-key", "--yes").out, "la rotation n'est pas rejouable")
    env_set(KAJI_SECRET_KEY_PREVIOUS=None)
    recreate()
    verify_ok(*ALL_OK, *PERSONAL_OK)
    a.expect(401, "GET", "/api/auth/me")
    a = login()
    check(a.expect(200, "POST", f"/api/connections/{cid}/test")["ok"] is True, "connexion inutilisable après rotation")
    totp_login(totp_secret)
    check(a.expect(200, "GET", "/api/auth-settings")["oidc"]["secrets"]["client_secret"] is True, "secret SSO perdu")
    check(a.expect(200, "GET", f"/api/connections/{cid}/alerts/rules")[0]["has_webhook"] is True, "webhook perdu")
    check(token_state(a, cid) == ("ok", "ok"), "les jetons à clé séparée ont été touchés par la rotation de KAJI_SECRET_KEY")
    ok("§ 3.1 rotation de KAJI_SECRET_KEY : tout ré-chiffré, anciennes sessions refusées, connexion, TOTP, SSO, webhook et jetons utilisables")

    # ---------------------------------------------------------------- deploiement.md : rotation de KAJI_TOKEN_KEY (clé en fichier)
    new_token_key = secrets.token_urlsafe(48)
    KEY_FILE.write_text(new_token_key + "\n")
    env_set(KAJI_TOKEN_KEY_PREVIOUS=old_token_key)
    recreate()
    check(token_state(a, cid) == ("ok", "ok"), "pendant la rotation, les deux clés devraient lire")
    out = admin("rotate-token-key", "--yes").out
    check("2 jeton(s) ré-chiffré(s) sur 2" in out, f"nombres inattendus : {out}")
    env_set(KAJI_TOKEN_KEY_PREVIOUS=None)
    recreate()
    verify_ok(*ALL_OK, *PERSONAL_OK)
    check(token_state(a, cid) == ("ok", "ok"), "jetons inutilisables après rotation")
    check(a.expect(200, "GET", "/api/connections") and a.call("GET", f"/api/connections/{cid}/resources")[0] in (200, 404), "appel Proxmox en échec")
    ok("rotation de KAJI_TOKEN_KEY (fichier monté) : 2 jetons ré-chiffrés, relus avec la seule nouvelle clé")

    # ---------------------------------------------------------------- runbook § 3.2 : jeton partagé
    a.expect(200, "PATCH", f"/api/connections/{cid}", {"token_id": "kaji2", "token_secret": SHARED + "-2"})
    check(a.expect(200, "POST", f"/api/connections/{cid}/test")["ok"] is True, "nouveau jeton partagé inutilisable")
    verify_ok("jetons déchiffrés : 1/1")
    ok("§ 3.2 remplacement du jeton partagé")

    # ---------------------------------------------------------------- § 4 : restauration après rotation
    run("sh", "tools/backup.sh", str(WORK / "apres"))
    p = run("sh", "tools/restore.sh", str(before), "--yes", want=1)
    check("REFUSÉE" in p.out, f"refus attendu : {p.out}")
    a = login()
    ok("§ 4 une sauvegarde d'avant rotation est refusée avec les clés actuelles, installation intacte")
    current_env, current_key = ENV.read_text(), KEY_FILE.read_text()
    ENV.write_text(old_env)
    KEY_FILE.write_text(old_token_key + "\n")
    recreate()
    run("sh", "tools/restore.sh", str(before), "--yes")
    verify_ok(*ALL_OK, *PERSONAL_OK)
    a = login()
    check(token_state(a, cid) == ("ok", "ok"), "jetons inutilisables après restauration avec les anciennes clés")
    ok("§ 4 la même sauvegarde se restaure avec les ANCIENNES clés")
    ENV.write_text(current_env)
    KEY_FILE.write_text(current_key)
    recreate()
    run("sh", "tools/restore.sh", str(next((WORK / "apres").glob("kaji-*.db"))), "--yes")
    a = login()
    verify_ok(*ALL_OK, *PERSONAL_OK)

    # ---------------------------------------------------------------- § 6.3 : clé perdue
    env_set(KAJI_SECRET_KEY=secrets.token_urlsafe(48))
    recreate()
    a = login()                                                    # comptes lisibles, nouvelles sessions possibles
    p = admin("verify", want=1)
    check("jetons déchiffrés : 0/1" in p.out, f"verify devait dire que le jeton est illisible : {p.out}")
    check(a.call("POST", f"/api/connections/{cid}/test")[0] < 600, "test de connexion")
    code, data = a.call("POST", f"/api/connections/{cid}/test")
    print(f"    (test de la connexion avec une clé perdue : HTTP {code} {str(data)[:160]})")
    check(code != 500, "§ 6.3 : tester une connexion illisible provoque une erreur 500")
    a.expect(200, "PATCH", f"/api/connections/{cid}", {"token_secret": SHARED + "-3"})
    check(a.expect(200, "POST", f"/api/connections/{cid}/test")["ok"] is True, "connexion ressaisie inutilisable")
    c = Client()
    first = c.expect(200, "POST", "/api/auth/login", {"username": "protege", "password": PASSWORD})
    code, data = c.call("POST", "/api/auth/login/totp", {"challenge": first["challenge"], "code": recovery[0]})
    print(f"    (code de secours avec la clé perdue : HTTP {code})")
    check(code == 200, f"§ 6.3 : « les codes de secours restent valables » est faux : {code} {data}")
    c = Client()
    first = c.expect(200, "POST", "/api/auth/login", {"username": "protege", "password": PASSWORD})
    code, data = c.call("POST", "/api/auth/login/totp", {"challenge": first["challenge"], "code": totp_code(totp_secret)})
    print(f"    (code de l'application avec la clé perdue : HTTP {code} {str(data)[:160]})")
    check(code != 500, "§ 6.3 : un code TOTP illisible provoque une erreur 500")
    users = a.expect(200, "GET", "/api/kaji-users")
    uid = next(u["id"] for u in users if u["username"] == "protege")
    code, data = a.call("DELETE", f"/api/kaji-users/{uid}/totp?confirm=true&name=protege")
    check(code in (200, 204), f"un administrateur ne peut pas retirer le TOTP : {code} {data}")
    login("protege")
    ok("§ 6.3 KAJI_SECRET_KEY perdue : comptes lisibles, connexion ressaisie, code de secours accepté, TOTP retiré par un administrateur")

    KEY_FILE.write_text(secrets.token_urlsafe(48) + "\n")
    recreate()
    a = login()
    states = token_state(a, cid)
    code, data = a.call("GET", f"/api/connections/{cid}/nodes")
    print(f"    (KAJI_TOKEN_KEY perdue : états {states}, appel Proxmox de l'utilisateur : HTTP {code} {str(data)[:160]})")
    check(code != 500, "KAJI_TOKEN_KEY perdue : erreur 500")
    for path, tid, secret in (("/api/me/proxmox-tokens/%d", "perso", PERSONAL), ("/api/connections/%d/service-token", "service", SERVICE)):
        a.expect(200, "PUT", path % cid, {"pve_user": "alice@pve", "token_id": tid, "secret": secret, "expires_at": expires, "privsep": True})
    check(token_state(a, cid) == ("ok", "ok"), "jetons ré-enregistrés inutilisables")
    ok("§ 6.3 KAJI_TOKEN_KEY perdue : les jetons se ré-enregistrent")

    # ---------------------------------------------------------------- § 6.5 : mot de passe perdu
    new_password = "un-autre-mot-de-passe-essai-34"
    compose("exec", "-T", "backend", "python", "-m", "app.admin_cli", "reset-password", "--user", "admin", stdin=f"{new_password}\n{new_password}\n".encode())
    a.expect(401, "GET", "/api/auth/me")
    login(password=new_password)
    ok("§ 6.5 mot de passe réinitialisé sur le serveur, anciennes sessions révoquées")

    # ---------------------------------------------------------------- aucun secret dans les journaux ni l'audit
    logs = compose("logs", "--no-color").out
    audit_text = json.dumps(login(password=new_password).expect(200, "GET", "/api/audit"))
    for value in (SHARED, PERSONAL, SERVICE, OIDC_SECRET, WEBHOOK, totp_secret, *recovery, PASSWORD, new_password, old_secret, new_secret, old_token_key, new_token_key):
        check(value not in logs, "un secret apparaît dans les journaux des conteneurs")
        check(value not in audit_text, "un secret apparaît dans l'audit")
    ok("aucun secret ni clé dans les journaux ni dans l'audit")


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent.parent)
    main()
