"""Barre d'onglets sans barre de défilement et bouton « Installer Kaji » réservé au petit écran (demandes d'Enzo du 2026-12-18)."""
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"
TABBAR = (SRC / "components" / "TabBar.tsx").read_text(encoding="utf-8")
MACHINE = (SRC / "pages" / "Machine.tsx").read_text(encoding="utf-8")
INSTALL = (SRC / "components" / "InstallApp.tsx").read_text(encoding="utf-8")
CSS = (SRC / "index.css").read_text(encoding="utf-8")


def test_the_tab_bar_never_scrolls_and_has_no_scrollbar_to_hide():
    # Les onglets qui ne tiennent pas vont dans un menu : aucun défilement, donc rien à masquer (le test de `test_side_menu.py` reste vrai).
    assert not re.search(r"overflow(-x|-y)?-(auto|scroll)|scroll-snap|scrollbar", TABBAR)
    assert "overflow-x-auto" not in MACHINE and "tab-scroll" not in MACHINE
    assert "tab-scroll" not in CSS


def test_the_machine_page_uses_the_shared_tab_bar():
    assert "<TabBar" in MACHINE
    assert 'role="tablist"' not in MACHINE                                 # un seul composant d'onglets, mêmes règles pour VM et LXC


def test_the_tab_bar_is_a_keyboard_accessible_menu_when_tabs_do_not_fit():
    for marker in ('role="tablist"', 'role="tab"', 'role="menu"', 'role="menuitemradio"', 'aria-haspopup="menu"', "aria-expanded",
                   '"Escape"', "pointerdown", '"ArrowDown"', '"ArrowRight"'):
        assert marker in TABBAR, marker
    assert "SELECT_BELOW" in TABBAR                                        # petit écran : un seul sélecteur
    assert '[role^="menuitem"]' in CSS                                     # cibles tactiles de 44 px (écrans tactiles)


def test_install_button_is_only_shown_below_the_desktop_breakpoint():
    assert 'className="md:hidden"' in INSTALL                              # même seuil `md` (768 px) que Layout, piloté par la largeur seule
    assert "beforeinstallprompt" in INSTALL                                # l'événement du navigateur reste écouté
    assert "display-mode: standalone" in INSTALL                           # jamais en mode installé
