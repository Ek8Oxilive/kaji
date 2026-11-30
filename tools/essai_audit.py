#!/usr/bin/env python3
"""Export de l'audit (ticket #445) avec le vrai Docker et un VRAI collecteur syslog (rsyslog, conteneur jetable) : arrivée des événements en TCP et UDP, rotation du fichier,
droits des fichiers, pannes des deux destinations, aucun secret. Lancé par `tools/essai_docker.sh audit`, qui détruit tout à la fin. N'est PAS le SIEM du propriétaire.
"""
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from essai_rotations import Client, PASSWORD, check, compose, env_set, login, ok, recreate, run  # noqa: E402

TOKEN = f"secret-jeton-{secrets.token_hex(12)}"
HOOK = f"https://hooks.example.com/{secrets.token_hex(12)}"
WRONG = f"mauvais-mot-de-passe-{secrets.token_hex(8)}"


def sh(command: str, container: str = "backend") -> str:
    if container == "backend":
        return compose("exec", "-T", "backend", "sh", "-c", command).stdout.decode()
    return run("docker", "exec", container, "sh", "-c", command).stdout.decode()


def received() -> list[str]:
    return sh("cat /var/log/kaji.log 2>/dev/null || true", "collecteur").splitlines()


def wait_for(predicate, what: str, seconds: int = 30):
    for _ in range(seconds * 2):
        if predicate():
            return
        time.sleep(0.5)
    check(False, what)


def touch(c: Client, cid: int, name: str) -> float:
    """Une action auditée (modification d'une connexion). Renvoie sa durée."""
    start = time.monotonic()
    c.expect(200, "PATCH", f"/api/connections/{cid}", {"name": name})
    return time.monotonic() - start


def in_collector(name: str) -> bool:
    return any(f'"target":"{name}"' in ln for ln in received())


def logs() -> str:
    return compose("logs", "--no-color", "backend").out


