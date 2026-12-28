"""Mode maintenance : ce qui peut partir d'un nœud, vers où, et pourquoi le reste ne bouge pas. Aucun réseau ici.

Les messages sont des chaînes FIXES (traduites à l'affichage par `en-server.json`). Dans le doute, une machine ne bouge pas : on la liste avec sa raison plutôt que de forcer.
"""
import re

RESERVE = 0.10                      # part de la RAM de chaque nœud d'accueil laissée libre
MODEL = "modèle : reste sur place"
PROTECTED = "machine protégée par Kaji (celle qui héberge Kaji par exemple) : à migrer à part"
LOCKED = "machine verrouillée (sauvegarde, migration ou autre opération en cours)"
UNREADABLE = "vérifications préalables de Proxmox indisponibles : Kaji ne migre pas à l'aveugle"
PASSTHROUGH = "périphérique physique transmis à la machine (passthrough)"
BIND_MOUNT = "dossier de l'hôte monté dans le conteneur"
CDROM = "CD/DVD local monté : éjecte-le"
LOCAL_DISK = "disque local : coche « Copier aussi les disques locaux »"
NO_NODE = "aucun autre nœud ne peut l'accueillir (stockage, HA, droits ou nœud témoin)"
NO_NODE_WHY = "aucun autre nœud ne peut l'accueillir"      # suivi des refus de Proxmox, nœud par nœud
NO_STORAGE = "stockage local absent ou trop plein sur les autres nœuds"
NO_RAM = "pas assez de mémoire libre sur les autres nœuds"

PROTECTED_RULE = "règle d'affinité HA qui contient une machine protégée par Kaji : il ne la modifie pas"

WARN_RULES_OFF = "Des règles d'affinité HA seront désactivées le temps de la maintenance, puis réactivées après le retour des machines. Pendant ce temps, la HA peut placer leurs machines sur n'importe quel nœud en cas de panne"
WARN_RULES_RESTRICT = "Des règles d'affinité HA seront assouplies le temps de la maintenance (tous les nœuds sauf le témoin, sans priorité), puis remises telles quelles après le retour des machines"

NOT_QUORATE = "Le cluster n'a pas le quorum : aucune migration possible"
NO_TARGET = "Aucun autre nœud en ligne ne peut accueillir de machines"
BAD_TARGET = "Nœud de destination invalide : il doit être en ligne, différent et ne pas être un témoin"

WARN_STAYS = "Certaines machines resteront sur le nœud : ne le redémarre pas sans les avoir traitées"
WARN_DOWNTIME = "Les conteneurs en marche sont arrêtés puis redémarrés sur la destination (coupure de service)"
WARN_QUORUM = "Si ce nœud s'arrête, le cluster risque de perdre le quorum (sauf QDevice) : vérifie avant de l'éteindre"
WARN_HA = "Des machines sont gérées par la HA : elle peut les replacer pendant la maintenance"


def volume_storage(volid) -> str | None:
    """`local-lvm` pour `local-lvm:vm-100-disk-0` ; `None` pour un chemin ou une valeur qui n'est pas un volume."""
    head, sep, _ = str(volid).partition(":")
    return head if sep and not head.startswith("/") else None


_SIZE = {"K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40}


def lxc_volumes(config: dict) -> list[dict]:
    """Volumes d'un conteneur (`rootfs`, `mpN`) : `{storage, size}` ; les dossiers de l'hôte ne sont pas des volumes."""
    out = []
    for key, value in config.items():
        if key != "rootfs" and not re.fullmatch(r"mp\d+", key):
            continue
        first, *opts = str(value).split(",")
        storage = volume_storage(first.removeprefix("volume="))
        if storage is None:
            continue
        size = next((o[5:] for o in opts if o.startswith("size=")), "")
        m = re.fullmatch(r"(\d+(?:\.\d+)?)([KMGT]?)", size)
        out.append({"storage": storage, "size": int(float(m[1]) * _SIZE.get(m[2], 1)) if m else 0})
    return out


def free_ram(nodes: list[dict]) -> dict[str, float]:
    """RAM disponible par nœud, réserve déduite (`/nodes`)."""
    return {n["node"]: (n.get("maxmem") or 0) * (1 - RESERVE) - (n.get("mem") or 0) for n in nodes if n.get("node")}


def storage_state(resources: list[dict]) -> dict[tuple[str, str], dict]:
    """`(nœud, stockage)` → `{shared, free}` pour les stockages DISPONIBLES (`/cluster/resources`, type storage)."""
    return {(r["node"], r["storage"]): {"shared": bool(r.get("shared")), "free": (r.get("maxdisk") or 0) - (r.get("disk") or 0)}
            for r in resources if r.get("type") == "storage" and r.get("status") == "available" and r.get("node") and r.get("storage")}


def local_needs(volumes: list[dict], source: str, storages: dict) -> dict[str, int]:
    """Place nécessaire sur chaque stockage NON partagé. Un stockage inconnu est traité comme local."""
    needs: dict[str, int] = {}
    for v in volumes:
        name = v["storage"]
        if not storages.get((source, name), {}).get("shared"):
            needs[name] = needs.get(name, 0) + int(v.get("size") or 0)
    return needs


def quorum_at_risk(total: int, online: int) -> bool:
    return online - 1 < total // 2 + 1


class Placement:
    """Répartit les machines sur les nœuds d'accueil en tenant le compte de la mémoire et de la place disque déjà promises."""

    def __init__(self, ram: dict[str, float], storages: dict):
        self.ram = dict(ram)
        self.disk = {k: v["free"] for k, v in storages.items()}

    def place(self, candidates: list[str], ram_needed: int, disks: dict[str, int]) -> tuple[str | None, str | None]:
        """`(nœud, None)` ou `(None, raison)`. Le nœud qui a le plus de mémoire libre l'emporte."""
        if not candidates:
            return None, NO_NODE
        fit = [n for n in candidates if all((n, s) in self.disk and self.disk[(n, s)] >= size for s, size in disks.items())]
        if not fit:
            return None, NO_STORAGE
        best = max(sorted(fit), key=lambda n: self.ram.get(n, 0))
        if ram_needed and self.ram.get(best, 0) < ram_needed:
            return None, NO_RAM
        self.ram[best] = self.ram.get(best, 0) - ram_needed
        for s, size in disks.items():
            self.disk[(best, s)] -= size
        return best, None


def no_node_reason(pre: dict, targets: list[str]) -> str:
    """Pourquoi aucune destination : les raisons de Proxmox pour chaque nœud visé, sinon le message général.

    Forme lue par `lib/migration.ts` (traduction) : « … — nœud : raison ; raison · nœud : raison ».
    """
    why = [f"{x['node']} : {' ; '.join(x['reasons'])}" for x in pre.get("not_allowed", []) if x["node"] in targets]
    return f"{NO_NODE_WHY} — {' · '.join(why)}" if why else NO_NODE


def machine_reason(kind: str, running: bool, pre: dict | None, with_local_disks: bool) -> str | None:
    """Ce qui interdit de migrer cette machine quel que soit le nœud. `pre` : vérifications préalables mises en forme (`shape_preflight`), `None` si illisibles."""
    if pre is None or (kind == "qemu" and not pre.get("preflight")):
        return UNREADABLE
    if pre.get("local_resources") or pre.get("devices"):
        return PASSTHROUGH
    if pre.get("bind_mounts"):
        return BIND_MOUNT
    if pre.get("local_cdroms"):
        return CDROM
    if kind == "qemu" and running and pre.get("local_disks") and not with_local_disks:
        return LOCAL_DISK
    return None
