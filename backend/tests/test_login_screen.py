"""Écran de connexion (#675) : SSO actif = son bouton d'abord, compte local (secours) en dessous. Lecture du source ; le comportement a été vu dans un navigateur."""
from pathlib import Path

AUTH = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "AuthScreen.tsx").read_text(encoding="utf-8")


def test_the_sso_button_comes_first_then_the_local_account():
    assert AUTH.index('href="/api/auth/oidc/login"') < AUTH.index("aria-expanded={localOpen}") < AUTH.index('label={tr("Identifiant")}')
    assert 'variant={ssoFirst && !challenge ? "ghost" : "primary"}' in AUTH


def test_the_local_account_stays_reachable():
    assert "const ssoFirst = !setup && Boolean(sso?.enabled);" in AUTH and "const showLocal = !ssoFirst || localOpen;" in AUTH      # sans SSO : formulaire toujours là
    assert 'useState(ssoResult === "erreur" || ssoResult === "trop")' in AUTH                      # refus du SSO : secours déjà ouvert
    assert "{(challenge || showLocal) && (" in AUTH                                               # le second facteur n'est jamais replié
    assert "setLocalOpen(true); setReady(true); }, STATUS_WAIT_MS)" in AUTH                       # état lent : l'écran s'affiche quand même


def test_no_automatic_redirect_to_the_provider():
    assert AUTH.count("/api/auth/oidc/login") == 1 and "window.location.href" not in AUTH and "location.assign" not in AUTH and "location.replace" not in AUTH
