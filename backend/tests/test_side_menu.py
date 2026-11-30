"""Menu latéral et tiroir du petit écran : AUCUNE barre de défilement visible, le bas du menu toujours à l'écran (demande d'Enzo du 2026-11-30)."""
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"
LAYOUT = (SRC / "components" / "Layout.tsx").read_text(encoding="utf-8")
MENU = (SRC / "components" / "AppearanceMenu.tsx").read_text(encoding="utf-8")
FADE = (SRC / "components" / "ScrollFade.tsx").read_text(encoding="utf-8")
CSS = re.sub(r"/\*.*?\*/", "", (SRC / "index.css").read_text(encoding="utf-8"), flags=re.S)
NAV = LAYOUT[LAYOUT.index("const nav = ("):LAYOUT.index('<div className="flex min-h-full')]


def rule(selector: str) -> str:
    found = re.findall(rf"^{re.escape(selector)} \{{([^}}]*)\}}", CSS, flags=re.M)
    assert len(found) == 1, selector
    return found[0]


def test_the_menu_scrolls_only_through_the_zone_without_a_scrollbar():
    # Tout autre `overflow-auto` / `overflow-scroll` dans le menu ferait réapparaître la barre du système.
    for source in (LAYOUT, MENU):
        assert not re.search(r"overflow(-y)?-(auto|scroll)", source)
        assert "<ScrollFade" in source
    assert "nav-scroll" in FADE
    assert "overflow-y: auto" in rule(".nav-scroll")                         # reste défilable : molette, tactile, clavier


def test_the_scrollbar_is_hidden_in_every_engine_but_nowhere_else():
    assert "scrollbar-width: none" in rule(".nav-scroll")
    assert "display: none" in rule(".nav-scroll::-webkit-scrollbar")
    # Les barres du reste de l'application ne sont ni masquées ni restylées.
    assert CSS.count("scrollbar") == 2


def test_both_sidebars_clip_instead_of_scrolling_and_get_the_compact_spacing():
    asides = [re.search(r"className=\"([^\"]*)\"", part).group(1).split() for part in LAYOUT.split("<aside ")[1:]]
    assert len(asides) == 2                                                  # tiroir du petit écran et barre de l'écran large
    for classes in asides:
        assert "side-menu" in classes
        assert "overflow-hidden" in classes or "md:overflow-hidden" in classes


def test_every_page_is_inside_the_scrolling_zone_and_the_three_actions_stay_below_it():
    start, end = NAV.index("<ScrollFade"), NAV.index("</ScrollFade>")
    inside, after = NAV[start:end], NAV[end:]
    assert ".map(item)}</nav>" in inside and "NAV_BOTTOM.map(item)" in inside
    assert "flex-1" in inside.splitlines()[0]                                # prend la hauteur restante
    assert "side-actions flex shrink-0 flex-col" in after                    # jamais écrasées ni poussées hors de l'écran
    for action in ('tr("Compte")', '<AppearanceMenu variant="sidebar" />', 'tr("Déconnexion")'):
        assert action in after and action not in inside
    assert "min-h-0" in FADE                                                 # sans cela la zone grandit avec son contenu et ne défile pas


def test_the_fade_only_shows_on_the_side_where_content_remains():
    for attr in ("data-more-above", "data-more-below"):
        assert f'toggleAttribute("{attr}"' in FADE and f".nav-scroll[{attr}]" in CSS
    assert "sizes.observe(el);" in FADE and "sizes.observe(c)" in FADE
    assert "el.scrollTop > 1" in FADE and "el.scrollHeight - el.scrollTop - el.clientHeight > 1" in FADE
    assert 'addEventListener("scroll", update' in FADE and "new ResizeObserver(update)" in FADE
    base = rule(".nav-scroll")
    assert "--fade-top: 0px" in base and "--fade-bottom: 0px" in base and "mask-image: linear-gradient" in base


def test_the_current_page_is_brought_into_view_and_out_of_the_fade():
    assert "<ScrollFade current={page}" in NAV
    assert "scrollIntoView({ block: \"nearest\" })" in FADE and "[current]" in FADE
    assert "scroll-padding-block" in rule(".nav-scroll")


def test_the_menu_tightens_when_the_height_is_short():
    assert "side-item" in LAYOUT
    short = CSS[CSS.index("@media (max-height: 760px) {"):]
    assert ".side-menu .side-item, .side-menu .side-actions button { padding-block: 0.375rem; }" in short
    assert "@media (max-height: 620px)" in short
    assert "@media (max-height: 760px) and (pointer: coarse)" in short       # au doigt : cibles plus hautes
