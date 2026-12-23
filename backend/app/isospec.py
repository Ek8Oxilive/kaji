"""Fichiers ISO, modèles et images à importer : téléchargement par URL et téléversement. Tout est validé, rien n'est transmis tel quel.

Le téléchargement par URL est fait **par le nœud Proxmox** : une URL peut donc sonder le réseau local du nœud (constaté en réel : le nœud
atteint sa propre API sur 127.0.0.1). Kaji refuse les adresses locales littérales, les identifiants dans l'URL et les noms `localhost` ;
un nom DNS qui pointe vers une adresse locale n'est pas détecté (limite documentée).
"""
import ipaddress
import re
import socket
from typing import Literal
from urllib.parse import urlsplit

Content = Literal["iso", "vztmpl", "import"]
FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+()\-]{0,200}")
EXTENSIONS: dict[str, tuple[str, ...]] = {
    "iso": (".iso", ".img"),
    "vztmpl": (".tar.gz", ".tar.xz", ".tar.zst", ".tar.bz2"),
    "import": (".qcow2", ".raw", ".vmdk", ".ova", ".ovf"),
}
ALGOS = {"md5": 32, "sha1": 40, "sha224": 56, "sha256": 64, "sha384": 96, "sha512": 128}
Algo = Literal["md5", "sha1", "sha224", "sha256", "sha384", "sha512"]
URL_CHARS = re.compile(r"[\x21-\x7e]{1,2000}")             # ASCII imprimable, sans espace ni saut de ligne
MAX_UPLOAD = 20 * 1024**3                                   # 20 Gio


def check_filename(name: str, content: str) -> str:
    if not isinstance(name, str) or not FILENAME.fullmatch(name) or ".." in name:
        raise ValueError("Nom de fichier invalide")
    if not name.lower().endswith(EXTENSIONS[content]):
        raise ValueError("Extension attendue : " + ", ".join(EXTENSIONS[content]))
    return name


def _literal_ip(h: str):
    """Adresse littérale, y compris les écritures abrégées que le système accepte (`127.1`, `2130706433`, `0x7f.0.0.1`,
    `0177.0.0.1`) : `ipaddress` seul les prend pour des noms et les laisserait passer. `None` si c'est un vrai nom."""
    try:
        return ipaddress.ip_address(h)
    except ValueError:
        pass
    if re.fullmatch(r"(0[xX][0-9a-fA-F]+|[0-9]+)(\.(0[xX][0-9a-fA-F]+|[0-9]+)){0,3}", h):
        try:
            return ipaddress.ip_address(socket.inet_ntoa(socket.inet_aton(h)))
        except (OSError, ValueError):
            raise ValueError("Adresse locale refusée") from None     # écriture numérique que le système lirait : refusée par prudence
    return None


def check_url(url: str) -> str:
    if not isinstance(url, str) or not URL_CHARS.fullmatch(url):
        raise ValueError("URL invalide")
    try:
        u = urlsplit(url)
        host, _ = u.hostname, u.port
    except ValueError:
        raise ValueError("URL invalide") from None
    if u.scheme not in ("http", "https") or not host:
        raise ValueError("Seules les URL http et https sont acceptées")
    if "@" in u.netloc:
        raise ValueError("Les identifiants dans l'URL ne sont pas acceptés")
    h = host.lower().rstrip(".")
    if h == "localhost" or h.endswith(".localhost"):
        raise ValueError("Adresse locale refusée")
    ip = _literal_ip(h)
    if ip is None:
        return url
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        raise ValueError("Adresse locale refusée")
    return url


def is_public_ip(ip) -> bool:
    """Vrai seulement pour une adresse routable sur Internet : refuse boucle locale, lien local, privées (10/8, 172.16/12, 192.168/16), CGNAT (100.64/10), ULA (fc00::/7), réservées, multicast.
    Une IPv6 « mappée » IPv4 (`::ffff:10.0.0.5`) est jugée sur son adresse IPv4."""
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is None and ip.version == 6:
        if ip.sixtofour is not None:                                                  # 2002:7f00:1:: (6to4) : jugée sur l'IPv4 qu'elle porte
            mapped = ip.sixtofour
        elif ip in ipaddress.ip_network("64:ff9b::/96"):                              # NAT64 : l'IPv4 est dans les 32 derniers bits
            mapped = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    ip = mapped or ip
    return ip.is_global and not (ip.is_multicast or ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_reserved)


def check_public_literal(url: str) -> str:
    """Pour un envoi fait PAR Kaji (webhook d'alerte) : en plus de `check_url`, une adresse littérale privée / CGNAT / ULA est refusée. Un nom n'est jugé qu'à l'envoi (résolution DNS, `alerts.send_webhook`)."""
    check_url(url)
    ip = _literal_ip((urlsplit(url).hostname or "").lower().rstrip("."))
    if ip is not None and not is_public_ip(ip):
        raise ValueError("Adresse privée ou locale refusée")
    return url


def check_checksum(algo: str | None, value: str | None) -> dict[str, str]:
    """Somme de contrôle facultative : l'algorithme et la valeur vont ensemble ; la longueur doit correspondre."""
    if algo is None and value is None:
        return {}
    if algo is None or value is None or algo not in ALGOS:
        raise ValueError("Somme de contrôle : algorithme et valeur sont obligatoires ensemble")
    if len(value) != ALGOS[algo] or not re.fullmatch(r"[0-9a-fA-F]+", value):
        raise ValueError(f"Somme de contrôle invalide pour {algo}")
    return {"checksum-algorithm": algo, "checksum": value.lower()}


def shape_metadata(raw) -> dict:
    r = raw if isinstance(raw, dict) else {}
    size = r.get("size")
    return {"filename": r["filename"][:255] if isinstance(r.get("filename"), str) else None,
            "mimetype": r["mimetype"][:100] if isinstance(r.get("mimetype"), str) else None,
            "size": size if isinstance(size, int) and not isinstance(size, bool) and size >= 0 else None}
