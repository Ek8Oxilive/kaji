"""Rapport de santé hebdomadaire (#628) : collecte en lecture seule (nœuds, disques SMART, certificats, mises à jour, sauvegardes), rédaction FR / EN et envoi planifié.

Tout ce qui n'a pas pu être lu est dit dans le rapport : il n'annonce « rien à signaler » que si TOUT a été lu. Aucune écriture chez Proxmox (`apt update` n'est pas relancé).
La collecte passe par la même fabrique que les autres tâches de fond (jeton de service s'il existe). Planification : une fois par semaine, à la minute réglée ; un créneau manqué n'est jamais rattrapé.
"""
import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, healthsend, pveidentity
from .backupcoverage import blind, problems
from .backupcoverage import collect as backup_coverage
from .config import get_settings
from .crypto import decrypt
from .models import Connection, HealthReport
from .routers.cluster import Factory, _params, http_error
from .schedulespec import is_due
from .systemspec import shape_certificates, shape_disks, shape_updates

log = logging.getLogger("kaji.healthreport")
ACTOR = "rapport de santé"
HEALTHY = ("PASSED", "OK")
MAX_LINES = 60                                     # par rubrique : un mail reste lisible, un message Teams reste sous la limite

Say = Callable[..., str]


def translator(lang: str) -> Say:
    def say(fr: str, en: str, **values) -> str:
        return (en if lang == "en" else fr).format(**values)
    return say


@dataclass
class Line:
    level: str                                     # warn (à traiter), unread (pas lu), info
    text: str


@dataclass
class Section:
    key: str
    title: str
    lines: list[Line] = field(default_factory=list)
    ok: str = ""                                   # texte quand il n'y a rien à signaler


@dataclass
class Report:
    cluster: str
    subject: str
    summary: str
    generated: str
    sections: list[Section]
    warnings: int
    unread: int

    def text(self) -> str:
        out = [self.subject, self.generated, "", self.summary]
        for s in self.sections:
            out += ["", s.title]
            shown = s.lines[:MAX_LINES]
            out += [f"  {MARK[line.level]} {line.text}" for line in shown]
            if len(s.lines) > len(shown):
                out.append(f"  … (+{len(s.lines) - len(shown)})")
            if not s.lines:
                out.append(f"  {s.ok}")
        return "\n".join(out) + "\n"

    def as_dict(self) -> dict:
        return {"cluster": self.cluster, "subject": self.subject, "summary": self.summary, "generated": self.generated, "warnings": self.warnings, "unread": self.unread,
                "sections": [{"key": s.key, "title": s.title, "ok": s.ok, "lines": [{"level": x.level, "text": x.text} for x in s.lines]} for s in self.sections],
                "text": self.text()}


MARK = {"warn": "[!]", "unread": "[?]", "info": "-"}


async def _read(client, path: str) -> tuple[str, object]:
    try:
        data = await client.get(path)
    except httpx.HTTPStatusError as e:
        return ("forbidden" if e.response.status_code == 403 else "error"), None
    except httpx.HTTPError:
        return "error", None
    return ("ok", data) if isinstance(data, list) else ("error", None)


def _unread(say: Say, node: str, state: str) -> Line:
    if state == "forbidden":
        return Line("unread", say("{node} : lecture refusée par Proxmox (droit manquant)", "{node}: Proxmox denied the read (missing privilege)", node=node))
    return Line("unread", say("{node} : lecture impossible", "{node}: could not be read", node=node))


