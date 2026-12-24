"""Test de restauration (#637) : ce qu'une copie a le droit de contenir avant de démarrer, sa marque, et la lecture d'une configuration sauvegardée. Aucun réseau ici.

Règle : LISTE BLANCHE. Un réglage est gardé (sans effet hors de la copie), retiré (carte réseau, périphérique, CD/DVD) ou bloquant (seul root peut le retirer, ou Kaji
ne le connaît pas). Une copie ne démarre que si sa configuration RELUE ne contient plus que des réglages gardés, des disques à elle, et la marque de l'essai.
Vérifié dans les sources de Proxmox (qemu-server) : une carte réseau SANS bridge n'est pas isolée (accès NAT par l'hôte), donc toute carte est retirée ; `args`, `hookscript`,
`parallelN` et le matériel transmis sans correspondance ne se retirent qu'en root. Les messages sont des chaînes FIXES (traduites par `en-server.json`).
"""
import re
import secrets

from .backupspec import BACKUP_FILE
from .hardware import parse_size
from .vmspec import STORAGE

MARK = "kaji-restore-test"
MARKED = re.compile(rf"{MARK}:([0-9a-f]{{32}})")
RESERVE = 0.10                          # part du stockage de destination qui doit rester libre
HOLD_MIN, HOLD_DEFAULT, HOLD_MAX = 30, 120, 1800
MAX_SCHEDULES = 100

_SID = STORAGE.pattern.removeprefix("^").removesuffix("$")
_VZDUMP = re.compile(rf"({_SID}):backup/({BACKUP_FILE.pattern.removeprefix('^').removesuffix('$')})")
_PBS = re.compile(rf"({_SID}):backup/vm/([0-9]{{3,9}})/[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T[0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}Z")

DISK = re.compile(r"(?:(?:ide|sata|scsi|virtio)\d+|efidisk0|tpmstate0)")
NET = re.compile(r"net\d+")
_HARMLESS = re.compile(r"ipconfig\d+|numa\d+")
HARMLESS = frozenset("""acpi agent allow-ksm arch audio0 autostart balloon bios boot bootdisk cicustom cipassword citype ciupgrade ciuser cores cpu cpulimit cpuunits affinity description
digest freeze hotplug keyboard kvm localtime machine memory meta migrate_downtime migrate_speed name nameserver numa ostype protection reboot rng0 scsihw searchdomain shares smbios1 smp
sockets spice_enhancements sshkeys startdate startup tablet tags tdf vcpus vga vmgenid watchdog""".split())

B_TEMPLATE = "la sauvegarde est celle d'un modèle : un modèle ne démarre pas"
B_ROOT = "réglages que seul root peut retirer, la copie ne peut pas être isolée"
B_RAW = "matériel de l'hôte transmis à la machine, que seul root peut retirer"
B_UNKNOWN = "réglages que Kaji ne sait pas isoler"
B_SIZE = "taille de disque inconnue dans la sauvegarde"
B_FOREIGN = "disques qui n'appartiennent pas à la copie"
B_UNUSED = "disque d'une ancienne machine portant ce numéro rattaché à la copie"
B_NO_DISK = "aucun disque dans la sauvegarde"
B_NET = "carte réseau encore présente"
B_HARDWARE = "périphérique ou lecteur encore présent"
B_ONBOOT = "démarrage automatique encore actif"
B_MARK = "la marque de cet essai est absente ou différente"
B_PENDING = "changements encore en attente"


def new_marker() -> str:
    return secrets.token_hex(16)


def description(marker: str, source: int) -> str:
    """Description posée sur la copie dès la restauration : la marque (en première ligne) et une explication pour qui la voit dans Proxmox."""
    return f"{MARK}:{marker}\nCopie temporaire de la machine {source}, creee par Kaji pour tester sa sauvegarde. Kaji la supprime a la fin de l'essai."


