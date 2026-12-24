"""Test de restauration (#637) : restaurer une sauvegarde de VM dans une copie temporaire, l'isoler, la démarrer, la vérifier, l'arrêter, la supprimer. La preuve qu'une sauvegarde se relit.

Garanties, chacune vérifiée par un test : jamais `force`, toujours un identifiant libre ; la copie ne démarre qu'après RELECTURE prouvant qu'elle n'a plus aucune carte réseau ni
périphérique (`restoretestspec.not_isolated`) ; on n'arrête et on ne supprime qu'une machine dont l'identifiant est en base ET qui porte la marque aléatoire de CET essai, sinon elle est
laissée et signalée ; un seul essai à la fois par connexion ; pas pendant une maintenance. L'état est en base AVANT chaque écriture : après un redémarrage de Kaji l'essai est
« interrompu », la tâche Proxmox en cours est suivie par son UPID (jamais relancée), la copie n'est pas démarrée, puis elle est supprimée.
VM seulement : un conteneur partage le noyau de l'hôte, son isolement n'est pas aussi sûr. Hors requête HTTP, une `Session` et une fabrique de clients suffisent.
"""
import asyncio
import logging
from datetime import datetime, timezone

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, clusterupdate, maintenance, pveidentity, witness
from . import restoretestspec as spec
from .backupspec import shape_backups
from .config import get_settings
from .db import get_engine
from .maintenancespec import NOT_QUORATE, free_ram
from .models import Connection, RestoreTest, RestoreTestSchedule
from .proxmox import ProxmoxProtocolError
from .routers.actions import UPID
from .routers.cluster import FORBIDDEN_DETAIL, Factory, _px, shape_guests, shape_status
from .schedulespec import is_due, text_to_days

log = logging.getLogger("kaji.restoretest")
ACTOR = "test de restauration"

POLL = 2.0                      # secondes entre deux lectures
BLIND_SECONDS = 60              # copie en marche illisible pendant ce temps : l'essai échoue
LOST_SECONDS = 600              # Proxmox illisible pendant ce temps : la tâche est déclarée perdue
TASK_SECONDS = 12 * 3600        # durée maximale suivie pour une tâche
AGENT_SECONDS = 300             # délai laissé à l'agent invité pour répondre
CLEAN_SECONDS = 1800            # délai pour nettoyer (verrou, Proxmox injoignable) avant de signaler la copie
DELETE_TRIES = 3
ID_TRIES = 50
KEEP = 300                      # essais gardés par connexion

BUSY = "Un essai de restauration est déjà en cours sur ce cluster"
LEFTOVER = "Une copie d'un essai précédent est encore là : nettoie-la d'abord"
MAINTENANCE = "Un nœud est en maintenance sur ce cluster : aucun essai de restauration"
UPDATING = "Une mise à jour du cluster est en cours : aucun essai de restauration"
OFFLINE = "Le nœud est inconnu ou hors ligne"
CONTAINER = "Conteneur : seuls les essais de VM sont possibles (l'isolement d'un conteneur n'est pas aussi sûr)"
NO_BACKUP = "Aucune sauvegarde de cette machine"
BLIND = "Sauvegardes : lecture impossible (stockage injoignable ou droits insuffisants)"
ELSEWHERE = "Aucune sauvegarde de cette machine n'est lisible depuis ce nœud ; elle l'est depuis"
UNKNOWN_BACKUP = "Sauvegarde introuvable ou illisible depuis ce nœud"
NO_CONFIG = "La configuration contenue dans la sauvegarde est illisible"
BAD_STORAGE = "Stockage de destination absent, inactif ou refusant les disques de VM sur ce nœud"
NO_SPACE = "Pas assez de place sur le stockage de destination (10 % doivent rester libres)"
NO_RAM = "Pas assez de mémoire libre sur le nœud (10 % restent réservés)"
NO_ID = "Aucun identifiant libre et vierge trouvé"
RIGHTS_UNKNOWN = "Les droits du jeton n'ont pas pu être lus"
RIGHTS_MISSING = "Droits manquants pour cet essai"
UNEXPECTED_REPLY = "Réponse de Proxmox inattendue"
TRANSIENT = frozenset({BUSY, LEFTOVER, MAINTENANCE, UPDATING, NO_SPACE, NO_RAM, NO_ID, NOT_QUORATE})      # n'empêchent pas de PLANIFIER : tout est revérifié à l'heure dite

W_NEWER = "Une sauvegarde plus récente existe, illisible depuis ce nœud"
W_UNREADABLE = "Des stockages n'ont pas pu être lus : une sauvegarde plus récente existe peut-être"
W_EXCLUDED = "Disques absents de la sauvegarde (exclus) : la copie démarrera sans eux"
W_NO_AGENT = "Agent invité QEMU non activé : la preuve se limitera à « démarrée »"
W_AGENT_RIGHT = "Droit manquant pour interroger l'agent invité : la preuve se limitera à « démarrée »"

