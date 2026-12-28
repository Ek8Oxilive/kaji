"""Évaluation des alertes (lot #413). `evaluate` est testable sans boucle ni horloge ; le minuteur est dans `app/scheduler.py`.

Cycle d'une alerte à seuil, par sujet (nœud, stockage) : seuil dépassé → `pending` ; toujours dépassé après `minutes` → `firing` (notification) ; plus dépassé → `resolved` (notification),
ou supprimée si elle n'avait jamais atteint `firing`. `task_failed` : une alerte (déjà `resolved`, c'est un fait) par tâche en échec, sans jamais rejouer une tâche déjà vue.
Notification : webhook facultatif de la règle (adresse chiffrée en base, jamais journalisée ni renvoyée) ; un échec d'envoi est noté dans l'alerte, sans l'adresse.
Une connexion injoignable est ignorée (rien n'est résolu ni déclenché à tort) ; une erreur sur une règle n'arrête pas les autres.
"""
import asyncio
import ipaddress
import logging
import socket
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, backupcoverage, glpi, oldsnapshots, pveidentity
from .alertspec import THRESHOLD_KINDS, breaches, failed_tasks, guest_subject, read_measures
from .config import get_settings
from .crypto import decrypt
from .isospec import check_url, is_public_ip
from .models import AlertEvent, AlertRule
from .routers.cluster import Factory, _px

log = logging.getLogger("kaji.alerts")
ACTOR = "alertes"
Notifier = Callable[[str, str, dict], Awaitable[bool]]
LABEL = {"cpu": "CPU", "mem": "RAM", "storage": "stockage", "node_offline": "nœud hors ligne", "task_failed": "tâche en échec", "backup": "sauvegarde", "snapshot": "vieux snapshot"}
BACKUP_EVERY = timedelta(minutes=10)                            # lire le contenu des stockages coûte cher : pas à chaque minute
_BACKUPS: dict[int, tuple[datetime, dict]] = {}
SNAPSHOT_EVERY = timedelta(minutes=10)                          # une requête par machine : pas à chaque minute
SNAPSHOT_RETRY = timedelta(minutes=2)                           # lecture incomplète : réessayée plus tôt
SNAPSHOT_BUDGET = 20.0                                          # secondes : la boucle exécute aussi les actions planifiées, à la minute
_SNAPSHOTS: dict[int, tuple[datetime, dict]] = {}
UNREADABLE = "Lecture impossible"
LAST_EVALUATED: dict[int, datetime] = {}                        # connexion → dernière évaluation complète : la supervision (`app/monitoring.py`) sait si les alertes sont à jour


async def _resolve(host: str) -> list[str]:
    """Adresses d'un nom (ou l'adresse elle-même). Remplaçable dans les tests."""
    try:
        return [host] if ipaddress.ip_address(host) else []
    except ValueError:
        pass
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(i[4][0] for i in infos))


def _never_allowed(ip) -> bool:
    """Adresses refusées même quand les adresses privées sont permises (rejeu du pentest #450 : un nom résolu vers 127.0.0.1 passait avec l'option)."""
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved


async def safe_address(host: str) -> str | None:
    """Adresse à laquelle Kaji a le droit d'envoyer pour ce nom, ou None. Le nom est résolu ICI, toutes les adresses doivent être publiques (sauf `KAJI_WEBHOOK_ALLOW_PRIVATE`) ;
    jamais la boucle locale, le lien local (169.254.169.254) ni le réservé, qu'on les écrive ou qu'un nom y mène (revue #449). Sert aux webhooks et au SMTP."""
    try:
        ips = [ipaddress.ip_address(a.split("%")[0]) for a in await _resolve(host)]
    except Exception:
        return None
    if not ips or (not get_settings().kaji_webhook_allow_private and not all(is_public_ip(i) for i in ips)):
        return None
    if any(_never_allowed(i) for i in ips):
        return None
    return str(ips[0])


