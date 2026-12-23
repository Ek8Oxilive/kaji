"""#451 : écritures numériques abrégées d'une adresse locale (`127.1`, `2130706433`, `0x7f.0.0.1`) refusées comme `127.0.0.1`."""
import pytest

from app.isospec import check_url


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/x", "http://127.1/x", "http://2130706433/x", "http://0x7f.0.0.1/x", "http://0177.0.0.1/x",
    "http://0/x", "http://169.254.169.254/x", "http://2852039166/x", "http://[::1]/x", "http://999.1.1.1/x",
])
def test_adresses_locales_refusees(url):
    with pytest.raises(ValueError):
        check_url(url)


@pytest.mark.parametrize("url", [
    "http://10.0.0.5/x", "http://192.168.1.5:8080/hook", "http://1.2.3.4/x", "https://example.org/a.iso", "https://hooks.example.org/t",
])
def test_adresses_legitimes_acceptees(url):
    assert check_url(url) == url


@pytest.mark.parametrize("url", ["http://10.0.0.5/x", "http://100.64.0.1/x", "http://[fd00::1]/x", "http://[2002:7f00:1::]/x", "http://[64:ff9b::7f00:1]/x", "http://[::ffff:192.168.1.1]/x"])
def test_envoi_par_kaji_refuse_privees_cgnat_ula_6to4_nat64(url):
    """Pentest #450 (F1) : pour un envoi fait par Kaji, ces adresses sont refusées (pas pour les téléchargements faits par Proxmox)."""
    from app.isospec import check_public_literal
    with pytest.raises(ValueError):
        check_public_literal(url)


def test_envoi_par_kaji_accepte_une_adresse_publique():
    from app.isospec import check_public_literal
    assert check_public_literal("https://93.184.216.34/x") and check_public_literal("http://[2606:2800:220:1:248:1893:25c8:1946]/x")