E_RESTORE = "Proxmox a refusé la restauration"
E_TASK = "La tâche Proxmox a échoué"
E_LOST = "Suivi de la tâche Proxmox impossible"
E_NOT_OURS = "La machine restaurée ne porte pas la marque de l'essai : Kaji n'y touche pas"
E_ISOLATE = "La copie n'a pas pu être isolée : elle n'a pas été démarrée"
E_RUNNING = "La copie était déjà en marche avant que Kaji la démarre"
E_HA = "La copie est gérée par la haute disponibilité : elle n'a pas été démarrée"
E_START = "Le démarrage de la copie a échoué"
E_DIED = "La copie ne tient pas en marche"
E_RESTARTED = "Kaji a redémarré pendant l'essai"
E_UNEXPECTED = "erreur inattendue (voir les journaux de Kaji)"

C_NOT_OURS = "La machine qui porte ce numéro n'a pas la marque de l'essai : non touchée, à vérifier dans Proxmox"
C_CHANGED = "La copie a été modifiée (nom, modèle ou disque ajouté) : non supprimée, à vérifier dans Proxmox"
C_PROTECTED = "Identifiant protégé par Kaji ou machine d'origine : non supprimée"
C_LOCKED = "La copie est restée verrouillée : non supprimée"
C_UNREACHABLE = "Proxmox n'a pas répondu ou a refusé : copie non supprimée"
C_FAILED = "La suppression de la copie a échoué"
NOTHING_TO_CLEAN = "Rien à nettoyer pour cet essai"
NOT_RUNNING = "Cet essai n'est pas en cours"

_tasks: dict[int, asyncio.Task] = {}
_starting: set[int] = set()
_launches: set[asyncio.Task] = set()


def _r(reason: str, what: str = "") -> dict:
    return {"reason": reason, "what": what}


# ---------- contrôles préalables (lecture seule) ----------

class _Rights:
    """Droits du jeton, lus une fois par chemin (`/access/permissions`)."""

    def __init__(self, px):
        self.px, self.cache, self.unknown = px, {}, False
        self.missing: dict[str, set[str]] = {}

    async def of(self, path: str, propagated: bool = False) -> set[str]:
        """Droits sur ce chemin ; `propagated` : seulement ceux qui valent aussi pour les chemins enfants."""
        if path not in self.cache:
            try:
                r = await self.px("get", "/access/permissions", path=path)
            except HTTPException:
                r = None
            if not isinstance(r, dict):
                self.unknown = True
                return set()
            held = r.get(path)
            self.cache[path] = held if isinstance(held, dict) else {}
        return {k for k, v in self.cache[path].items() if v == 1 or not propagated}

    async def need(self, path: str, privileges: set[str]) -> None:
        lacking = privileges - await self.of(path)
        if lacking:
            self.missing.setdefault(path, set()).update(lacking)


async def _backups(px, rights: _Rights, vmid: int, online: list[str]) -> tuple[list[dict], list[str]]:
    """`([{volid, storage, ctime, size, nodes}] de la plus récente à la plus ancienne, stockages illisibles)`. Proxmox MASQUE sans erreur les sauvegardes à un jeton sans droit."""
    places: dict[tuple, list[str]] = {}
    unreadable: set[str] = set()
    for node in online:
        try:
            listed = await px("get", f"/nodes/{node}/storage", content="backup")
        except HTTPException:
            unreadable.add(node)
            continue
        for s in listed if isinstance(listed, list) else []:
            name = s.get("storage") if isinstance(s, dict) else None
            if not isinstance(name, str) or not spec.STORAGE.fullmatch(name) or s.get("enabled") == 0:
                continue
            if s.get("active") == 0:
                unreadable.add(f"{name}@{node}")
                continue
            places.setdefault((name, None if s.get("shared") == 1 else node), []).append(node)
    if not {"Datastore.Audit", "Datastore.AllocateSpace"} & await rights.of("/storage", propagated=True):
        unreadable.add("/storage")                                   # la liste des stockages est elle aussi filtrée sans erreur : il peut en manquer
    rows = []
    for (storage, _), nodes in places.items():
        held = await rights.of(f"/storage/{storage}")
        if "Datastore.Allocate" not in held and not ("Datastore.AllocateSpace" in held and "VM.Backup" in await rights.of(f"/vms/{vmid}")):
            unreadable.add(storage)
            await rights.need(f"/storage/{storage}", {"Datastore.AllocateSpace"})
            await rights.need(f"/vms/{vmid}", {"VM.Backup"})
            continue
        for node in nodes:
            try:
                data = await px("get", f"/nodes/{node}/storage/{storage}/content", content="backup", vmid=vmid)
            except HTTPException:
                continue
            rows += [{"volid": b["volid"], "storage": storage, "ctime": b["ctime"] or 0, "size": b["size"], "nodes": nodes}
                     for b in shape_backups(data) if spec.parse_backup(b["volid"]) == (storage, vmid)]
            break
        else:
            unreadable.add(storage)
    return sorted(rows, key=lambda b: (-b["ctime"], b["volid"])), sorted(unreadable)


