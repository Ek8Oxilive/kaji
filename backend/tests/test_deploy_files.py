"""Fichiers de déploiement HTTPS (option `docker-compose.tls.yml`) : contrôles statiques, car aucun Docker n'est disponible pour les lancer en CI.

Ce qui peut casser en silence : le sous-réseau de confiance de nginx qui ne correspond plus à celui de Compose (le limiteur de connexions verrait alors une seule IP, ou
pire accorderait sa confiance à une plage trop large), une image non épinglée, le port de nginx publié en plus de celui de Caddy.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TLS = (ROOT / "docker-compose.tls.yml").read_text(encoding="utf-8")
BASE = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
REALIP = (ROOT / "deploy" / "realip.conf").read_text(encoding="utf-8")
CADDY = (ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8")
ENV = (ROOT / ".env.example").read_text(encoding="utf-8")


def test_nginx_trusts_exactly_the_compose_subnet():
    compose = re.findall(r"subnet:\s*([0-9./]+)", TLS)
    trusted = re.findall(r"set_real_ip_from\s+([0-9./]+);", REALIP)
    assert compose and trusted == compose and len(trusted) == 1
    assert re.fullmatch(r"172\.(1[6-9]|2[0-9]|3[01])\.\d+\.\d+/(2[4-9]|30)", trusted[0])         # un /24 privé, jamais une plage large ni 0.0.0.0/0


def test_real_ip_uses_the_forwarded_header_without_recursion():
    assert "real_ip_header X-Forwarded-For;" in REALIP and "real_ip_recursive off;" in REALIP
    assert "0.0.0.0" not in REALIP and "/0" not in REALIP


def test_the_proxy_image_is_pinned_to_a_version():
    images = re.findall(r"image:\s*(\S+)", TLS)
    assert images and all(re.search(r":\d+\.\d+", i) and "latest" not in i for i in images)


def test_caddy_terminates_tls_with_the_internal_authority_and_does_not_buffer():
    assert "tls internal" in CADDY and "reverse_proxy 172.29.77.10:80" in CADDY and "flush_interval -1" in CADDY and "admin off" in CADDY
    assert "{$KAJI_TLS_SITE}" in CADDY


def test_only_caddy_publishes_a_port_in_the_tls_override_and_nginx_stays_local_by_default():
    assert "web:" in TLS and re.search(r"ports:\s*\n\s*-\s*\"\$\{KAJI_TLS_BIND", TLS)
    web_block = TLS.split("\n  web:")[1].split("\n# ")[0]
    assert "ports:" not in web_block                                                           # nginx ne publie rien de plus
    assert '"${KAJI_BIND:-127.0.0.1}:${KAJI_PORT:-8080}:80"' in BASE                           # et son port reste local par défaut


def test_caddy_waits_for_nginx_and_mounts_the_config_read_only():
    assert re.search(r"depends_on:\s*\n\s*web:\s*\n\s*condition: service_healthy", TLS)
    assert "./deploy/Caddyfile:/etc/caddy/Caddyfile:ro" in TLS and "./deploy/realip.conf:/etc/nginx/conf.d/realip.conf:ro" in TLS


def test_caddy_has_a_default_sni_so_that_an_ip_address_works():
    """Constaté en réel (2026-11-13) : ouvert par une adresse IP, le navigateur n'envoie pas de SNI et Caddy (dans Docker) ne trouvait aucun certificat."""
    assert re.search(r"^\s*default_sni \{\$KAJI_TLS_SITE\}$", CADDY, re.M)
    assert re.search(r"^\s*KAJI_TLS_SITE: \$\{KAJI_TLS_SITE:-localhost\}", TLS, re.M)


def test_the_certificate_covers_the_address_and_a_dns_name():
    """Constaté en réel (2026-11-13) : `kaji.home` donnait ERR_SSL_PROTOCOL_ERROR car le certificat ne couvrait que l'adresse IP."""
    assert "{$KAJI_TLS_SITE}, {$KAJI_TLS_NAME} {" in CADDY
    assert re.search(r"^\s*KAJI_TLS_NAME: \$\{KAJI_TLS_NAME:-kaji\.localhost\}", TLS, re.M)
    assert "KAJI_TLS_NAME" in ENV
    default_site = re.search(r"KAJI_TLS_SITE:-([^}]+)\}", TLS).group(1)
    default_name = re.search(r"KAJI_TLS_NAME:-([^}]+)\}", TLS).group(1)
    assert default_site != default_name                                                         # deux adresses identiques : Caddy refuserait de démarrer


