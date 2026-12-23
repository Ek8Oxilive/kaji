"""« Compte » est une entrée de menu et une page (`#/account`), comme « Accès » et « Connexions » : aucune fonction perdue, mêmes droits (demande du 2026-12-23)."""
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"
PAGE = (SRC / "pages" / "Compte.tsx").read_text(encoding="utf-8")
LAYOUT = (SRC / "components" / "Layout.tsx").read_text(encoding="utf-8")
APP = (SRC / "App.tsx").read_text(encoding="utf-8")


def test_compte_is_a_menu_entry_and_no_longer_a_dialog():
    assert '{ id: "account", get label() { return tr("Compte"); } }' in LAYOUT.split("export const NAV_BOTTOM")[1].split("];")[0]
    assert 'page === "account" ? <Compte onLoggedOut={logout} />' in APP
    assert not (SRC / "components" / "AccountDialog.tsx").exists()


def test_a_restricted_account_keeps_its_account_page_and_only_that_one():
    assert 'restricted ? NAV_BOTTOM.filter((n) => n.id === "account") : NAV_BOTTOM' in LAYOUT
    assert '(!restricted || route.page === "account")' in APP


def test_every_function_of_the_old_dialog_is_on_the_page():
    for call in ("/api/auth/password", "/api/auth/logout-all", "<TotpDialog", "<UserTokenDialog", "<KajiUsersDialog", "<AuthSettingsDialog"):
        assert call in PAGE, call


def test_users_and_authentication_stay_reserved_to_administrators():
    admin = PAGE[PAGE.index('{who.data?.role === "admin" && ('):PAGE.index("</Section>)}")]
    assert 'setOpen("users")' in admin and 'setOpen("auth")' in admin
    assert PAGE.count('setOpen("users")') == 1 and PAGE.count('setOpen("auth")') == 1