async def _free_id(px, node: str, storages: list[dict], source: int) -> int | None:
    """Un identifiant libre ET vierge : ni règle HA ou réplication restée en place (la HA démarrerait la copie), ni volume d'une ancienne machine (Proxmox le rattacherait à la
    copie, et il serait détruit avec elle), ni sauvegarde (un job « toutes les machines » en élaguerait). Un stockage illisible ici est rattrapé par le garde-fou du nettoyage."""
    ha, repl = await px("get", "/cluster/ha/resources"), await px("get", "/cluster/replication")
    if not isinstance(ha, list) or not isinstance(repl, list):
        raise HTTPException(502, UNEXPECTED_REPLY)
    taken = {str(r.get("sid", "")).partition(":")[2] for r in ha if isinstance(r, dict)} | {str(r.get("guest")) for r in repl if isinstance(r, dict)}
    taken |= {str(v) for v in get_settings().protected_vmids} | {str(source)}
    try:
        first = int(await px("get", "/cluster/nextid"))
    except (TypeError, ValueError):
        raise HTTPException(502, UNEXPECTED_REPLY) from None
    active = [s["storage"] for s in storages if isinstance(s, dict) and s.get("active") != 0 and s.get("enabled") != 0 and spec.STORAGE.fullmatch(str(s.get("storage")))]
    for vmid in range(first, first + ID_TRIES):
        if str(vmid) in taken:
            continue
        if vmid != first:
            try:
                await px("get", "/cluster/nextid", vmid=vmid)
            except HTTPException:
                continue
        for storage in active:
            try:
                found = await px("get", f"/nodes/{node}/storage/{storage}/content", vmid=vmid)
            except HTTPException:
                continue
            if any(isinstance(v, dict) and str(v.get("vmid")) == str(vmid) for v in (found if isinstance(found, list) else [])):      # ISO et modèles sont listés aussi
                break
        else:
            return vmid
    return None


def current(db: Session, conn_id: int) -> RestoreTest | None:
    return db.scalars(select(RestoreTest).where(RestoreTest.connection_id == conn_id, RestoreTest.status == "running")).first()


def leftovers(db: Session, conn_id: int) -> list[RestoreTest]:
    return list(db.scalars(select(RestoreTest).where(RestoreTest.connection_id == conn_id, RestoreTest.cleanup == "left").order_by(RestoreTest.id.desc())))


def _under_works(db: Session, conn_id: int) -> str | None:
    """Maintenance d'un nœud ou mise à jour du cluster ouverte : la raison de ne rien démarrer."""
    if maintenance.open_run(db, conn_id):
        return MAINTENANCE
    return UPDATING if clusterupdate.is_open(clusterupdate.latest(db, conn_id)) else None


