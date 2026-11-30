#!/usr/bin/env python3
"""Connexion par annuaire (ticket #443) avec le vrai Docker et un VRAI serveur LDAP (OpenLDAP jetable, LDAPS avec sa propre autorité, `memberOf`). Lancé par
`tools/essai_docker.sh annuaire`, qui détruit tout à la fin. N'est PAS l'annuaire d'une entreprise (ni Active Directory).
"""
import json
import os
import secrets
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from essai_rotations import Client, PASSWORD, check, compose, env_set, login, ok, recreate, run, totp_code  # noqa: E402

BASE_DN = "dc=essai,dc=test"
ADMIN_PW = os.environ["ESSAI_LDAP_ADMIN_PASSWORD"]
BIND_PW = f"lecture-{secrets.token_hex(10)}"
PEOPLE = {name: f"annuaire-{name}-{secrets.token_hex(8)}" for name in ("alice", "bob", "carol", "david")}
ADMINS, OPERATORS = f"cn=kaji-admins,ou=groups,{BASE_DN}", f"cn=kaji-operators,ou=groups,{BASE_DN}"


def ldap(tool: str, ldif: str, *extra: str) -> None:
    run("docker", "exec", "-i", "annuaire", tool, "-x", "-H", "ldap://localhost", "-D", f"cn=admin,{BASE_DN}", "-w", ADMIN_PW, *extra, stdin=ldif.encode())


def person(name: str) -> str:
    return f"uid={name},ou=people,{BASE_DN}"


def seed() -> None:
    entries = [f"dn: ou={ou},{BASE_DN}\nobjectClass: organizationalUnit\nou: {ou}\n" for ou in ("people", "groups")]
    entries.append(f"dn: cn=kaji-lecture,{BASE_DN}\nobjectClass: simpleSecurityObject\nobjectClass: organizationalRole\ncn: kaji-lecture\nuserPassword: {BIND_PW}\n")
    for name, pw in PEOPLE.items():
        entries.append(f"dn: {person(name)}\nobjectClass: inetOrgPerson\nuid: {name}\ncn: {name}\nsn: {name}\nuserPassword: {pw}\n")
    for group, member in (("kaji-admins", "alice"), ("kaji-operators", "bob")):
        entries.append(f"dn: cn={group},ou=groups,{BASE_DN}\nobjectClass: groupOfUniqueNames\ncn: {group}\nuniqueMember: {person(member)}\n")
    ldap("ldapadd", "\n".join(entries))
    acl = ("dn: olcDatabase={1}mdb,cn=config\nchangetype: modify\nadd: olcAccess\n"
           f'olcAccess: {{0}}to dn.subtree="{BASE_DN}" attrs=entry,uid,memberOf,objectClass,ou,cn by dn.exact="cn=kaji-lecture,{BASE_DN}" read by * break\n')
    run("docker", "exec", "-i", "annuaire", "ldapmodify", "-Y", "EXTERNAL", "-H", "ldapi:///", stdin=acl.encode())


def ldap_login(name: str, password: str, want: int = 200, body_check=None) -> Client:
    c = Client()
    code, data = c.call("POST", "/api/auth/ldap/login", {"username": name, "password": password})
    check(code == want, f"connexion par l'annuaire de {name!r} : {code} au lieu de {want} ({data})")
    return c


def me(c: Client) -> dict:
    return c.expect(200, "GET", "/api/auth/me")


def last_reason(admin: Client) -> str:
    return next(r["detail"] for r in admin.expect(200, "GET", "/api/audit?limit=20") if r["action"] == "login-ldap" and r["status"] == "error")


def configure(**values) -> None:
    env_set(**values)
    recreate()          # remet aussi à zéro rien d'autre : le limiteur est persistant


