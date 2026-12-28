"""Rôles des utilisateurs de Kaji (lot #409) : qui a le droit de faire quoi, décidé par le SERVEUR sur chaque requête (jamais par l'interface).

- `admin` : tout, y compris gérer les utilisateurs de Kaji.
- `operator` : lire, démarrer / arrêter / redémarrer / suspendre / reprendre / réinitialiser une machine, créer un snapshot. Rien d'autre (ni console, ni
  migration, ni suppression, ni réglage, ni restauration d'un snapshot, ni droits).
- `viewer` : lecture seule.

Tout ce qui n'est pas explicitement permis à un rôle est refusé : une route ajoutée plus tard est réservée aux administrateurs tant qu'on ne la déclare pas ici.
Un rôle inconnu (base abîmée) est traité comme `viewer`. Le compte de Kaji auprès de Proxmox (le jeton) est le même pour tous : les rôles protègent l'accès à Kaji.
"""
import re

ROLES = ("admin", "operator", "viewer")
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_G = r"/api/connections/\d+/guests/[A-Za-z0-9\-]+"
OPERATOR_POST = (
    re.compile(rf"^{_G}/(qemu|lxc)/\d+/(start|stop|shutdown|reboot)$"),
    re.compile(rf"^{_G}/qemu/\d+/(reset|suspend|resume|hibernate)$"),
    re.compile(rf"^{_G}/(qemu|lxc)/\d+/snapshots$"),
)
ADMIN_ONLY_PREFIXES = ("/api/kaji-users", "/api/auth-settings", "/api/audit", "/api/monitoring", "/api/glpi", "/api/kaji-update")      # comptes de Kaji ; réglages du SSO et de l'annuaire (même la LECTURE : adresse de l'annuaire, DN du compte de lecture) ; journal d'audit (revue J3, décision du propriétaire 2026-11-17 : qui a fait quoi, adresses, noms de machines) ; jetons de supervision (#639) ; réglages GLPI (#640) ; mise à jour de Kaji
ADMIN_ONLY_PATTERNS = (re.compile(r"^/api/connections/\d+/notifications/targets(/.*)?$"), re.compile(r"^/api/connections/\d+/health-report(/.*)?$"),      # détail d'une cible de notification : l'adresse d'un webhook (Slack, Teams, Gotify…) contient souvent un secret (revue #449)
                       re.compile(r"^/api/connections/\d+/addresses(/.*)?$"))      # adresses des nœuds et de secours : jamais aux autres rôles (comme l'hôte de la connexion, pentest #450, F7)
ADMIN_ONLY_PREFIX = ADMIN_ONLY_PREFIXES[0]
SELF_SERVICE_PREFIXES = ("/api/auth/", "/api/me/", "/api/dashboards")  # déconnexion, changement de son propre mot de passe, SON jeton Proxmox personnel, SES tableaux de bord : tout rôle


def normalize(role) -> str:
    return role if role in ROLES else "viewer"


def allowed(role, method: str, path: str, *, websocket: bool = False) -> bool:
    role = normalize(role)
    if any(path == p or path.startswith(p + "/") for p in ADMIN_ONLY_PREFIXES) or any(rx.fullmatch(path) for rx in ADMIN_ONLY_PATTERNS):
        return role == "admin"
    if path.startswith(SELF_SERVICE_PREFIXES):
        return True
    if role == "admin":
        return True
    if websocket:                                         # consoles : accès complet à la machine
        return False
    if method.upper() in SAFE_METHODS:
        return True
    return role == "operator" and method.upper() == "POST" and any(rx.fullmatch(path) for rx in OPERATOR_POST)