async def build_plan(db: Session, factory: Factory, conn_id: int, *, vmid: int, node: str, storage: str, volid: str | None = None, hold: int = spec.HOLD_DEFAULT) -> dict:
    """Tout ce qui est vérifiable AVANT d'écrire, sans aucune écriture. `reasons` non vide : l'essai est refusé."""
    async def px(method, path, /, **kw):
        return await _px(db, factory, conn_id, method, path, **kw)

    rights = _Rights(px)
    reasons: list[dict] = []
    plan = {"dry_run": True, "source": {"vmid": vmid, "name": None}, "backup": None, "node": node, "storage": storage, "vmid": None, "hold_seconds": hold, "removed": [],
            "disk_bytes": None, "free_bytes": None, "memory_bytes": None, "free_memory": None, "agent": False, "reasons": reasons, "warnings": [], "missing": []}

    def done():
        plan["identity"], plan["identity_kind"] = pveidentity.current()
        plan["missing"] = [{"path": p, "privileges": sorted(v)} for p, v in sorted(rights.missing.items())]
        if rights.unknown:
            reasons.append(_r(RIGHTS_UNKNOWN))
        if plan["missing"]:
            reasons.append(_r(RIGHTS_MISSING, " ; ".join(f"{m['path']} : {', '.join(m['privileges'])}" for m in plan["missing"])[:290]))
        plan["blocked"] = reasons[0]["reason"] if reasons else None
        return plan

    if current(db, conn_id):
        reasons.append(_r(BUSY))
    if left := leftovers(db, conn_id):
        reasons.append(_r(LEFTOVER, ", ".join(f"#{r.vmid}" for r in left)))
    if closed := _under_works(db, conn_id):
        reasons.append(_r(closed))
    if node in witness.witness_nodes(db, conn_id):
        reasons.append(_r(witness.REFUSAL))
    try:
        state = shape_status(await px("get", "/cluster/status"))
        nodes = await px("get", "/nodes")
        resources = await px("get", "/cluster/resources", type="vm")
        if not isinstance(nodes, list) or not isinstance(resources, list):
            raise HTTPException(502, UNEXPECTED_REPLY)
        online = [n["name"] for n in state["nodes"] if n["online"] and n["name"]]
        if state["quorate"] is False:
            reasons.append(_r(NOT_QUORATE))
        source = next((g for g in shape_guests(resources) if g["vmid"] == vmid), None)
        plan["source"]["name"] = source and source["name"]
        if source and source["type"] == "lxc":
            reasons.append(_r(CONTAINER))
            return done()
        if node not in online:
            reasons.append(_r(OFFLINE, node))
            return done()

        rows, unreadable = await _backups(px, rights, vmid, online)
        here = [b for b in rows if node in b["nodes"]]
        chosen = next((b for b in here if volid in (None, b["volid"])), None)
        if chosen is None:
            if volid and not unreadable:
                reasons.append(_r(UNKNOWN_BACKUP))
            elif unreadable:
                reasons.append(_r(BLIND, ", ".join(unreadable)[:200]))
            elif rows:
                reasons.append(_r(ELSEWHERE, ", ".join(sorted({n for b in rows for n in b["nodes"]}))[:200]))
            else:
                reasons.append(_r(NO_BACKUP))
            return done()
        plan["backup"] = {k: chosen[k] for k in ("volid", "storage", "ctime", "size")}
        if volid is None and rows[0]["ctime"] > chosen["ctime"]:
            plan["warnings"].append(_r(W_NEWER, f"{rows[0]['storage']} ({', '.join(rows[0]['nodes'])})"))
        if unreadable:
            plan["warnings"].append(_r(W_UNREADABLE, ", ".join(unreadable)[:200]))

        storages = await px("get", f"/nodes/{node}/storage")
        storages = storages if isinstance(storages, list) else []
        dest = next((s for s in storages if isinstance(s, dict) and s.get("storage") == storage), None)
        if dest is None or dest.get("active") == 0 or dest.get("enabled") == 0 or "images" not in str(dest.get("content", "")).split(","):
            reasons.append(_r(BAD_STORAGE, storage))

        try:
            config = spec.parse_config(await px("get", f"/nodes/{node}/vzdump/extractconfig", volume=chosen["volid"]))
        except HTTPException as e:
            reasons.append(_r(NO_CONFIG, str(e.detail)[:200]))
            return done()
        if not config:
            reasons.append(_r(NO_CONFIG))
            return done()
        need = spec.assess(config)
        reasons += need["blockers"]
        plan.update(removed=need["removed"], agent=need["agent"], disk_bytes=need["disk_bytes"], memory_bytes=need["memory_bytes"])
        if need["excluded"]:
            plan["warnings"].append(_r(W_EXCLUDED, ", ".join(need["excluded"])))
        if dest is not None:
            free, total = dest.get("avail"), dest.get("total")
            usable = free - total * spec.RESERVE if isinstance(free, (int, float)) and isinstance(total, (int, float)) else 0
            plan["free_bytes"] = free if isinstance(free, (int, float)) else None
            if usable < need["disk_bytes"]:
                reasons.append(_r(NO_SPACE, storage))
        ram = free_ram([n for n in nodes if isinstance(n, dict)]).get(node, 0)
        plan["free_memory"] = max(0, int(ram))
        if not need["memory_bytes"] or ram < need["memory_bytes"]:
            reasons.append(_r(NO_RAM, node))

        plan["vmid"] = await _free_id(px, node, storages, vmid)
        if plan["vmid"] is None:
            reasons.append(_r(NO_ID))
            return done()
        removed = need["removed"]
        copy = {"VM.Allocate", "VM.Audit", "VM.Config.Options", "VM.Config.Network", "VM.Config.Disk", "VM.PowerMgmt"}
        if any(spec.DISK.fullmatch(k) for k in removed):
            copy |= {"VM.Config.CDROM"}
        if any(k.startswith(("usb", "hostpci")) for k in removed):
            copy |= {"VM.Config.HWType"}
        path = f"/vms/{plan['vmid']}"
        needs = {"/": {"Sys.Audit"}, f"/nodes/{node}": {"Sys.Audit"}, path: copy, f"/storage/{storage}": {"Datastore.AllocateSpace"}, **spec.mapping_paths(config)}
        for where, privileges in needs.items():
            await rights.need(where, privileges)
        if not need["agent"]:
            plan["warnings"].append(_r(W_NO_AGENT))
        elif not {"VM.Monitor", "VM.GuestAgent.Audit", "VM.GuestAgent.Unrestricted"} & await rights.of(path):
            plan["warnings"].append(_r(W_AGENT_RIGHT))
    except HTTPException as e:
        reasons.append(_r(str(e.detail)[:290]))
    return done()


# ---------- lancement, arrêt, nettoyage demandé ----------

def _audit(db: Session, run: RestoreTest, action: str, status: str = "started", detail: str | None = None, upid: str | None = None, username: str | None = None) -> None:
    target = f"qemu/{run.vmid}@{run.node}" if run.vmid else f"qemu/{run.source_vmid} (sauvegarde)"
    audit.record(db, username=username or run.created_by, connection_id=run.connection_id, action=f"restore-test-{action}", target=target, status=status, upid=upid,
                 detail=f"#{run.id} machine {run.source_vmid}" + (f" · {detail}" if detail else ""))


def _launch(run: RestoreTest, factory: Factory, *, resume: bool = False) -> None:
    _tasks[run.id] = asyncio.create_task(_execute(run.id, factory, resume))


async def wait(run_id: int) -> None:
    if task := _tasks.get(run_id):
        await asyncio.shield(task)