def has_marker(config, marker: str) -> bool:
    """La marque EXACTE, en première ligne de la description, et une seule."""
    text = config.get("description") if isinstance(config, dict) else None
    return isinstance(text, str) and bool(marker) and MARKED.findall(text) == [marker] and text.splitlines()[0].strip() == f"{MARK}:{marker}"


def parse_backup(volid: str) -> tuple[str, int] | None:
    """`(stockage, identifiant de la machine)` d'une sauvegarde de VM (fichier vzdump ou Proxmox Backup Server) ; `None` pour tout le reste."""
    if m := _VZDUMP.fullmatch(volid):
        return (m[1], int(m[4])) if m[3] == "qemu" else None
    if m := _PBS.fullmatch(volid):
        return m[1], int(m[2])
    return None


def parse_config(text) -> dict[str, str]:
    """Configuration sauvegardée (texte de `vzdump/extractconfig`) : la section principale seulement, sans commentaire."""
    out: dict[str, str] = {}
    for line in str(text or "").splitlines():
        if line.startswith("["):
            break
        key, sep, value = line.partition(":")
        if sep and not line.startswith("#"):
            out[key.strip()] = value.strip()
    return out


def _options(value) -> dict[str, str]:
    return dict(p.partition("=")[::2] for p in str(value).split(",") if "=" in p)


def _volume(value) -> str:
    first = str(value).split(",")[0]
    return first.removeprefix("file=")


def is_cdrom(value) -> bool:
    return _options(value).get("media") == "cdrom" or _volume(value) in ("cdrom", "none")


def _cloudinit(value) -> bool:
    return "cloudinit" in _volume(value)


def excluded(value) -> bool:
    """Disque que la sauvegarde ne contient pas (`backup=0`)."""
    return _options(value).get("backup") in ("0", "no", "off", "false")


def classify(key: str, value) -> str | None:
    """`keep`, `remove`, ou la raison (texte fixe) pour laquelle la copie ne peut pas être isolée."""
    v = str(value)
    if key == "template":
        return B_TEMPLATE if v == "1" else "keep"
    if DISK.fullmatch(key):
        return "remove" if is_cdrom(v) and not _cloudinit(v) and _volume(v) != "none" else "keep"
    if key in HARMLESS or _HARMLESS.fullmatch(key):
        return "keep"
    if NET.fullmatch(key):
        return "remove"
    if key == "onboot":
        return "keep" if v == "0" else "remove"
    if re.fullmatch(r"unused\d+", key):
        return B_UNUSED
    if re.fullmatch(r"serial\d+", key):
        return "keep" if v == "socket" else B_RAW
    if re.fullmatch(r"(?:usb|hostpci)\d+", key):
        opts = _options(v)
        spice = v.split(",")[0] in ("spice", "host=spice")
        return "remove" if spice or ("mapping" in opts and "romfile" not in opts) else B_RAW
    if re.fullmatch(r"virtiofs\d+", key):
        return "remove"
    if key in ("args", "hookscript", "ivshmem") or re.fullmatch(r"parallel\d+", key):
        return B_ROOT
    return B_UNKNOWN


def mapping_paths(config: dict) -> dict[str, set[str]]:
    """Droits `Mapping.Use` à avoir pour restaurer puis retirer les périphériques transmis par correspondance."""
    out: dict[str, set[str]] = {}
    for key, value in config.items():
        kind = "usb" if key.startswith("usb") else "pci" if key.startswith("hostpci") else "dir" if key.startswith("virtiofs") else None
        if kind is None or classify(key, value) != "remove":
            continue
        name = _options(value).get("dirid", str(value).split(",")[0]) if kind == "dir" else _options(value).get("mapping", "")
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_\-]{0,63}", name):
            out[f"/mapping/{kind}/{name}"] = {"Mapping.Use"}
    return out


def _group(pairs) -> list[dict]:
    """`[(raison, clé)]` → `[{reason, what}]`, une entrée par raison."""
    out: dict[str, list[str]] = {}
    for reason, key in pairs:
        out.setdefault(reason, []).append(key)
    return [{"reason": r, "what": ", ".join(sorted(k for k in keys if k))[:200]} for r, keys in out.items()]


