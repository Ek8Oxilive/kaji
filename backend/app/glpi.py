"""Tickets GLPI ouverts par les alertes (#640) : file d'envoi en base et boucle d'envoi. Le client HTTP est dans `app/glpiclient.py`, les réglages dans `app/routers/glpi.py`.

`on_alert` (appelé par `app/alerts.py`) n'écrit QUE dans la base, dans la même transaction que le passage de l'alerte en « firing » : un GLPI lent ne retarde jamais l'évaluation.
`loop` envoie ensuite, à part. Un seul ticket par alerte :
- une ligne par alerte (`event_id` unique), avec une référence aléatoire écrite dans le ticket ;
- `posted_at` et le prochain essai sont enregistrés AVANT l'envoi : après une réponse perdue ou un redémarrage, Kaji cherche la référence dans GLPI et ne recrée le ticket que s'il est absent ;
  si la recherche échoue, rien n'est créé.
Essais espacés (`DELAYS`), puis abandon visible dans l'alerte. Plafond de tickets par heure : au-delà, l'alerte attend (`waiting`) et n'ouvre un ticket plus tard que si elle dure encore.
À la résolution, un suivi est ajouté ; le ticket n'est jamais fermé.
"""
import asyncio
import html
import logging
import re
import secrets
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from . import audit
from .config import get_settings
from .crypto import decrypt
from .glpiclient import GlpiError, GlpiSession
from .models import AlertEvent, AlertRule, Connection, GlpiSettings, GlpiTicket

log = logging.getLogger("kaji.glpi")
ACTOR = "tickets GLPI"
DELAYS = [timedelta(minutes=m) for m in (2, 5, 15, 30, 60, 120, 240)]      # attente après chaque échec ; au 8e, abandon
MAX_ATTEMPTS = len(DELAYS) + 1
PER_PASS = 20
HOUR = timedelta(hours=1)
CAPPED = "plafond de tickets par heure atteint : le ticket s'ouvrira si l'alerte dure encore"
CAPPED_OVER = "alerte terminée avant qu'un ticket puisse s'ouvrir (plafond par heure)"
TITLE_MAX = 250