async def start(db: Session, factory: Factory, conn_id: int, username: str, *, vmid: int, node: str, storage: str, volid: str | None = None, hold: int = spec.HOLD_DEFAULT,
                schedule_id: int | None = None) -> RestoreTest:
    """Revérifie tout puis lance l'essai en tâche de fond. Un refus d'un essai PLANIFIÉ est gardé dans l'historique ; à la main, il est renvoyé (409)."""
    alone = conn_id not in _starting                             # aucune attente entre ce contrôle et l'ajout : un seul lancement passe
    if alone:
        _starting.add(conn_id)
    try:
        if alone:
            plan = await build_plan(db, factory, conn_id, vmid=vmid, node=node, storage=storage, volid=volid, hold=hold)
        else:
            plan = {"reasons": [_r(BUSY)], "source": {"name": None}, "backup": None}
        run = RestoreTest(connection_id=conn_id, schedule_id=schedule_id, source_vmid=vmid, source_name=(plan["source"]["name"] or None), node=node, storage=storage,
                          hold_seconds=hold, created_by=username, identity=plan.get("identity"))
        if plan["backup"]:
            run.volid, run.backup_time = plan["backup"]["volid"], plan["backup"]["ctime"]
        if plan["reasons"]:
            first = plan["reasons"][0]
            if schedule_id is None:
                raise HTTPException(409, first["reason"])
            run.status, run.outcome, run.step, run.error, run.error_what, run.error_step, run.finished_at = "refused", "refused", "done", first["reason"], first["what"][:300], "check", _utc()
            db.add(run)
            db.commit()
            _audit(db, run, "start", "error", f"{first['reason']} {first['what']}")
            return run
        run.vmid, run.marker, run.copy_name = plan["vmid"], spec.new_marker(), spec.copy_name(vmid)
        run.agent = "silent" if plan["agent"] else "absent"
        db.add(run)
        db.commit()
        _launch(run, factory)
    finally:
        if alone:
            _starting.discard(conn_id)
    _audit(db, run, "start", detail=f"{run.volid} -> #{run.vmid} sur {storage}")
    return run


def _utc() -> datetime:
    return datetime.now(timezone.utc)


def get_run(db: Session, conn_id: int, run_id: int) -> RestoreTest:
    run = db.get(RestoreTest, run_id)
    if run is None or run.connection_id != conn_id:
        raise HTTPException(404, "Essai introuvable")
    return run


def request_stop(db: Session, run: RestoreTest, username: str) -> RestoreTest:
    """Arrêt : l'essai s'arrête à l'étape suivante puis supprime la copie. Une restauration en cours n'est PAS annulée (elle laisserait une machine sans marque, que Kaji ne pourrait
    plus supprimer) : on attend sa fin."""
    if run.status != "running" or run.outcome:
        raise HTTPException(409, NOT_RUNNING)
    run.stop_requested = True
    db.commit()
    _audit(db, run, "cancel", username=username)
    return run


def clean_now(db: Session, factory: Factory, run: RestoreTest, username: str) -> RestoreTest:
    """Nettoyage demandé par un administrateur (copie restée, ou essai orphelin quand le planificateur est coupé). Mêmes vérifications que le nettoyage automatique."""
    if run.id in _tasks:
        raise HTTPException(409, BUSY)
    if run.cleanup not in ("left", "pending"):
        raise HTTPException(409, NOTHING_TO_CLEAN)
    if (other := current(db, run.connection_id)) and other.id != run.id or run.connection_id in _starting:
        raise HTTPException(409, BUSY)
    run.status, run.step, run.cleanup = "running", run.step if run.status == "running" else "delete", "pending"
    db.commit()
    _launch(run, factory, resume=True)
    _audit(db, run, "clean", username=username)
    return run


def dismiss(db: Session, run: RestoreTest, username: str) -> RestoreTest:
    """L'administrateur a vérifié la machine laissée : Kaji ne la signale plus et n'y touchera plus."""
    if run.cleanup != "left" or run.id in _tasks:
        raise HTTPException(409, NOTHING_TO_CLEAN)
    run.cleanup = "dismissed"
    db.commit()
    _audit(db, run, "dismiss", username=username, detail="copie laissée en place, plus signalée")
    return run


def shape(run: RestoreTest) -> dict:
    keys = ("id", "schedule_id", "source_vmid", "source_name", "volid", "backup_time", "node", "storage", "vmid", "copy_name", "hold_seconds", "status", "step", "error", "error_what",
            "error_step", "proof", "agent", "restore_seconds", "cleanup", "cleanup_detail", "stop_requested", "identity", "created_by")
    created, finished = _aware(run.created_at), _aware(run.finished_at)
    return {**{k: getattr(run, k) for k in keys}, "created_at": created.isoformat(), "finished_at": finished.isoformat() if finished else None,
            "duration": int((finished - created).total_seconds()) if finished else None, "outcome": run.outcome,
            "orphan": run.status == "running" and run.id not in _tasks}


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---------- exécution ----------

class _Stop(Exception):
    """Arrêt demandé."""


class _Fail(Exception):
    def __init__(self, reason: str, what: str = ""):
        super().__init__(reason)
        self.reason, self.what = reason, what