def _disk_section(say: Say, row: HealthReport, per_node: list) -> Section:
    s = Section("disks", say("Disques (SMART)", "Disks (SMART)"))
    count = 0
    for node, (state, raw) in per_node:
        if state != "ok":
            s.lines.append(_unread(say, node, state))
            continue
        for d in shape_disks(raw):
            count += 1
            who = f"{node} {d['device']}" + (f" ({d['model']})" if d["model"] else "")
            health = (d["health"] or "").upper()
            used = None if d["wearout"] is None else round(100 - d["wearout"])      # Proxmox donne la vie RESTANTE ; on parle d'usure, comme son interface
            if health not in HEALTHY and health not in ("", "UNKNOWN"):
                s.lines.append(Line("warn", say("{who} : santé SMART « {health} »", "{who}: SMART health \"{health}\"", who=who, health=d["health"])))
            elif health in ("", "UNKNOWN"):
                s.lines.append(Line("info", say("{who} : santé SMART inconnue (fréquent sur un disque virtuel ou derrière un contrôleur RAID)", "{who}: SMART health unknown (common for virtual disks or behind a RAID controller)", who=who)))
            if used is not None and used >= row.wear_percent:
                s.lines.append(Line("warn", say("{who} : usure {used} %", "{who}: {used}% worn", who=who, used=used)))
    s.ok = say("Rien à signaler ({n} disque(s) vérifié(s)).", "Nothing to report ({n} disk(s) checked).", n=count)
    return s


def _cert_section(say: Say, row: HealthReport, per_node: list, now: datetime) -> Section:
    s = Section("certificates", say("Certificats", "Certificates"))
    count = 0
    for node, (state, raw) in per_node:
        if state != "ok":
            s.lines.append(_unread(say, node, state))
            continue
        for c in shape_certificates(raw):
            if not c["not_after"]:
                s.lines.append(Line("unread", say("{node} {file} : date d'expiration illisible", "{node} {file}: expiry date unreadable", node=node, file=c["file"])))
                continue
            end = datetime.fromisoformat(c["not_after"])
            end = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
            count += 1
            days = (end - now).days
            if end <= now:
                s.lines.append(Line("warn", say("{node} {file} : EXPIRÉ depuis le {date}", "{node} {file}: EXPIRED since {date}", node=node, file=c["file"], date=end.date().isoformat())))
            elif days < row.cert_days:
                s.lines.append(Line("warn", say("{node} {file} : expire dans {days} jour(s), le {date}", "{node} {file}: expires in {days} day(s), on {date}", node=node, file=c["file"], days=days, date=end.date().isoformat())))
    s.ok = say("Rien à signaler ({n} certificat(s), aucun n'expire avant {days} jours).", "Nothing to report ({n} certificate(s), none expires within {days} days).", n=count, days=row.cert_days)
    return s


def _update_section(say: Say, per_node: list) -> Section:
    s = Section("updates", say("Mises à jour disponibles", "Available updates"))
    for node, (state, raw) in per_node:
        if state != "ok":
            s.lines.append(_unread(say, node, state))
            continue
        packages = [u["package"] for u in shape_updates(raw)]
        if packages:
            shown = ", ".join(packages[:8]) + ("…" if len(packages) > 8 else "")
            s.lines.append(Line("warn", say("{node} : {n} paquet(s) à mettre à jour ({shown})", "{node}: {n} package(s) to update ({shown})", node=node, n=len(packages), shown=shown)))
    s.ok = say("Aucun paquet en attente (d'après le dernier « apt update » de chaque nœud).", "No pending package (as of each node's last \"apt update\").")
    return s