def _utc(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _plain(value) -> str:
    """Texte sans chevron ni caractère de contrôle. GLPI 9.5 décode `&lt;` avant l'affichage : échapper ne suffirait pas, les chevrons sont donc REMPLACÉS."""
    return re.sub(r"&(?=#|\w{1,32};)", "& ", audit.clean(str(value)).replace("<", "‹").replace(">", "›"))


def _html(value) -> str:
    return html.escape(_plain(value), quote=True)


def _when(d: datetime) -> str:
    return _utc(d).astimezone(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")


def configured(cfg: GlpiSettings | None) -> bool:
    return cfg is not None and bool(cfg.enabled and cfg.url and cfg.user_token_enc)


def _measure(rule: AlertRule, value: int | None) -> list[tuple[str, str]]:
    from .alertspec import THRESHOLD_KINDS
    if rule.kind not in THRESHOLD_KINDS or value is None:
        return []
    unit = "%" if rule.kind in ("cpu", "mem", "storage") else "j"
    limit = [("Seuil", f"{rule.threshold} {unit}")]
    return limit if unit == "j" and not value else [("Mesure", f"{value} {unit}"), *limit]          # 0 jour : aucune sauvegarde, ou lecture impossible (le texte le dit)


def _content(cfg: GlpiSettings, rule: AlertRule, ev: AlertEvent, conn: str, text: str, ref: str) -> str:
    rows = [("Connexion Proxmox", conn), ("Règle", rule.name), ("Sujet", ev.subject), *_measure(rule, ev.value), ("Depuis", _when(ev.since)), ("Alerte déclenchée", _when(ev.fired_at or ev.since))]
    if ev.detail:
        rows.append(("Détail", ev.detail))
    link = f'<p><a href="{html.escape(cfg.kaji_url, quote=True)}/#/tasks">Ouvrir les alertes dans Kaji</a></p>' if cfg.kaji_url else ""
    return (f"<p><strong>{_html(text)}</strong></p><ul>" + "".join(f"<li>{k} : {_html(v)}</li>" for k, v in rows)
            + f"</ul>{link}<p>Ticket ouvert automatiquement par Kaji. Référence : {ref} (ne pas la retirer).</p>")


def on_alert(db: Session, rule: AlertRule, ev: AlertEvent, state: str, text: str, now: datetime) -> None:
    """Branchement d'`alerts.py`. N'envoie rien, ne valide pas la transaction : l'alerte et sa ligne d'envoi sont enregistrées ensemble."""
    if state == "resolved":
        _on_resolved(db, ev, text, now)
        return
    cfg = db.get(GlpiSettings, 1)
    if not rule.open_ticket or not configured(cfg):
        return
    db.flush()                                                   # donne son identifiant à une alerte neuve
    old = db.scalar(select(GlpiTicket).where(GlpiTicket.event_id == ev.id))
    if old is not None:                                          # une alerte ne se déclenche qu'une fois : reste d'une alerte supprimée dont SQLite a réutilisé l'identifiant
        db.delete(old)
        db.flush()
    conn = db.get(Connection, rule.conn_id)
    name = conn.name if conn else f"#{rule.conn_id}"
    ref = f"KAJI-{secrets.token_hex(6).upper()}"
    title = f"{_plain(text)} – {_plain(name)}"[:TITLE_MAX - len(ref) - 3]
    db.add(GlpiTicket(event_id=ev.id, rule_id=rule.id, conn_id=rule.conn_id, ref=ref, title=f"{title} [{ref}]", content=_content(cfg, rule, ev, name, text, ref), state="queued", next_at=now))


def _on_resolved(db: Session, ev: AlertEvent, text: str, now: datetime) -> None:
    row = db.scalar(select(GlpiTicket).where(GlpiTicket.event_id == ev.id)) if ev.id else None
    if row is None:
        return
    if row.state == "waiting":
        row.state, row.error = "skipped", CAPPED_OVER
    elif row.state in ("queued", "created"):
        row.followup = "queued"
        row.followup_content = (f"<p><strong>{_html(text)}</strong></p><p>Alerte résolue dans Kaji le {_when(ev.resolved_at or now)}. Le ticket reste ouvert : à fermer après vérification.</p>"
                                f"<p>Référence : {row.ref}-FIN</p>")
        if row.state == "created":
            row.attempts, row.next_at, row.error = 0, now, None


def forget(db: Session, rule_id: int) -> None:
    """La règle et son historique sont supprimés : leurs lignes d'envoi aussi (les tickets déjà ouverts restent dans GLPI)."""
    for row in db.scalars(select(GlpiTicket).where(GlpiTicket.rule_id == rule_id)):
        db.delete(row)


def rearm(db: Session, now: datetime) -> None:
    """Après un changement de réglages : on n'attend pas le prochain essai espacé, et un ticket abandonné est retenté si l'alerte dure encore."""
    firing = select(AlertEvent.id).where(AlertEvent.status == "firing")
    for row in db.scalars(select(GlpiTicket).where(or_(GlpiTicket.state == "queued", GlpiTicket.followup == "queued", (GlpiTicket.state == "failed") & GlpiTicket.event_id.in_(firing)))):
        if row.posted_at is None or _utc(row.next_at) - now > DELAYS[0]:       # un envoi peut-être en cours garde son délai
            row.next_at = now
        row.attempts = 0
        if row.state == "failed":
            row.state = "queued"


def drop_unsent(db: Session) -> None:
    """GLPI désactivé : ce qui n'est jamais parti ne partira pas plus tard, hors de propos. Un ticket peut-être créé garde sa ligne (retrouvé si GLPI est réactivé)."""
    for row in db.scalars(select(GlpiTicket).where(GlpiTicket.state.in_(("queued", "waiting")), GlpiTicket.posted_at.is_(None))):
        row.state, row.error, row.followup = "skipped", "tickets GLPI désactivés avant l'envoi", ""


def sent_last_hour(db: Session, now: datetime) -> int:
    return db.scalar(select(func.count()).select_from(GlpiTicket).where(GlpiTicket.posted_at > now - HOUR)) or 0


def stats(db: Session, now: datetime) -> dict:
    count = lambda *w: db.scalar(select(func.count()).select_from(GlpiTicket).where(*w)) or 0          # noqa: E731
    return {"sent_last_hour": sent_last_hour(db, now), "waiting": count(GlpiTicket.state == "waiting"), "queued": count(GlpiTicket.state == "queued"),
            "failed": count(GlpiTicket.state == "failed", GlpiTicket.created_at > now - timedelta(days=1))}


def view(row: GlpiTicket | None) -> dict | None:
    """Ce que l'alerte montre à tout utilisateur de Kaji."""
    if row is None:
        return None
    url = f"{row.base_url}/front/ticket.form.php?id={row.ticket_id}" if row.ticket_id and row.base_url else None
    return {"state": row.state, "id": row.ticket_id, "url": url, "error": row.error, "followup": row.followup or None,
            "next_at": _utc(row.next_at).isoformat() if row.state == "queued" and row.attempts else None}


def open_session(cfg: GlpiSettings) -> GlpiSession:
    key = get_settings().kaji_secret_key
    try:
        app_token = decrypt(key, cfg.app_token_enc) if cfg.app_token_enc else None
        user_token = decrypt(key, cfg.user_token_enc or "")
    except ValueError:
        raise GlpiError("jetons GLPI illisibles avec la clé actuelle : saisis-les à nouveau", sessionless=True) from None
    return GlpiSession(cfg.url, app_token, user_token, cfg.ca_pem)


def _audit(db: Session, row: GlpiTicket, action: str, status: str, detail: str) -> None:
    audit.record(db, username=ACTOR, connection_id=row.conn_id, action=action, target=row.ref, status=status, detail=detail[:200])


def _failed(db: Session, row: GlpiTicket, now: datetime, reason: str) -> None:
    """Note l'échec, espace le prochain essai ou abandonne."""
    row.attempts += 1
    row.error = reason[:200]
    over = row.attempts >= MAX_ATTEMPTS
    if not over:
        row.next_at = now + DELAYS[row.attempts - 1]
    elif row.state == "created":
        row.followup = "failed"
    else:
        row.state, row.followup = "failed", ""
    db.commit()
    if over or row.attempts == 1:                                # une ligne au premier échec, une à l'abandon
        _audit(db, row, "glpi-ticket", "error", f"{reason}{' ; abandon' if over else ''}")


async def _create(db: Session, cfg: GlpiSettings, session: GlpiSession, row: GlpiTicket, now: datetime) -> None:
    found = None
    if row.posted_at is not None:                                # déjà envoyé une fois : le ticket existe peut-être. Recherche dans TOUTES les entités (session à part)
        async with open_session(cfg) as everywhere:
            await everywhere.enter_entity(None)
            found = await everywhere.find_ticket(row.ref)
    if found is None:
        row.posted_at = row.posted_at or now
        row.next_at = now + DELAYS[0]                            # arrêt brutal pendant l'envoi : GLPI a le temps de finir avant qu'on cherche
        db.commit()
        fields = {"name": row.title, "content": row.content, "type": 1}            # 1 : incident
        if cfg.entity_id is not None:
            fields["entities_id"] = cfg.entity_id
        if cfg.category_id is not None:
            fields["itilcategories_id"] = cfg.category_id
        new = await session.add("Ticket", fields)
    row.ticket_id, row.base_url, row.state, row.attempts, row.next_at, row.error = found or new, cfg.url, "created", 0, now, None
    db.commit()
    _audit(db, row, "glpi-ticket", "started", f"ticket n° {row.ticket_id} {'retrouvé' if found else 'ouvert'}")


async def _follow_up(db: Session, cfg: GlpiSettings, session: GlpiSession, row: GlpiTicket, now: datetime) -> None:
    if row.base_url != cfg.url:
        row.followup, row.error = "failed", "l'adresse de GLPI a changé : résolution non notée dans l'ancien ticket"
        db.commit()
        return
    done = row.followup_posted_at is not None and await session.has_followup(row.ticket_id, f"{row.ref}-FIN")
    if not done:
        row.followup_posted_at = row.followup_posted_at or now
        row.next_at = now + DELAYS[0]
        db.commit()
        await session.add("ITILFollowup", {"itemtype": "Ticket", "items_id": row.ticket_id, "content": row.followup_content, "is_private": 0})
    row.followup, row.attempts, row.error = "done", 0, None
    db.commit()
    _audit(db, row, "glpi-followup", "started", f"résolution notée dans le ticket n° {row.ticket_id}")


def _apply_cap(db: Session, cfg: GlpiSettings, now: datetime) -> None:
    """Répartit les tickets jamais envoyés entre « à envoyer » et « en attente » selon la place restante ; signale le plafond une fois par passage où il vient d'être atteint."""
    room = max(0, cfg.max_per_hour - sent_last_hour(db, now))
    unsent = db.scalars(select(GlpiTicket).where(GlpiTicket.posted_at.is_(None), GlpiTicket.state.in_(("queued", "waiting"))).order_by(GlpiTicket.id)).all()
    over_ids = set(db.scalars(select(AlertEvent.id).where(AlertEvent.id.in_([r.event_id for r in unsent]), AlertEvent.status != "firing"))) if unsent else set()
    held = []
    for i, row in enumerate(unsent):
        if i < room:
            if row.state == "waiting":
                row.state, row.error, row.next_at = "queued", None, now
        elif row.event_id in over_ids:                           # déjà finie (tâche en échec, ou résolue avant son tour) : un ticket des heures plus tard n'aiderait personne
            row.state, row.error, row.followup = "skipped", CAPPED_OVER, ""
            held.append(row)
        elif row.state == "queued":
            row.state, row.error = "waiting", CAPPED
            held.append(row)
    db.commit()
    if held:
        audit.record(db, username=ACTOR, connection_id=held[0].conn_id, action="glpi-cap", target=f"{cfg.max_per_hour} par heure", status="error",
                     detail=f"plafond atteint : {len(held)} alerte(s) sans ticket pour l'instant")


def _due(db: Session, now: datetime) -> list[GlpiTicket]:
    return list(db.scalars(select(GlpiTicket).where(or_(GlpiTicket.state == "queued", (GlpiTicket.state == "created") & (GlpiTicket.followup == "queued")), GlpiTicket.next_at <= now)
                           .order_by(GlpiTicket.id).limit(PER_PASS)))


async def run_pass(db: Session, now: datetime | None = None) -> int:
    """Un passage : renvoie le nombre de lignes traitées. Une seule session GLPI (donc une seule tentative de connexion) pour toutes les lignes."""
    now = now or datetime.now(timezone.utc)
    cfg = db.get(GlpiSettings, 1)
    if not configured(cfg):
        return 0
    _apply_cap(db, cfg, now)
    rows = _due(db, now)
    if not rows:
        return 0
    start = time.monotonic()
    clock = lambda: now + timedelta(seconds=time.monotonic() - start)          # noqa: E731   un passage peut durer : les délais partent de l'heure réelle de chaque envoi
    try:
        async with open_session(cfg) as session:
            if cfg.entity_id is not None:
                await session.enter_entity(cfg.entity_id)
            for row in rows:
                try:
                    if row.state == "queued":
                        await _create(db, cfg, session, row, clock())
                    if row.followup == "queued":
                        await _follow_up(db, cfg, session, row, clock())
                except GlpiError as e:
                    _failed(db, row, clock(), str(e))
                    if not e.code:                               # réseau ou délai : inutile d'insister sur les autres lignes, elles restent à faire
                        break
    except GlpiError as e:                                       # pas de session, ou entité refusée : le même échec pour toutes
        for row in rows:
            _failed(db, row, clock(), str(e))
    return len(rows)


async def loop(session_factory, interval: float = 15.0) -> None:
    """Boucle d'envoi, indépendante de l'évaluation des alertes. Une erreur ne l'arrête jamais."""
    while True:
        try:
            with session_factory() as db:
                await run_pass(db)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("tickets GLPI : %s", type(e).__name__)     # le type seulement : pas de trace qui porterait un jeton
        await asyncio.sleep(interval)