class _Test:
    """L'exécution d'UN essai. Chaque étape est écrite en base avant d'agir."""

    def __init__(self, db: Session, factory: Factory, run: RestoreTest):
        self.db, self.factory, self.run, self.loop = db, factory, run, asyncio.get_running_loop()

    async def px(self, method: str, path: str, /, **kw):
        return await _px(self.db, self.factory, self.run.connection_id, method, path, **kw)

    def step(self, name: str) -> None:
        self.db.refresh(self.run)
        if self.run.stop_requested and not self.run.outcome:
            raise _Stop
        self.run.step = name
        self.db.commit()

    def base(self, node: str | None = None) -> str:
        return f"/nodes/{node or self.run.node}/qemu/{self.run.vmid}"

    async def follow(self, node: str, upid) -> None:
        """Attend la fin d'une tâche Proxmox ; `_Fail` si elle échoue ou n'est plus suivie."""
        if not isinstance(upid, str) or not UPID.fullmatch(upid):
            raise _Fail(E_LOST)
        self.run.upid = upid
        self.db.commit()
        end, seen = self.loop.time() + TASK_SECONDS, self.loop.time()
        while True:
            try:
                st = await self.px("get", f"/nodes/{node}/tasks/{upid}/status")
                seen = self.loop.time()
            except HTTPException:
                st = None
            if isinstance(st, dict) and st.get("status") == "stopped":
                self.run.upid = None
                self.db.commit()
                result = str(st.get("exitstatus") or "")
                if result != "OK" and not result.startswith("WARNINGS"):
                    raise _Fail(E_TASK, audit.clean(result)[:200])
                return
            if self.loop.time() > end or self.loop.time() - seen > LOST_SECONDS:
                raise _Fail(E_LOST)
            await asyncio.sleep(POLL)

    # ----- déroulé -----

    async def restore(self) -> None:
        run, began = self.run, self.loop.time()
        config = spec.parse_config(await self.px("get", f"/nodes/{run.node}/vzdump/extractconfig", volume=run.volid))
        if blockers := spec.assess(config)["blockers"]:
            raise _Fail(**blockers[0])
        self.step("restore")
        run.cleanup = "pending"                                  # écrit AVANT l'appel : si Kaji meurt ici, la copie sera cherchée
        self.db.commit()
        params = spec.restore_params(vmid=run.vmid, volid=run.volid, storage=run.storage, name=run.copy_name, marker=run.marker, source=run.source_vmid,
                                     nets=[k for k in config if spec.NET.fullmatch(k)])
        try:
            upid = await self.px("post", f"/nodes/{run.node}/qemu", **params)
        except HTTPException as e:
            cause = e.__context__
            unsure = isinstance(cause, (httpx.TransportError, ProxmoxProtocolError)) or isinstance(cause, httpx.HTTPStatusError) and cause.response.status_code >= 595
            if not unsure:
                run.cleanup = "none"                             # refus net de Proxmox (identifiant pris, droit manquant…) : rien n'a été créé, et rien de ce numéro n'est à nous
            self.db.commit()
            _audit(self.db, run, "restore", "error", str(e.detail))
            raise _Fail(E_RESTORE, str(e.detail)[:290]) from None
        _audit(self.db, run, "restore", detail=run.volid, upid=upid if isinstance(upid, str) else None)
        await self.follow(run.node, upid)
        run.restore_seconds = int(self.loop.time() - began)
        self.db.commit()

    async def read_copy(self) -> tuple[dict, list]:
        config, pending = await self.px("get", f"{self.base()}/config", current=1), await self.px("get", f"{self.base()}/pending")
        return (config if isinstance(config, dict) else {}), pending

    async def isolate(self) -> None:
        run = self.run
        self.step("isolate")
        config, _ = await self.read_copy()
        if not spec.has_marker(config, run.marker):
            raise _Fail(E_NOT_OURS)
        if keys := spec.to_remove(config):
            try:
                await self.px("put", f"{self.base()}/config", delete=",".join(keys), **({"digest": config["digest"]} if isinstance(config.get("digest"), str) else {}))
            except HTTPException as e:
                _audit(self.db, run, "isolate", "error", str(e.detail))
                raise _Fail(E_ISOLATE, str(e.detail)[:290]) from None
        await self.prove()
        _audit(self.db, run, "isolate", detail=f"retiré : {', '.join(keys) or 'rien'} ; configuration relue, aucune carte réseau"[:300])

    async def prove(self, *, running: bool = False) -> None:
        """Relit la configuration : la moindre chose non prouvée arrête tout. Une fois en marche, un verrou (un job de sauvegarde passe) ne change rien à l'isolement."""
        config, pending = await self.read_copy()
        if running:
            config.pop("lock", None)
        if problems := spec.not_isolated(config, pending, self.run.vmid, self.run.storage, self.run.marker):
            what = " ; ".join(f"{p['reason']} ({p['what']})" if p["what"] else p["reason"] for p in problems)[:290]
            _audit(self.db, self.run, "isolate", "error", what)
            raise _Fail(E_ISOLATE, what)

    async def boot(self) -> None:
        run = self.run
        self.step("start")
        if closed := _under_works(self.db, run.connection_id):     # ouverte pendant la restauration
            raise _Fail(closed)
        ha = await self.px("get", "/cluster/ha/resources")
        if not isinstance(ha, list) or any(isinstance(r, dict) and r.get("sid") in (f"vm:{run.vmid}", str(run.vmid)) for r in ha):
            raise _Fail(E_HA)
        now = await self.px("get", f"{self.base()}/status/current")
        if not isinstance(now, dict) or now.get("status") != "stopped":
            raise _Fail(E_RUNNING)
        nodes = await self.px("get", "/nodes")
        config, _ = await self.read_copy()
        if free_ram([n for n in nodes if isinstance(n, dict)] if isinstance(nodes, list) else []).get(run.node, 0) < spec.memory_bytes(config):
            raise _Fail(NO_RAM, run.node)
        await self.prove()                                       # DERNIÈRE lecture avant de démarrer
        try:
            upid = await self.px("post", f"{self.base()}/status/start")
        except HTTPException as e:
            _audit(self.db, run, "boot", "error", str(e.detail))
            raise _Fail(E_START, str(e.detail)[:290]) from None
        _audit(self.db, run, "boot", detail="sans réseau", upid=upid if isinstance(upid, str) else None)
        try:
            await self.follow(run.node, upid)
        except _Fail as e:
            raise _Fail(E_START, e.what or e.reason) from None

    async def ping(self) -> str:
        try:
            await self.px("post", f"{self.base()}/agent/ping")
            return "answered"
        except HTTPException as e:
            return "denied" if e.detail == FORBIDDEN_DETAIL else "silent"

    async def verify(self) -> None:
        """« Démarrée » : en marche sans interruption pendant `hold_seconds`. « Le système répond » : l'agent invité a répondu en plus. L'isolement est relu à chaque passage."""
        run, began, seen = self.run, self.loop.time(), self.loop.time()
        self.step("verify")
        while True:
            self.step("verify")
            try:
                now = await self.px("get", f"{self.base()}/status/current")
                await self.prove(running=True)
                seen = self.loop.time()
            except HTTPException as e:
                if self.loop.time() - seen > BLIND_SECONDS:
                    raise _Fail(E_DIED, str(e.detail)[:290]) from None
                await asyncio.sleep(POLL)
                continue
            held = self.loop.time() - began
            state = now.get("status") if isinstance(now, dict) else None
            qmp = now.get("qmpstatus", "running") if isinstance(now, dict) else None
            if state != "running" or qmp != "running":
                raise _Fail(E_DIED, f"{state}/{qmp}, {int(held)} s")
            if run.agent == "silent":
                run.agent = await self.ping()
            if held >= run.hold_seconds and (run.agent != "silent" or held >= AGENT_SECONDS):
                break
            await asyncio.sleep(POLL)
        run.proof = "responds" if run.agent == "answered" else "started"
        self.db.commit()
        _audit(self.db, run, "verify", detail=f"preuve : {run.proof}, agent : {run.agent}, {int(held)} s en marche")

    # ----- nettoyage -----

    async def locate(self) -> tuple[str, dict] | None:
        """`(nœud, configuration)` de la machine qui porte l'identifiant de la copie, `None` si elle n'existe plus. Elle a pu être migrée (mise en maintenance d'un nœud)."""
        run = self.run
        try:
            return run.node, await self._config(run.node)
        except HTTPException as e:
            if "does not exist" not in str(e.detail):
                raise
        listed = await self.px("get", "/cluster/resources", type="vm")
        if not isinstance(listed, list):
            raise HTTPException(502, UNEXPECTED_REPLY)
        found = next((g for g in shape_guests([r for r in listed if isinstance(r, dict)]) if g["vmid"] == run.vmid), None)
        if found is None or found["type"] != "qemu":
            return None
        return found["node"], await self._config(found["node"])

    async def _config(self, node: str) -> dict:
        config = await self.px("get", f"{self.base(node)}/config", current=1)
        if not isinstance(config, dict):
            raise HTTPException(502, UNEXPECTED_REPLY)
        return config

    async def lost_task(self) -> str | None:
        """Kaji est mort entre l'appel de restauration et l'enregistrement de l'UPID : la tâche active de CETTE machine, si elle existe."""
        listed = await self.px("get", f"/nodes/{self.run.node}/tasks", source="active", vmid=self.run.vmid, typefilter="qmrestore")
        return next((t["upid"] for t in listed if isinstance(t, dict) and isinstance(t.get("upid"), str)), None) if isinstance(listed, list) else None

    async def clean(self) -> tuple[str, str | None]:
        """`(état du nettoyage, détail)`. Rien n'est arrêté ni supprimé sans : identifiant en base, marque exacte, nom inchangé, pas de disque rattaché. Relu à chaque tour."""
        run, tries, why = self.run, 0, C_UNREACHABLE
        try:
            if upid := run.upid or (await self.lost_task() if run.step == "restore" else None):
                await self.follow(run.node, upid)                # tâche lancée avant : suivie, jamais relancée
        except (HTTPException, _Fail):
            pass                                                 # son échec est attendu ; l'état réel est relu ci-dessous
        end = self.loop.time() + CLEAN_SECONDS
        while self.loop.time() < end:
            try:
                found = await self.locate()
                if found is None:
                    return "done", None
                node, config = found
                if run.vmid == run.source_vmid or run.vmid in get_settings().protected_vmids:
                    return "left", C_PROTECTED
                if config.get("lock"):
                    why = C_LOCKED
                    await asyncio.sleep(POLL)
                    continue
                if not spec.has_marker(config, run.marker):
                    return "left", C_NOT_OURS
                if config.get("name") != run.copy_name or str(config.get("template", 0)) == "1" or any(k.startswith("unused") for k in config):
                    return "left", C_CHANGED
                now = await self.px("get", f"{self.base(node)}/status/current")
                verb = "delete" if isinstance(now, dict) and now.get("status") == "stopped" else "stop"
                run.step = verb
                self.db.commit()
                if verb == "stop":
                    upid = await self.px("post", f"{self.base(node)}/status/stop")
                else:                                            # sans `purge` (jobs, HA, réplication intacts) ni `destroy-unreferenced-disks`
                    tries += 1
                    upid = await self.px("delete", self.base(node))
                _audit(self.db, run, verb, upid=upid if isinstance(upid, str) else None)
                await self.follow(node, upid)
            except (HTTPException, _Fail) as e:
                detail = str(e.detail) if isinstance(e, HTTPException) else f"{e.reason} {e.what}"
                why = C_FAILED if run.step == "delete" else C_UNREACHABLE
                _audit(self.db, run, run.step if run.step in ("stop", "delete") else "clean", "error", detail)
                if tries >= DELETE_TRIES:
                    return "left", why
            await asyncio.sleep(POLL)
        return "left", why