def main() -> None:
    a = Client()
    a.expect(201, "POST", "/api/auth/setup", {"username": "admin", "password": PASSWORD})
    a = login()
    Client().call("POST", "/api/auth/login", {"username": "admin", "password": WRONG})
    cid = a.expect(201, "POST", "/api/connections", {"name": "faux", "host": "192.0.2.10", "user": "kaji@pve", "token_id": "kaji", "token_secret": TOKEN})["id"]
    a.expect(201, "POST", f"/api/connections/{cid}/alerts/rules", {"name": "essai webhook", "kind": "cpu", "threshold": 100, "minutes": 120, "webhook_url": HOOK})
    a.expect(200, "PATCH", f"/api/connections/{cid}", {"token_secret": TOKEN + "-2"})

    # ------------------------------------------------------------ arrivée (TCP)
    touch(a, cid, "marque-tcp")
    wait_for(lambda: in_collector("marque-tcp"), "l'événement n'arrive pas au collecteur en TCP")
    lines = received()
    events = []
    for ln in lines:
        head, _, body = ln.partition("|")
        check(head == "local0.info kaji AUDIT", f"rsyslog n'a pas reconnu les champs RFC 5424 : {ln[:200]}")
        events.append(json.loads(body.strip()))
    audit_api = a.expect(200, "GET", "/api/audit?limit=100")
    audit_api = audit_api if isinstance(audit_api, list) else audit_api.get("items", [])
    check({e["id"] for e in audit_api} <= {e["id"] for e in events}, f"des entrées de /api/audit manquent au collecteur ({len(audit_api)} en base, {len(events)} reçues)")
    check(any(e["status"] == "error" and e["action"].startswith("login") for e in events), "l'échec de connexion n'est pas exporté")
    check(all({"ts", "service", "user", "action", "target", "status"} <= set(e) for e in events), "champs absents")
    ok(f"TCP : {len(events)} événements reçus par rsyslog, champs RFC 5424 reconnus, mêmes entrées que /api/audit")

    # ------------------------------------------------------------ fichier : droits et rotation
    for i in range(9000):
        touch(a, cid, f"rotation-{i:05d}-" + "x" * 60)
    listing = sh("cd /data && stat -c '%a %s %n' audit.jsonl*").split("\n")
    listing = [x.split() for x in listing if x]
    print("    fichiers :", listing)
    check(sorted(n for _, _, n in listing) == ["audit.jsonl", "audit.jsonl.1", "audit.jsonl.2"], "rotation : on attend le fichier courant et exactement 2 anciens")
    check(all(int(size) <= 1024 * 1024 for _, size, _ in listing), "un fichier dépasse la taille maximale")
    check(all(mode == "600" for mode, _, _ in listing), f"droits : tous les fichiers d'audit devraient être en 600 : {listing}")
    bad = sh("cd /data && python3 -c \"import json,glob; [json.loads(l) for f in glob.glob('audit.jsonl*') for l in open(f)]; print('json-ok')\"")
    check("json-ok" in bad, "une ligne n'est pas du JSON")
    ok("fichier : rotation par taille, 2 anciens gardés, tous en 600, chaque ligne en JSON")
    wait_for(lambda: in_collector("rotation-08999-" + "x" * 60), "le collecteur n'a pas suivi la rafale")

    # ------------------------------------------------------------ collecteur arrêté, puis revenu
    run("docker", "stop", "collecteur")
    slowest = max(touch(a, cid, f"panne-{i}") for i in range(30))
    check(slowest < 1.5, f"une action a pris {slowest:.1f} s pendant la panne du collecteur")
    wait_for(lambda: "syslog injoignable" in logs(), "la panne du syslog ne se voit pas dans les journaux de Kaji")
    check(logs().count("syslog injoignable") <= 2, "la panne inonde les journaux")
    check("panne-29" in sh("grep panne-29 /data/audit.jsonl"), "le fichier aurait dû continuer")
    run("docker", "start", "collecteur")
    time.sleep(3)
    for i in range(10):
        touch(a, cid, f"retour-{i}")
        time.sleep(0.2)
    wait_for(lambda: in_collector("retour-9"), "les événements ne reprennent pas après le retour du collecteur")
    ok(f"collecteur arrêté : Kaji répond (pire action {slowest * 1000:.0f} ms), panne journalisée sans inonder, reprise sans redémarrer ; perdus pour le syslog, gardés en base et dans le fichier")

    # ------------------------------------------------------------ collecteur figé (ne lit plus)
    run("docker", "pause", "collecteur")
    slowest = max(touch(a, cid, f"fige-{i}") for i in range(200))
    run("docker", "unpause", "collecteur")
    check(slowest < 1.5, f"une action a pris {slowest:.1f} s pendant que le collecteur était figé")
    ok(f"collecteur figé : aucune requête bloquée (pire action {slowest * 1000:.0f} ms)")

    # ------------------------------------------------------------ UDP
    env_set(KAJI_AUDIT_SYSLOG="udp://collecteur:514")
    recreate()
    a = login()
    touch(a, cid, "marque-udp")
    wait_for(lambda: in_collector("marque-udp"), "l'événement n'arrive pas en UDP")
    ok("UDP : les événements arrivent")

    # ------------------------------------------------------------ aucun secret (avant de remplir le disque : les journaux sont ceux des deux destinations)
    exported = "\n".join(received()) + sh("cat /data/audit.jsonl*") + logs()
    for value in (TOKEN, HOOK, WRONG, PASSWORD):
        check(value not in exported, "un secret apparaît dans l'export ou les journaux")
    ok("aucun secret (jeton, webhook, mots de passe) chez le collecteur, dans le fichier ni dans les journaux")

    # ------------------------------------------------------------ destination fichier pleine
    env_set(KAJI_AUDIT_FILE="/plein/audit.jsonl")
    recreate()
    a = login()
    sh("dd if=/dev/zero of=/plein/bourrage bs=1k count=4096 2>/dev/null || true")
    since = len(logs())
    slowest = max(touch(a, cid, f"disque-plein-{i}") for i in range(100))
    fresh = logs()[since:]
    check(slowest < 1.5, "une action est ralentie par le disque plein")
    wait_for(lambda: "export de l'audit" in logs(), "le disque plein ne se voit pas dans les journaux de Kaji")
    fresh = logs()[since:]
    check(fresh.count("Traceback") <= 2 and fresh.count("export de l'audit") <= 2, f"le disque plein inonde les journaux ({fresh.count('Traceback')} traces pour 100 actions)")
    check(a.expect(200, "GET", "/api/audit?limit=5") is not None, "l'audit en base")
    ok("fichier sur un disque plein : Kaji continue, la panne se voit dans ses journaux sans les inonder, l'audit reste en base")

    # ------------------------------------------------------------ configuration invalide
    env_set(KAJI_AUDIT_SYSLOG="http://collecteur:514")
    p = compose("up", "-d", "--force-recreate", "--wait", "--wait-timeout", "60", "backend", want=None)
    check(p.returncode != 0 and "KAJI_AUDIT_SYSLOG doit avoir la forme" in logs(), "une configuration invalide devrait empêcher le démarrage, avec le motif")
    ok("configuration invalide : Kaji refuse de démarrer et dit pourquoi")


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent.parent)
    main()