def test_https_is_on_443_and_port_80_is_published_for_the_redirect():
    """Demande d'Enzo (2026-11-13) : se connecter sans taper de port, et que http renvoie vers https (redirection automatique de Caddy sur le port 80)."""
    assert '"${KAJI_TLS_BIND:-0.0.0.0}:${KAJI_TLS_PORT:-443}:443"' in TLS
    assert '"${KAJI_TLS_BIND:-0.0.0.0}:${KAJI_HTTP_PORT:-80}:80"' in TLS
    assert ":8443" not in CADDY and "auto_https off" not in CADDY and "disable_redirects" not in CADDY


def test_env_example_documents_the_new_settings_and_keeps_the_safe_defaults():
    for name in ("KAJI_SETUP_TOKEN", "KAJI_TLS_SITE", "KAJI_TLS_PORT"):
        assert name in ENV
    assert re.search(r"^KAJI_COOKIE_SECURE=true$", ENV, re.M) and re.search(r"^KAJI_BIND=127\.0\.0\.1$", ENV, re.M)
    assert re.search(r"^KAJI_SETUP_TOKEN=$", ENV, re.M)                                        # vide par défaut : comportement inchangé


def test_caddy_reaches_nginx_by_a_fixed_ip_and_never_by_a_name_the_network_dns_could_answer():
    """Constaté le 2026-11-15 (deux fois) : pendant une reconstruction, `web:80` était résolu par le DNS du réseau en `web.lan`, un AUTRE serveur, et Caddy lui relayait en HTTP clair les mots de passe
    et les cookies de session. L'amont est maintenant une adresse IP fixe du sous-réseau de Kaji, portée par le conteneur `web`."""
    import ipaddress
    directives = "\n".join(line for line in CADDY.splitlines() if not line.strip().startswith("#"))              # les commentaires peuvent citer `web:80` pour expliquer le problème
    upstreams = re.findall(r"reverse_proxy\s+(\S+)", directives)
    assert len(upstreams) == 1 and "web:80" not in directives
    host, port = upstreams[0].rsplit(":", 1)
    ip = ipaddress.ip_address(host)                                                                     # une ADRESSE, pas un nom : lève une erreur si c'est un nom
    subnet = ipaddress.ip_network(re.search(r"subnet:\s*([0-9./]+)", TLS).group(1))
    assert port == "80" and ip in subnet and ip != subnet.network_address and ip != subnet.network_address + 1 and ip != subnet.broadcast_address       # ni réseau, ni passerelle, ni diffusion
    web_block = TLS.split("\n  web:")[1].split("\n# ")[0]
    assert re.search(rf"networks:\s*\n\s*default:\s*\n\s*ipv4_address:\s*{re.escape(str(ip))}\b", web_block)             # le conteneur `web` porte bien cette adresse


def _service(text: str, name: str) -> str:
    m = re.search(rf"^  {name}:\n(.*?)(?=^  \w[\w-]*:\n|^\w|\Z)", text, re.S | re.M)
    assert m, name
    return m.group(1)


def test_containers_are_hardened():
    """Revue #449 (F5) : plus de capacités Linux ni d'élévation de privilèges ; backend en lecture seule."""
    backend = _service(BASE, "backend")
    assert "cap_drop: [ALL]" in backend and "no-new-privileges:true" in backend and "read_only: true" in backend and 'tmpfs: ["/tmp"]' in backend
    assert "cap_add" not in backend
    web = _service(BASE, "web")
    assert "cap_drop: [ALL]" in web and "no-new-privileges:true" in web
    assert set(re.search(r"cap_add: \[(.*?)\]", web).group(1).split(", ")) == {"CHOWN", "SETUID", "SETGID", "NET_BIND_SERVICE"}
    assert all(re.search(r"pids_limit: \d+", t) and re.search(r"mem_limit: \d+[mg]", t) for t in (backend, web, _service(TLS, "tls")))
    tls = _service(TLS, "tls")
    assert "cap_drop: [ALL]" in tls and "cap_add: [NET_BIND_SERVICE]" in tls and "no-new-privileges:true" in tls


def test_caddy_sends_hsts():
    assert re.search(r'header Strict-Transport-Security "max-age=\d{7,}"', CADDY)
    line = next(x for x in CADDY.splitlines() if x.strip().startswith("header Strict-Transport-Security"))
    assert "preload" not in line and "includeSubDomains" not in line
