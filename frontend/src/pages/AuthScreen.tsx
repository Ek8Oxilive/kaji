import { useEffect, useRef, useState, type FormEvent } from "react";
import { Logo } from "../components/Logo";
import { AppearanceMenu } from "../components/AppearanceMenu";
import { Button, Field, Notice } from "../components/ui";
import { api } from "../lib/api";
import type { LoginStep } from "../lib/types/totp";

import { tr } from "../lib/i18n";

type Provider = { enabled: boolean; label: string | null };
const STATUS_WAIT_MS = 2500;      // au-delà, l'écran s'affiche avec le compte local ouvert : un état lent ne bloque jamais la connexion

/** Écran de connexion et de première configuration. SSO actif : son bouton d'abord, le compte local (secours) en dessous, replié ; jamais de redirection automatique. */
export function AuthScreen({ setup, tokenRequired = false, onDone }: { setup: boolean; tokenRequired?: boolean; onDone: () => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [setupToken, setSetupToken] = useState("");
  const [challenge, setChallenge] = useState<string | null>(null);      // double authentification : mot de passe accepté, il manque le code
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // SSO (OpenID Connect, `docs/api/sso.md`) et annuaire LDAP / AD (`docs/api/ldap.md`) : n'apparaissent que si le serveur les a configurés. Un état illisible = non configuré.
  const [sso, setSso] = useState<Provider | null>(null);
  const [ldap, setLdap] = useState<Provider | null>(null);
  const [useLdap, setUseLdap] = useState(false);
  const [ready, setReady] = useState(setup);                 // les deux états sont lus AVANT d'afficher l'écran : pas de saut de mise en page
  const ssoResult = typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("sso") : null;
  const [localOpen, setLocalOpen] = useState(ssoResult === "erreur" || ssoResult === "trop");      // refus du SSO : le secours est déjà ouvert
  const ssoLink = useRef<HTMLAnchorElement>(null);
  useEffect(() => {
    if (setup) return;
    let live = true;
    const read = (path: string, set: (p: Provider) => void) => api<Provider>(path).then((p) => { if (live) set(p); }).catch(() => {});
    const timer = setTimeout(() => { setLocalOpen(true); setReady(true); }, STATUS_WAIT_MS);
    void Promise.all([read("/api/auth/oidc/status", setSso), read("/api/auth/ldap/status", setLdap)]).then(() => { if (live) { clearTimeout(timer); setReady(true); } });
    return () => { live = false; clearTimeout(timer); };
  }, [setup]);
  const ssoFirst = !setup && Boolean(sso?.enabled);
  const showLocal = !ssoFirst || localOpen;
  useEffect(() => { if (ready && ssoFirst && !localOpen) ssoLink.current?.focus(); }, [ready]);      // une seule fois, à l'affichage (`autoFocus` est sans effet sur un lien)

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (setup && password !== confirm) return setError(tr("Les deux mots de passe ne correspondent pas"));
    setBusy(true);
    try {
      if (challenge) {
        await api("/api/auth/login/totp", { method: "POST", body: { challenge, code } });
        onDone();
        return;
      }
      const r = await api<LoginStep>(setup ? "/api/auth/setup" : useLdap && ldap?.enabled ? "/api/auth/ldap/login" : "/api/auth/login", { method: "POST", body: setup && tokenRequired ? { username, password, setup_token: setupToken } : { username, password } });
      if (r?.totp_required && r.challenge) {
        setChallenge(r.challenge); setPassword(""); setCode("");
        return;
      }
      onDone();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (!ready) return <div className="grid min-h-full place-items-center text-muted">{tr("Chargement…")}</div>;      // même écran que l'attente de l'application

  return (
    <main className="grid min-h-full place-items-center p-4">
      <div className="absolute right-4 top-4"><AppearanceMenu /></div>
      <form onSubmit={submit} className="panel w-full max-w-sm space-y-5 p-7">
        <Logo />
        <div>
          <h1 className="text-lg font-semibold">{setup ? tr("Bienvenue") : tr("Connexion")}</h1>
          <p className="text-sm text-muted">
            {setup ? tr("Crée le compte administrateur de ton dashboard.") : tr("Accède à ton dashboard Proxmox.")}
          </p>
        </div>
        {!challenge && !error && ssoResult === "erreur" && <Notice kind="error">{tr("Connexion par le SSO refusée. Utilise ton mot de passe ou demande à un administrateur de relier ton compte.")}</Notice>}
        {!challenge && !error && ssoResult === "trop" && <Notice kind="error">{tr("Trop de tentatives par le SSO, réessaie plus tard.")}</Notice>}
        {ssoFirst && !challenge && (
          <>
            <a ref={ssoLink} href="/api/auth/oidc/login" className="action-button flex w-full items-center justify-center rounded-xl bg-accent px-4 py-2 text-center text-sm font-medium text-accentfg transition hover:brightness-110">{tr("Se connecter avec {nom}", { nom: sso?.label ?? "SSO" })}</a>
            <div className="flex items-center gap-3 text-xs text-muted"><span className="h-px flex-1 bg-line" />{tr("ou")}<span className="h-px flex-1 bg-line" /></div>
            <button type="button" aria-expanded={localOpen} aria-controls="compte-local" onClick={() => { setLocalOpen(!localOpen); setError(null); }}
              className="action-button flex w-full items-center justify-center gap-2 rounded-xl px-4 py-2 text-sm text-muted transition hover:text-fg">
              {ldap?.enabled ? tr("Compte local ou {nom}", { nom: ldap.label ?? "LDAP" }) : tr("Compte local")}<span aria-hidden="true">{localOpen ? "▴" : "▾"}</span>
            </button>
          </>
        )}
        {(challenge || showLocal) && (
          <div id="compte-local" className="space-y-5">
            {challenge ? (
              <>
                <p className="text-sm">{tr("Double authentification : tape le code à 6 chiffres de ton application, ou un code de secours.")}</p>
                <Field label={tr("Code")} inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} required minLength={6} maxLength={40} autoFocus />
              </>
            ) : (
              <>
                <Field label={tr("Identifiant")} value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" required minLength={3} autoFocus />
                <Field label={tr("Mot de passe")} type="password" value={password} onChange={(e) => setPassword(e.target.value)}
                  autoComplete={setup ? "new-password" : "current-password"} required minLength={setup ? 12 : 1}
                  hint={setup ? tr("12 caractères minimum") : undefined} />
              </>
            )}
            {!challenge && !setup && ldap?.enabled && (
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={useLdap} onChange={(e) => setUseLdap(e.target.checked)} />
                {tr("Compte d'annuaire ({nom})", { nom: ldap.label ?? "LDAP" })}
              </label>
            )}
            {!challenge && setup && tokenRequired && <Field label={tr("Jeton de première configuration")} type="password" value={setupToken} onChange={(e) => setSetupToken(e.target.value)} autoComplete="off" required
              hint={tr("Défini par KAJI_SETUP_TOKEN dans le fichier .env du serveur")} />}
            {!challenge && setup && <Field label={tr("Confirmer le mot de passe")} type="password" value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="new-password" required />}
            {error && <Notice kind="error">{error}</Notice>}
            <Button type="submit" variant={ssoFirst && !challenge ? "ghost" : "primary"} disabled={busy} className="w-full">{busy ? "…" : setup ? tr("Créer le compte") : tr("Se connecter")}</Button>
            {challenge && <Button type="button" variant="ghost" className="w-full" onClick={() => { setChallenge(null); setCode(""); setError(null); }}>{tr("Retour")}</Button>}
          </div>
        )}
      </form>
    </main>
  );
}