async def _execute(run_id: int, factory: Factory, resume: bool) -> None:
    """La tâche de fond : l'essai (sauf reprise), puis TOUJOURS le nettoyage, puis le résultat."""
    try:
        with Session(get_engine(), expire_on_commit=False) as db, pveidentity.scope():
            run = db.get(RestoreTest, run_id)
            test = _Test(db, factory, run)

            def decide(outcome: str, reason: str | None = None, what: str = "") -> None:
                if run.outcome is None:
                    run.outcome, run.error, run.error_what, run.error_step = outcome, reason, what[:300] or None, run.step if reason else None
                db.commit()

            if resume:
                decide("interrupted", E_RESTARTED)
            else:
                try:
                    await test.restore()
                    await test.isolate()
                    await test.boot()
                    await test.verify()
                    decide("ok")
                except _Stop:
                    decide("stopped")
                except _Fail as e:
                    decide("failed", e.reason, e.what)
                except HTTPException as e:
                    decide("failed", str(e.detail)[:300])
                except Exception:
                    log.exception("essai de restauration %s", run_id)
                    db.rollback()
                    decide("failed", E_UNEXPECTED)
            if run.cleanup == "pending":
                try:
                    run.cleanup, run.cleanup_detail = await test.clean()
                except Exception:
                    log.exception("nettoyage de l'essai de restauration %s", run_id)
                    db.rollback()
                    run.cleanup, run.cleanup_detail = "left", E_UNEXPECTED
            run.status, run.step, run.upid = run.outcome, "done", None
            run.finished_at = run.finished_at or _utc()
            db.commit()
            bad = run.status != "ok" or run.cleanup == "left"
            _audit(db, run, "end", "error" if bad else "started",
                   " · ".join(x for x in (run.status, run.error, run.error_what, f"copie : {run.cleanup}", run.cleanup_detail) if x)[:400])
            _trim(db, run.connection_id)
    finally:                                                     # arrêt de Kaji : la ligne reste « running », `recover` la reprendra
        _tasks.pop(run_id, None)