async def _backup_section(say: Say, row: HealthReport, client, resources, now: datetime) -> Section:
    """Machines sans sauvegarde récente : mêmes lectures et mêmes règles que la page Sauvegardes (`app/backupcoverage.py`)."""
    s = Section("backups", say("Sauvegardes", "Backups"))

    async def px(path: str, /, **params):
        try:
            return await client.get(path, **params)
        except httpx.HTTPError as e:
            raise http_error(e) from None

    data = await backup_coverage(px, resources)
    for u in data["unreadable"]:
        where = " / ".join(x for x in (u["node"], u["storage"]) if x)
        s.lines.append(Line("unread", say("{where} : sauvegardes non lues en entier (nœud hors ligne, stockage en panne ou droits insuffisants)",
                                          "{where}: backups not fully read (node offline, storage failing or missing privileges)", where=where)))
    if data["hidden"]:
        s.lines.append(Line("unread", say("Aucun stockage de sauvegarde visible : droits du jeton insuffisants pour les voir.", "No backup storage visible: the token lacks the privileges to see them.")))
    if blind(data):                                                       # rien ne permet de conclure : aucune machine n'est accusée à tort
        s.lines.append(Line("unread", say("Lecture impossible : aucune machine n'est déclarée sans sauvegarde.", "Could not be read: no machine is reported as lacking a backup.")))
        return s
    if data["no_storage"]:
        s.lines.append(Line("warn", say("Aucun stockage de sauvegarde configuré sur ce cluster.", "No backup storage is configured on this cluster.")))
    for p in problems(data, row.backup_days, now):
        who = f"{'VM' if p['type'] == 'qemu' else 'CT'} {p['vmid']}" + (f" ({p['name']})" if p["name"] else "")
        if p["status"] == "none":
            text = say("{who} : aucune sauvegarde", "{who}: no backup", who=who)
        else:
            text = say("{who} : dernière sauvegarde il y a {days} jour(s)", "{who}: last backup {days} day(s) ago", who=who, days=p["age_days"])
        s.lines.append(Line("warn", text))
    s.ok = say("Toutes les machines ({n}) ont une sauvegarde de moins de {days} jour(s).", "All machines ({n}) have a backup less than {days} day(s) old.", n=len(data["guests"]), days=row.backup_days)
    return s


async def collect(db: Session, factory: Factory, conn_id: int, row: HealthReport, now: datetime | None = None) -> Report:
    """Le rapport de maintenant. Ne lève pas si le cluster est injoignable : le rapport le dit."""
    now = now or datetime.now(timezone.utc)
    say = translator(row.lang)
    conn = db.get(Connection, conn_id)
    cluster = conn.name if conn else str(conn_id)
    sections: list[Section] = []
    nodes_section = Section("nodes", say("Nœuds", "Nodes"))
    client = None
    try:
        client = factory(**_params(conn))
        state, raw = await _read(client, "/nodes")
        if state != "ok":
            nodes_section.lines.append(Line("unread", say("Cluster injoignable ou liste des nœuds refusée : rien n'a pu être vérifié.", "Cluster unreachable or node list denied: nothing could be checked.")))
            sections.append(nodes_section)
        else:
            nodes = sorted((r for r in raw if isinstance(r, dict) and isinstance(r.get("node"), str)), key=lambda r: r["node"])
            online = [r["node"] for r in nodes if r.get("status") == "online"]
            for r in nodes:
                if r["node"] not in online:
                    nodes_section.lines.append(Line("warn", say("{node} : hors ligne (ses disques, certificats et mises à jour ne sont pas vérifiés)", "{node}: offline (its disks, certificates and updates are not checked)", node=r["node"])))
            nodes_section.ok = say("Tous en ligne ({n}).", "All online ({n}).", n=len(online))
            sections.append(nodes_section)

            async def read_all(path: str) -> list:
                results = await asyncio.gather(*(_read(client, f"/nodes/{n}/{path}") for n in online))
                return list(zip(online, results))

            disks, certs, updates = await asyncio.gather(read_all("disks/list"), read_all("certificates/info"), read_all("apt/update"))
            sections += [_disk_section(say, row, disks), _cert_section(say, row, certs, now), _update_section(say, updates)]
            state, resources = await _read(client, "/cluster/resources")
            if state == "ok":
                sections.append(await _backup_section(say, row, client, resources, now))
            else:
                sections.append(Section("backups", say("Sauvegardes", "Backups"), [Line("unread", say("Liste des machines illisible : sauvegardes non vérifiées", "Machine list unreadable: backups not checked"))]))
    except HTTPException as e:                                                  # jeton de service absent, expiré, refusé…
        nodes_section.lines.append(Line("unread", str(e.detail)[:200]))
        sections = [nodes_section]
    finally:
        if client is not None:
            await client.aclose()

    warnings = sum(1 for s in sections for x in s.lines if x.level == "warn")
    unread = sum(1 for s in sections for x in s.lines if x.level == "unread")
    if warnings:
        summary = say("{n} point(s) à surveiller.", "{n} item(s) need attention.", n=warnings)
    elif unread:
        summary = say("Aucun problème vu, mais la vérification est incomplète.", "No problem found, but the check is incomplete.")
    else:
        summary = say("Tout va bien.", "All good.")
    if unread:
        summary += " " + say("{n} lecture(s) impossible(s) : voir [?].", "{n} item(s) could not be read: see [?].", n=unread)
    local = now.astimezone(ZoneInfo(row.timezone))
    subject = say("[Kaji] Santé de {cluster} : {state}", "[Kaji] Health of {cluster}: {state}", cluster=cluster,
                  state=say("{n} à surveiller", "{n} to check", n=warnings) if warnings else (say("incomplet", "incomplete") if unread else "OK"))
    generated = say("Rapport du {date} ({zone})", "Report of {date} ({zone})", date=local.strftime("%Y-%m-%d %H:%M"), zone=row.timezone)
    return Report(cluster, subject, summary, generated, sections, warnings, unread)