async def post_json(url: str, body: dict) -> bool:
    """POST JSON, 5 s, sans suivre de redirection. Renvoie True si le serveur répond 2xx. Jamais d'exception.
    La connexion se fait à l'adresse validée par `safe_address` (hôte remplacé par l'IP, `Host` et SNI conservés) : un changement de DNS entre le contrôle et l'envoi ne mène nulle part."""
    try:
        check_url(url)                                          # défense en profondeur : même contrôle qu'à l'enregistrement
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
        ip = await safe_address(host)
        if ip is None:
            return False
        netloc = f"[{ip}]" if ":" in ip else ip
        if parts.port:
            netloc += f":{parts.port}"
        headers = {"Host": parts.netloc}
        async with httpx.AsyncClient(timeout=5, follow_redirects=False) as c:
            r = await c.post(urlunsplit(parts._replace(netloc=netloc)), json=body, headers=headers, extensions={"sni_hostname": host})
        return 200 <= r.status_code < 300
    except Exception:
        return False


async def send_webhook(url: str, text: str, payload: dict) -> bool:
    """Webhook d'alerte : `{text, kaji}` (compatible Slack / Mattermost)."""
    return await post_json(url, {"text": text, "kaji": payload})


def _message(rule: AlertRule, subject: str, value: int | None, state: str) -> str:
    what = LABEL.get(rule.kind, rule.kind)
    if rule.kind == "backup":
        if subject == UNREADABLE:
            base = "sauvegardes à nouveau lisibles" if state == "resolved" else "sauvegardes illisibles en tout ou partie (droits du jeton, nœud ou stockage) : surveillance incomplète"
        elif state == "resolved":
            base = f"{subject} : plus en défaut de sauvegarde"
        else:
            base = f"{subject} : " + ("aucune sauvegarde" if not value else f"dernière sauvegarde il y a {value} j (maximum {rule.threshold} j)")
    elif rule.kind == "snapshot":
        if subject == UNREADABLE:
            base = "snapshots à nouveau lisibles" if state == "resolved" else "snapshots de certaines machines illisibles (nœud injoignable ou droits du jeton) : surveillance incomplète"
        elif state == "resolved":
            base = f"{subject} : plus de vieux snapshot"
        else:
            base = f"{subject} : snapshot vieux de {value} j (maximum {rule.threshold} j)"
    elif rule.kind in THRESHOLD_KINDS:
        base = f"{what} {value} % sur {subject} (seuil {rule.threshold} %, depuis {rule.minutes} min)"
    else:
        base = f"{what} : {subject}"
    return f"[Kaji] {'RÉSOLU' if state == 'resolved' else 'ALERTE'} {rule.name} : {base}"


async def _notify(db: Session, notifier: Notifier, rule: AlertRule, ev: AlertEvent, state: str) -> None:
    text = _message(rule, ev.subject, ev.value, state)
    glpi.on_alert(db, rule, ev, state, text, ev.resolved_at if state == "resolved" else ev.fired_at)      # ticket GLPI (#640) : mis en file ici, envoyé à part ; AVANT l'audit, qui valide la transaction
    audit.record(db, username=ACTOR, connection_id=rule.conn_id, action=f"alert-{state}", target=f"{rule.name}: {ev.subject}"[:200], status="started", detail=text[:200])
    if not rule.webhook_enc:
        return
    try:
        url = decrypt(get_settings().kaji_secret_key, rule.webhook_enc)
    except Exception:
        ev.detail = "adresse du webhook illisible"
        return
    ok = await notifier(url, text, {"rule": rule.name, "kind": rule.kind, "subject": ev.subject, "value": ev.value, "state": state})
    if not ok:
        ev.detail = "notification échouée"[:200]