def _trim(db: Session, conn_id: int) -> None:
    old = db.scalars(select(RestoreTest).where(RestoreTest.connection_id == conn_id, RestoreTest.status != "running", RestoreTest.cleanup != "left")
                     .order_by(RestoreTest.id.desc()).offset(KEEP)).all()
    for row in old:
        db.delete(row)
    db.commit()


# ---------- tâches de fond (appelées par `scheduler.loop`, avec le jeton de service s'il existe, sinon le jeton partagé) ----------

def recover(db: Session, factory: Factory) -> list[int]:
    """Essais « en cours » sans tâche vivante : Kaji a redémarré. On ne reprend que le nettoyage."""
    done = []
    for run in db.scalars(select(RestoreTest).where(RestoreTest.status == "running")).all():
        if run.id not in _tasks and db.get(Connection, run.connection_id) is not None:
            _launch(run, factory, resume=True)
            done.append(run.id)
    return done


async def _scheduled(factory: Factory, schedule_id: int) -> None:
    try:
        with Session(get_engine(), expire_on_commit=False) as db, pveidentity.scope():
            s = db.get(RestoreTestSchedule, schedule_id)
            if s is not None:
                await start(db, factory, s.connection_id, ACTOR, vmid=s.vmid, node=s.node, storage=s.storage, hold=s.hold_seconds, schedule_id=s.id)
    except Exception:
        log.exception("essai de restauration planifié %s", schedule_id)


async def run_due(db: Session, factory: Factory, now: datetime | None = None) -> list[int]:
    """Reprend les essais interrompus puis lance ceux qui sont dus, chacun dans sa tâche (le planificateur n'attend jamais une restauration)."""
    now = now or _utc()
    recover(db, factory)
    due = []
    for s in db.scalars(select(RestoreTestSchedule).where(RestoreTestSchedule.enabled.is_(True)).order_by(RestoreTestSchedule.id)).all():
        try:
            yes, key = is_due(text_to_days(s.days), s.time, s.timezone, now, s.last_key)
        except Exception:                                        # ligne abîmée : ignorée, jamais fatale
            continue
        if not yes or db.get(Connection, s.connection_id) is None:
            continue
        s.last_key = key                                         # mémorisé AVANT : un plantage ne relance pas l'essai
        db.commit()
        task = asyncio.create_task(_scheduled(factory, s.id))
        _launches.add(task)
        task.add_done_callback(_launches.discard)
        due.append(s.id)
    return due