def main() -> None:
    seed()
    a = Client()
    a.expect(201, "POST", "/api/auth/setup", {"username": "admin", "password": PASSWORD})
    configure(KAJI_LDAP_URL="ldaps://annuaire.essai.test:636", KAJI_LDAP_CA_FILE="/run/ldap-ca.crt", KAJI_LDAP_BASE_DN=BASE_DN,
              KAJI_LDAP_BIND_DN=f"cn=kaji-lecture,{BASE_DN}", KAJI_LDAP_BIND_PASSWORD=BIND_PW)
    a = login()
    check(Client().expect(200, "GET", "/api/auth/ldap/status")["enabled"] is True, "annuaire non activé")
    for name, role in (("alice", "viewer"), ("bob", "viewer"), ("carol", "viewer")):
        a.expect(201, "POST", "/api/kaji-users", {"username": name, "password": PASSWORD, "role": role})
    test = a.expect(200, "POST", "/api/auth-settings/ldap/test", {})
    check(test["ok"] is True, f"« Tester » échoue : {test}")
    s = ldap_login("alice", PEOPLE["alice"])
    check(me(s)["username"] == "alice" and me(s)["role"] == "viewer", f"alice : {me(s)} (sans groupe configuré, le rôle ne doit pas changer)")
    ok("LDAPS avec certificat vérifié : « Tester » réussit, alice (compte Kaji existant) se connecte, rôle inchangé")

    for who, pw in (("alice", "mauvais-mot-de-passe"), ("alice", PEOPLE["bob"]), ("inconnu", "x" * 12)):
        ldap_login(who, pw, 401)
    a = login()
    ldap_login("david", PEOPLE["david"], 401)
    check("aucun compte de Kaji" in last_reason(a), f"david : motif inattendu : {last_reason(a)}")
    ok("mauvais mot de passe, personne inconnue et personne sans compte Kaji : refus")
    reset_throttle()
    for who, pw in (("*", PEOPLE["alice"]), ("ali*", PEOPLE["alice"]), ("alice)(uid=*", PEOPLE["alice"])):
        code, _ = Client().call("POST", "/api/auth/ldap/login", {"username": who, "password": pw})
        check(code in (401, 422), f"injection {who!r} : {code}")
    code, _ = Client().call("POST", "/api/auth/ldap/login", {"username": "alice", "password": ""})
    check(code == 422, f"mot de passe vide : {code}")
    ok("jokers et injection de filtre refusés, mot de passe vide refusé")

    # ------------------------------------------------------------ groupes → rôles
    reset_throttle()
    configure(KAJI_LDAP_ADMIN_GROUP=ADMINS, KAJI_LDAP_OPERATOR_GROUP=OPERATORS, KAJI_LDAP_AUTO_CREATE="true")
    roles = {n: me(ldap_login(n, PEOPLE[n]))["role"] for n in ("alice", "bob", "carol", "david")}
    check(roles == {"alice": "admin", "bob": "operator", "carol": "viewer", "david": "viewer"}, f"groupes → rôles : {roles}")
    ok(f"groupes réels (memberOf) → rôles : {roles} ; david créé à la première connexion")
    open_session = ldap_login("alice", PEOPLE["alice"])
    ldap("ldapmodify", f"dn: {ADMINS}\nchangetype: modify\nadd: uniqueMember\nuniqueMember: {person('carol')}\n-\ndelete: uniqueMember\nuniqueMember: {person('alice')}\n")
    check(me(open_session)["role"] == "admin", "la session ouverte aurait dû garder son rôle (limite documentée)")
    check(me(ldap_login("alice", PEOPLE["alice"]))["role"] == "viewer", "retirée du groupe, alice aurait dû perdre le rôle à la connexion suivante")
    check(me(ldap_login("carol", PEOPLE["carol"]))["role"] == "admin", "carol ajoutée au groupe administrateur")
    audit = login().expect(200, "GET", "/api/audit?limit=60")
    check(any(r["action"] == "role-sync" and r["user"] == "alice" for r in audit), "role-sync non audité")
    ok("retrait et ajout au groupe appliqués à la connexion suivante, audités ; la session déjà ouverte garde son rôle (limite documentée)")

    # ------------------------------------------------------------ compte retiré de l'annuaire
    run("docker", "exec", "annuaire", "ldapdelete", "-x", "-H", "ldap://localhost", "-D", f"cn=admin,{BASE_DN}", "-w", ADMIN_PW, person("bob"))
    ldap_login("bob", PEOPLE["bob"], 401)
    ok("compte retiré de l'annuaire : plus de nouvelle session")

    # ------------------------------------------------------------ TOTP de Kaji encore demandé
    reset_throttle()
    c = ldap_login("carol", PEOPLE["carol"])
    secret = c.expect(200, "POST", "/api/auth/totp/setup", {"password": PASSWORD})["secret"]
    c.expect(200, "POST", "/api/auth/totp/confirm", {"code": totp_code(secret, -1)})
    c = Client()
    first = c.expect(200, "POST", "/api/auth/ldap/login", {"username": "carol", "password": PEOPLE["carol"]})
    check(first.get("totp_required") is True, "le second facteur n'est pas demandé après l'annuaire")
    c.expect(401, "GET", "/api/auth/me")
    c.expect(200, "POST", "/api/auth/login/totp", {"challenge": first["challenge"], "code": totp_code(secret)})
    ok("double authentification de Kaji encore exigée après l'annuaire")

    # ------------------------------------------------------------ certificat, nom, chiffrement
    for label, change, back in (
            ("sans l'autorité", {"KAJI_LDAP_CA_FILE": ""}, {"KAJI_LDAP_CA_FILE": "/run/ldap-ca.crt"}),
            ("adresse absente du certificat", {"KAJI_LDAP_URL": "ldaps://sans-nom.essai.test:636"}, {"KAJI_LDAP_URL": "ldaps://annuaire.essai.test:636"}),
            ("adresse absente du certificat et mauvais nom attendu", {"KAJI_LDAP_URL": "ldaps://sans-nom.essai.test:636", "KAJI_LDAP_TLS_SERVER_NAME": "autre.essai.test"},
             {"KAJI_LDAP_URL": "ldaps://annuaire.essai.test:636", "KAJI_LDAP_TLS_SERVER_NAME": ""}),
            ("ldap:// sans STARTTLS", {"KAJI_LDAP_URL": "ldap://annuaire.essai.test:389"}, {"KAJI_LDAP_URL": "ldaps://annuaire.essai.test:636"}),
            ("mauvais mot de passe du compte de lecture", {"KAJI_LDAP_BIND_PASSWORD": "faux-mot-de-passe"}, {"KAJI_LDAP_BIND_PASSWORD": BIND_PW})):
        reset_throttle()
        configure(**change)
        ldap_login("alice", PEOPLE["alice"], 401)
        a = login()
        detail = a.expect(200, "POST", "/api/auth-settings/ldap/test", {})
        check(detail["ok"] is False, f"{label} : « Tester » devrait échouer : {detail}")
        print(f"    {label} : refus ; audit « {last_reason(a)} » ; Tester : « {detail['detail']} »")
        env_set(**back)
    ok("certificat non reconnu, mauvais nom, chiffrement absent, compte de lecture refusé : tout est refusé")
    reset_throttle()
    configure(KAJI_LDAP_URL="ldaps://sans-nom.essai.test:636", KAJI_LDAP_TLS_SERVER_NAME="annuaire.essai.test")
    ldap_login("alice", PEOPLE["alice"])
    ok("adresse absente du certificat mais KAJI_LDAP_TLS_SERVER_NAME correct (cas d'une adresse IP) : connexion")
    configure(KAJI_LDAP_URL="ldap://annuaire.essai.test:389", KAJI_LDAP_START_TLS="true", KAJI_LDAP_TLS_SERVER_NAME="")
    ldap_login("alice", PEOPLE["alice"])
    ok("STARTTLS sur le port 389 : connexion")

    run("docker", "stop", "annuaire")
    ldap_login("alice", PEOPLE["alice"], 401)
    a = login()
    check(me(a)["role"] == "admin", "repli local")
    ok("annuaire arrêté : refus, le compte local administrateur se connecte")

    logs = compose("logs", "--no-color").out + json.dumps(a.expect(200, "GET", "/api/audit?limit=200"))
    for value in (BIND_PW, ADMIN_PW, PASSWORD, secret, *PEOPLE.values()):
        check(value not in logs, "un secret apparaît dans les journaux ou l'audit")
    ok("aucun mot de passe dans les journaux ni dans l'audit")


def reset_throttle() -> None:
    """Le limiteur (5 échecs / 5 min, persistant) est remis à zéro entre les cas de refus : ici on essaie les refus, pas le limiteur (testé ailleurs)."""
    compose("exec", "-T", "backend", "python", "-c", "from sqlalchemy import text; from app.db import get_engine\nwith get_engine().begin() as c: c.execute(text('DELETE FROM login_failures'))")


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent.parent)
    main()
