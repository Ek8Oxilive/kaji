"""Mise à jour d'un nœud : qui a le droit de la lancer, quelles machines l'empêchent, redémarrage conseillé. Logique pure, sans réseau."""
import re

from .adminsession import AdminSession

ROOT = "root@pam"                       # seul compte pour lequel Proxmox honore `termproxy cmd=upgrade` (les jetons reçoivent un `login:`)
_KERNEL = re.compile(r"(?:proxmox|pve)-kernel-(\d+)\.(\d+)\.(\d+)-(\d+)-pve(?:-signed)?")
_RUNNING = re.compile(r"(\d+)\.(\d+)\.(\d+)-(\d+)-pve")


def is_root_session(s: AdminSession | None) -> bool:
    """Session administrateur ouverte par mot de passe avec `root@pam` (ni un jeton, ni un autre compte)."""
    return s is not None and s.kind == "ticket" and s.user == ROOT


def blockers(qemu, lxc) -> list[dict] | None:
    """Machines qui empêchent la mise à jour : toutes celles qui ne sont pas **arrêtées** (en marche, en pause, état inconnu).
    `qemu` et `lxc` : réponses de `/nodes/{node}/qemu` et `/lxc`. `None` si l'une est illisible : on ne conclut jamais « vide » sans preuve."""
    out = []
    for gtype, rows in (("qemu", qemu), ("lxc", lxc)):
        if not isinstance(rows, list):
            return None
        for r in rows:
            if not isinstance(r, dict):
                return None
            if r.get("template") in (1, "1", True):
                continue
            if r.get("status") == "stopped":
                continue
            try:
                vmid = int(r.get("vmid"))
            except (TypeError, ValueError):
                return None
            name, state = r.get("name"), r.get("status")
            out.append({"vmid": vmid, "type": gtype, "name": name[:120] if isinstance(name, str) else None,
                        "status": state[:30] if isinstance(state, str) else "unknown"})
    return sorted(out, key=lambda g: g["vmid"])


def reboot_advised(versions) -> bool | None:
    """Un noyau Proxmox installé est-il plus récent que le noyau en marche ? `None` : indéterminable (réponse de `/apt/versions` incomplète)."""
    rows = [r for r in versions if isinstance(r, dict)] if isinstance(versions, list) else []
    running = next((m for r in rows if isinstance(r.get("RunningKernel"), str) and (m := _RUNNING.fullmatch(r["RunningKernel"]))), None)
    installed = [tuple(map(int, m.groups())) for r in rows
                 if r.get("CurrentState") == "Installed" and isinstance(r.get("Package"), str) and (m := _KERNEL.fullmatch(r["Package"]))]
    if running is None or not installed:
        return None
    return max(installed) > tuple(map(int, running.groups()))