def memory_bytes(config: dict) -> int:
    raw = str(config.get("memory", "512"))
    m = re.fullmatch(r"(?:current=)?(\d{1,8})", raw.split(",")[0])
    return int(m[1]) * 1024 * 1024 if m else 0


def agent_enabled(config: dict) -> bool:
    raw = str(config.get("agent", "0"))
    return (_options(raw).get("enabled") or raw.split(",")[0]) in ("1", "yes", "on", "true")


def assess(config: dict) -> dict:
    """Ce que dit la configuration sauvegardée : `{blockers, removed, excluded, disk_bytes, memory_bytes, agent}`."""
    kinds = {k: classify(k, v) for k, v in config.items()}
    pairs = [(r, k) for k, r in kinds.items() if r not in ("keep", "remove")]
    disks = {k: v for k, v in config.items() if DISK.fullmatch(k) and not is_cdrom(v)}
    kept = {k: v for k, v in disks.items() if not excluded(v)}
    total = 0
    for key, value in kept.items():
        size = parse_size(_options(value).get("size"))
        if size is None:
            pairs.append((B_SIZE, key))
        total += size or 0
    if not any(k not in ("efidisk0", "tpmstate0") for k in kept):
        pairs.append((B_NO_DISK, ""))
    return {"blockers": _group(pairs), "removed": sorted(k for k, r in kinds.items() if r == "remove"), "excluded": sorted(set(disks) - set(kept)),
            "disk_bytes": total, "memory_bytes": memory_bytes(config), "agent": agent_enabled(config)}


def restore_params(*, vmid: int, volid: str, storage: str, name: str, marker: str, source: int, nets: list[str]) -> dict:
    """Paramètres de la restauration. Jamais `force`, `start` ni `live-restore`. La marque et `onboot=0` sont posés PAR la restauration, et chaque carte réseau est remplacée
    d'emblée par une carte sans bridge, câble débranché : la copie n'a pas une seconde les cartes d'origine."""
    params = {"vmid": vmid, "archive": volid, "storage": storage, "unique": 1, "onboot": 0, "protection": 0, "name": name, "description": description(marker, source)}
    return {**params, **{n: "virtio,link_down=1" for n in nets if NET.fullmatch(n)}}


def to_remove(config: dict) -> list[str]:
    return sorted(k for k, v in config.items() if classify(k, v) == "remove")


def owned(volume: str, vmid: int, storage: str) -> bool:
    return re.fullmatch(rf"{re.escape(storage)}:(?:{vmid}/)?vm-{vmid}-[A-Za-z0-9_.\-]+", volume) is not None


def not_isolated(config, pending, vmid: int, storage: str, marker: str) -> list[dict]:
    """Preuve par relecture : liste VIDE seulement si la copie peut démarrer sans rien toucher d'autre. `config` : configuration courante ; `pending` : `/pending`."""
    if not isinstance(config, dict) or not isinstance(pending, list):
        return [{"reason": B_MARK, "what": ""}]
    pairs: list[tuple[str, str]] = [] if has_marker(config, marker) else [(B_MARK, "")]
    for key, value in config.items():
        verdict = classify(key, value)
        if verdict == "remove":
            verdict = B_NET if NET.fullmatch(key) else B_ONBOOT if key == "onboot" else B_HARDWARE
        elif verdict == "keep" and DISK.fullmatch(key) and _volume(value) != "none" and not owned(_volume(value), vmid, storage):
            verdict = B_FOREIGN
        if verdict != "keep":
            pairs.append((verdict, key))
    for p in pending:
        if not isinstance(p, dict) or "pending" in p or p.get("delete"):
            pairs.append((B_PENDING, str(p.get("key", "?")) if isinstance(p, dict) else "?"))
    return _group(pairs)


def copy_name(source: int) -> str:
    return f"kaji-essai-{source}"