def _snapshot_state(rule: AlertRule, data: tuple | None, m: dict, opened: dict) -> tuple[dict[str, int], set[str]]:
    """`(sujets en défaut, sujets gelés)`. Gelé : la machine n'a pas pu être lue, ou n'est plus dans une liste que Proxmox filtre peut-être ; son alerte n'est ni déclenchée ni résolue."""
    if data is None:
        return {UNREADABLE: 0}, set(opened)
    snaps = data[0]
    current = breaches("snapshot", rule.threshold, m)
    frozen = {guest_subject(g) for g in snaps["unreadable"]}
    if snaps["hidden"]:
        frozen |= set(opened) - {UNREADABLE} - {guest_subject(g) for g in snaps["guests"]}
    if frozen or oldsnapshots.blind(snaps):
        current[UNREADABLE] = 0
    return current, frozen


async def _threshold_rule(db: Session, notifier: Notifier, rule: AlertRule, m: dict, now: datetime, out: list) -> None:
    opened = {e.subject: e for e in db.scalars(select(AlertEvent).where(AlertEvent.rule_id == rule.id, AlertEvent.status.in_(("pending", "firing"))))}
    frozen: set[str] = set()
    if rule.kind == "snapshot":
        current, frozen = _snapshot_state(rule, m["snapshot"], m, opened)
    elif rule.kind == "backup" and m["backup"] is None:      # lecture impossible : on le SIGNALE, sans déclencher ni résoudre aucune machine
        current = {s: e.value for s, e in opened.items()} | {UNREADABLE: 0}
    else:
        current = breaches(rule.kind, rule.threshold, m)
        if rule.kind == "backup" and m["backup"][0]["unreadable"]:
            # lecture partielle : « pas vue » ne veut pas dire « aucune sauvegarde ». Aucune machine n'est déclenchée, les alertes ouvertes restent ;
            # celles dont une sauvegarde récente a été vue se résolvent quand même
            frozen, current = set(current), {UNREADABLE: 0}
    for subject, value in current.items():
        ev = opened.get(subject)
        if ev is None:
            ev = AlertEvent(rule_id=rule.id, conn_id=rule.conn_id, subject=subject, status="pending", since=now, value=value,
                            detail=m.get("labels", {}).get(rule.kind, {}).get(subject))
            db.add(ev)
            opened[subject] = ev
        ev.value = value
        since = ev.since if ev.since.tzinfo else ev.since.replace(tzinfo=timezone.utc)
        if ev.status == "pending" and now - since >= timedelta(minutes=rule.minutes):
            ev.status, ev.fired_at = "firing", now
            await _notify(db, notifier, rule, ev, "firing")
            out.append({"rule": rule.id, "subject": subject, "state": "firing", "value": value})
    for subject, ev in opened.items():
        if subject in current or subject in frozen:
            continue
        if ev.status == "firing":
            ev.status, ev.resolved_at = "resolved", now
            await _notify(db, notifier, rule, ev, "resolved")
            out.append({"rule": rule.id, "subject": subject, "state": "resolved", "value": ev.value})
        else:
            db.delete(ev)                                       # jamais déclenchée : on n'en garde pas de trace
    db.commit()


async def _task_rule(db: Session, notifier: Notifier, rule: AlertRule, tasks, now: datetime, out: list) -> None:
    new = failed_tasks(tasks, rule.cursor)
    if rule.cursor == 0 and new:                                # première évaluation : on ne remonte pas l'historique, on se cale sur la fin de la dernière tâche
        rule.cursor = new[-1]["end"]
        db.commit()
        return
    for t in new[-20:]:                                         # au plus 20 alertes par passage
        subject = f"{t['type']} {t['id']}@{t['node']}".strip()[:80]
        ev = AlertEvent(rule_id=rule.id, conn_id=rule.conn_id, subject=subject, status="resolved", since=now, fired_at=now, resolved_at=now, detail=t["status"][:200])
        db.add(ev)
        await _notify(db, notifier, rule, ev, "firing")
        out.append({"rule": rule.id, "subject": subject, "state": "firing", "value": None})
    if new:
        rule.cursor = new[-1]["end"]
    db.commit()