def recipients(row: HealthReport) -> list[str]:
    return [a for a in row.mail_to.split(",") if a]


def _secret(blob: str | None) -> str | None:
    return decrypt(get_settings().kaji_secret_key, blob) if blob else None


async def deliver(row: HealthReport, channel: str, subject: str, text: str) -> str | None:
    """Envoie sur un canal (`email` ou `teams`). Renvoie None si c'est parti, sinon la raison, sans aucune valeur secrète."""
    try:
        if channel == "email":
            password = _secret(row.smtp_password_enc)
            return await healthsend.send_mail(healthsend.Smtp(row.smtp_host, row.smtp_port, row.smtp_security, row.smtp_user, password, row.mail_from, recipients(row)), subject, text)
        url = _secret(row.teams_url_enc)
        if not url:
            return "adresse Teams non définie"
        return None if await healthsend.send_teams(url, subject, text) else "envoi Teams échoué"
    except ValueError:
        return "secret enregistré illisible : saisis-le à nouveau"


async def send_report(db: Session, factory: Factory, row: HealthReport, now: datetime) -> tuple[str, str]:
    report = await collect(db, factory, row.conn_id, row, now)
    text = report.text()
    results: list[str] = []
    failed = False
    for channel, on in (("email", row.email_enabled), ("teams", row.teams_enabled)):
        if on:
            error = await deliver(row, channel, report.subject, text)
            failed = failed or error is not None
            results.append(f"{channel} : {error or 'envoyé'}")
    if not results:
        return "error", "aucun canal d'envoi activé"
    return ("error" if failed else "ok"), " ; ".join(results)[:200]


async def run_due(db: Session, factory: Factory, now: datetime | None = None) -> list[int]:
    """Envoie les rapports dus à `now` ; renvoie les connexions traitées."""
    now = now or datetime.now(timezone.utc)
    done: list[int] = []
    for row in db.scalars(select(HealthReport).where(HealthReport.enabled.is_(True)).order_by(HealthReport.conn_id)).all():
        try:
            due, key = is_due([row.weekday], row.time, row.timezone, now, row.last_key)
            if not due or db.get(Connection, row.conn_id) is None:
                continue
            row.last_key = key                                   # mémorisé AVANT d'envoyer : un plantage ne renvoie pas le rapport
            db.commit()
            with pveidentity.scope():
                status, detail = await send_report(db, factory, row, now)
                row.last_sent_at, row.last_status, row.last_detail = now, status, detail
                db.commit()
                audit.record(db, username=ACTOR, connection_id=row.conn_id, action="health-report-send", target=f"connexion #{row.conn_id}",
                             status="started" if status == "ok" else "error", detail=detail)
            done.append(row.conn_id)
        except Exception:                                        # un rapport en échec n'empêche pas les autres
            db.rollback()
            log.exception("rapport de santé, connexion %s", row.conn_id)
    return done
