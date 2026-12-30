"""Exécution des actions planifiées (lot #411). `run_due` est testable sans horloge ni boucle ; `loop` n'est qu'un minuteur.

Garde-fous : action de la liste blanche seulement ; machines de `KAJI_PROTECTED_VMIDS` refusées (aussi à l'exécution) ; l'état de la machine est relu avant d'agir
(démarrer une machine déjà en marche, arrêter une machine arrêtée : ignoré, pas d'erreur) ; un créneau n'est JAMAIS rejoué ni rattrapé (la minute est mémorisée AVANT l'action) ;
une erreur d'une planification n'empêche pas les autres ; chaque exécution est auditée (utilisateur « planificateur »).
"""
import asyncio
import logging
import time
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, pveidentity
from .config import get_settings
from .models import ScheduledAction
from .routers.actions import UPID
from .routers.cluster import Factory, _px
from .schedulespec import ACTIONS, is_due, text_to_days

log = logging.getLogger("kaji.scheduler")
ACTOR = "planificateur"
POWER = {"start", "shutdown", "reboot", "stop"}
FOLLOW_SECONDS = 15.0          # durée maximale pendant laquelle on suit la tâche Proxmox lancée (au-delà : « demandée »)
FOLLOW_EVERY = 1.0


def _target(s: ScheduledAction) -> str:
    return f"{s.gtype}/{s.vmid}@{s.node}"


async def _follow(db: Session, factory: Factory, s: ScheduledAction, upid, what: str) -> tuple[str, str]:
    """Suit la tâche Proxmox lancée : `ok` seulement si elle se termine en `OK` (ou `WARNINGS`), `error` avec son état de sortie sinon ;
    encore en cours après `FOLLOW_SECONDS` : `ok` avec « demandée » (on ne bloque pas les autres planifications plus longtemps)."""
    if not isinstance(upid, str) or not UPID.fullmatch(upid):
        return "ok", f"{what} (tâche non suivie)"
    deadline = time.monotonic() + FOLLOW_SECONDS               # l'horloge, pas un compteur : une boucle ne peut pas rester bloquée
    while True:
        try:
            t = await _px(db, factory, s.conn_id, "get", f"/nodes/{s.node}/tasks/{upid}/status")
        except HTTPException:
            return "ok", f"{what} (tâche non suivie)"
        if isinstance(t, dict) and t.get("status") == "stopped":
            exit_status = str(t.get("exitstatus", ""))[:150]
            if exit_status == "OK" or exit_status.startswith("WARNINGS"):
                return "ok", what
            return "error", f"la tâche Proxmox a échoué : {exit_status or 'état inconnu'}"
        if time.monotonic() >= deadline:
            return "ok", f"{what} demandée (tâche encore en cours)"
        await asyncio.sleep(FOLLOW_EVERY)


async def _execute(db: Session, factory: Factory, s: ScheduledAction, now_utc: datetime, launched: list) -> tuple[str, str]:
    """`(statut, détail)` : ok, skipped, refused, error. La tâche Proxmox lancée est ajoutée à `launched`."""
    if s.action not in ACTIONS:
        return "refused", "action inconnue"
    if s.vmid in get_settings().protected_vmids:
        return "refused", "machine protégée"
    base = f"/nodes/{s.node}/{s.gtype}/{s.vmid}"
    try:
        if s.action == "snapshot":
            name = "kaji-" + now_utc.strftime("%Y%m%d-%H%M")
            upid = await _px(db, factory, s.conn_id, "post", f"{base}/snapshot", snapname=name)
            launched.append(upid)
            return await _follow(db, factory, s, upid, f"snapshot {name}")
        current = await _px(db, factory, s.conn_id, "get", f"{base}/status/current")
        running = isinstance(current, dict) and current.get("status") == "running"
        if s.action == "start" and running:
            return "skipped", "déjà en marche"
        if s.action != "start" and isinstance(current, dict) and current.get("status") == "stopped":
            return "skipped", "déjà arrêtée"
        if isinstance(current, dict) and str(current.get("template")) == "1":
            return "refused", "machine modèle"
        upid = await _px(db, factory, s.conn_id, "post", f"{base}/status/{s.action}")
        launched.append(upid)
        return await _follow(db, factory, s, upid, s.action)
    except HTTPException as e:
        return "error", str(e.detail)[:180]


async def run_due(db: Session, factory: Factory, now_utc: datetime | None = None) -> list[dict]:
    """Exécute les planifications dues à `now_utc` ; renvoie un résumé par planification exécutée."""
    now_utc = now_utc or datetime.now(timezone.utc)
    done: list[dict] = []
    for s in db.scalars(select(ScheduledAction).where(ScheduledAction.enabled.is_(True)).order_by(ScheduledAction.id)).all():
        try:
            due, key = is_due(text_to_days(s.days), s.time, s.timezone, now_utc, s.last_key)
        except Exception:                                       # fuseau illisible, ligne abîmée : ignorée, jamais fatale
            continue
        if not due:
            continue
        s.last_key = key                                        # mémorisé AVANT d'agir : un plantage ne rejoue pas l'action
        db.commit()
        with pveidentity.scope():                               # une portée par planification : jamais l'identité de la précédente
            launched: list = []
            status, detail = await _execute(db, factory, s, now_utc, launched)
            s.last_run_at, s.last_status, s.last_detail = now_utc, status, detail[:200]
            db.commit()
            audit.record(db, username=ACTOR, connection_id=s.conn_id, action=f"schedule-{s.action}", target=_target(s),
                         status="started" if status in ("ok", "skipped") else "error", detail=f"#{s.id} {status} : {detail}"[:200], upid=audit.task_upid(launched[0]) if launched else None)
        done.append({"id": s.id, "status": status, "detail": detail})
    return done


async def loop(factory: Factory, session_factory, interval: float = 20.0, alerts_every: float = 60.0) -> None:
    """Réveille le planificateur toutes les `interval` secondes (la minute est dédoublonnée par `last_key`) et évalue les alertes toutes les `alerts_every` secondes
    (lot #413). Une erreur de l'un n'empêche jamais l'autre ni la boucle."""
    from . import glpi
    tickets = asyncio.create_task(glpi.loop(session_factory))   # à part (#640) : un GLPI lent ne retarde ni les alertes ni les planifications
    try:
        await _ticks(factory, session_factory, interval, alerts_every)
    finally:
        tickets.cancel()


async def _ticks(factory: Factory, session_factory, interval: float, alerts_every: float) -> None:
    from . import alerts, healthreport, restoretest, selfupdate
    last_alerts = -alerts_every                                 # première évaluation tout de suite
    while True:
        try:
            with session_factory() as db:
                await run_due(db, factory)
        except asyncio.CancelledError:
            raise
        except Exception:                                       # jamais de plantage de la boucle
            log.exception("planificateur")
        try:
            with session_factory() as db:
                await healthreport.run_due(db, factory)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("rapport de santé")
        try:
            with session_factory() as db:
                await restoretest.run_due(db, factory)          # chaque essai tourne dans sa propre tâche
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("essais de restauration")
        try:
            with session_factory() as db:
                await selfupdate.run_due(db)                    # nouvelle version de Kaji sur GitHub (au plus toutes les 6 h)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("mise à jour de Kaji")
        if time.monotonic() - last_alerts >= alerts_every:
            last_alerts = time.monotonic()
            try:
                with session_factory() as db:
                    await alerts.evaluate(db, factory)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("alertes")
        await asyncio.sleep(interval)