async def _backup_data(db: Session, factory: Factory, conn_id: int, resources, now: datetime) -> dict | None:
    """Sauvegardes de la connexion (mises en cache `BACKUP_EVERY`) ; `None` si on ne peut rien conclure (rien de lisible, droits insuffisants)."""
    cached = _BACKUPS.get(conn_id)
    if cached and timedelta() <= now - cached[0] < BACKUP_EVERY:
        return cached[1]

    async def px(path, /, **params):
        return await _px(db, factory, conn_id, "get", path, **params)
    try:
        data = await backupcoverage.collect(px, resources)
    except Exception:
        log.exception("alertes: sauvegardes")
        return None
    if backupcoverage.blind(data):
        return None
    _BACKUPS[conn_id] = (now, data)
    return data


async def _snapshot_data(db: Session, factory: Factory, conn_id: int, resources, now: datetime) -> dict | None:
    """Snapshots de la connexion, gardés `SNAPSHOT_EVERY` (`SNAPSHOT_RETRY` si des machines n'ont pas pu être lues) ; `None` si la lecture a échoué."""
    cached = _SNAPSHOTS.get(conn_id)
    if cached and timedelta() <= now - cached[0] < (SNAPSHOT_RETRY if cached[1]["unreadable"] else SNAPSHOT_EVERY):
        return cached[1]

    async def px(path, /, **params):
        return await _px(db, factory, conn_id, "get", path, **params)
    try:
        data = await oldsnapshots.collect(px, resources, budget=SNAPSHOT_BUDGET)
    except Exception:
        log.exception("alertes: snapshots")
        return None
    _SNAPSHOTS[conn_id] = (now, data)
    return data


async def evaluate(db: Session, factory: Factory, now: datetime | None = None, notifier: Notifier = send_webhook) -> list[dict]:
    """Évalue toutes les règles actives ; renvoie les changements d'état (déclenchée, résolue)."""
    now = now or datetime.now(timezone.utc)
    out: list[dict] = []
    rules = db.scalars(select(AlertRule).where(AlertRule.enabled.is_(True)).order_by(AlertRule.conn_id, AlertRule.id)).all()
    by_conn: dict[int, list[AlertRule]] = {}
    for r in rules:
        by_conn.setdefault(r.conn_id, []).append(r)
    for conn_id, group in by_conn.items():
        with pveidentity.scope():                           # une portée par connexion : les alertes portent l'identité qui a lu SES mesures
            try:
                resources = await _px(db, factory, conn_id, "get", "/cluster/resources")
                tasks = await _px(db, factory, conn_id, "get", "/cluster/tasks") if any(r.kind == "task_failed" for r in group) else None
            except HTTPException:
                continue                                            # connexion injoignable : rien n'est déclenché ni résolu à tort
            except Exception:
                log.exception("alertes: lecture")
                continue
            m = read_measures(resources)
            if any(r.kind == "backup" for r in group):
                data = await _backup_data(db, factory, conn_id, resources, now)
                m["backup"] = None if data is None else (data, now)
                if data is not None:
                    m.setdefault("labels", {})["backup"] = {guest_subject(g): g["name"] for g in data["guests"]}
            if any(r.kind == "snapshot" for r in group):
                data = await _snapshot_data(db, factory, conn_id, resources, now)
                m["snapshot"] = None if data is None else (data, now)
                if data is not None:
                    m.setdefault("labels", {})["snapshot"] = {guest_subject(g): g["name"] for g in data["guests"]} | {UNREADABLE: f"{len(data['unreadable'])} machine(s) non lue(s)" if data["unreadable"] else "droits du jeton insuffisants"}
            complete = True
            for rule in group:
                try:
                    if rule.kind == "task_failed":
                        await _task_rule(db, notifier, rule, tasks, now, out)
                    else:
                        await _threshold_rule(db, notifier, rule, m, now, out)
                except Exception:
                    complete = False
                    db.rollback()
                    log.exception("alertes: règle %s", rule.id)
            if complete:
                LAST_EVALUATED[conn_id] = now
    return out
