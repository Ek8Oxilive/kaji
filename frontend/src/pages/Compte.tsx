/** Page Compte (`#/account`) : mon mot de passe, ma double authentification, mes sessions, mon jeton Proxmox et, pour un administrateur, les utilisateurs de Kaji, la connexion (SSO, LDAP) et la supervision (Zabbix).
 *  Aucun mot de passe n'est conservé ailleurs que dans l'état du formulaire. */
import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent, type ReactNode } from "react";
import { AuthSettingsDialog } from "../components/AuthSettingsDialog";
import { KajiUsersDialog } from "../components/KajiUsersDialog";
import { MonitoringDialog } from "../components/MonitoringDialog";
import { TotpDialog } from "../components/TotpDialog";
import { UserTokenDialog } from "../components/UserTokenDialog";
import { useToast } from "../components/Toast";
import { Button, Field, Notice } from "../components/ui";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import type { TotpStatus } from "../lib/types/totp";

const ROLE_LABEL = { admin: () => tr("administrateur"), operator: () => tr("opérateur"), viewer: () => tr("lecture seule") };
type Me = { username: string; role: keyof typeof ROLE_LABEL };
type Open = "users" | "token" | "totp" | "auth" | "monitoring" | null;

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="space-y-3">
      <h2 className="text-lg font-semibold">{title}</h2>
      <div className="grid gap-4 lg:grid-cols-2">{children}</div>
    </section>
  );
}

function Card({ title, text, badge, children }: { title: string; text: string; badge?: ReactNode; children: ReactNode }) {
  return (
    <article className="panel flex flex-col items-start gap-3 p-5">
      <div className="flex w-full flex-wrap items-center justify-between gap-2">
        <h3 className="font-medium">{title}</h3>
        {badge}
      </div>
      <p className="flex-1 text-sm text-muted">{text}</p>
      {children}
    </article>
  );
}

function PasswordForm() {
  const toast = useToast();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const tooShort = next.length > 0 && next.length < 12;
  const mismatch = confirm.length > 0 && next !== confirm;
  const same = next.length > 0 && next === current;
  const ok = current.length > 0 && next.length >= 12 && next === confirm && next !== current;

  const change = async (e: FormEvent) => {
    e.preventDefault();
    if (!ok || busy) return;
    setBusy(true); setError(null);
    try {
      await api("/api/auth/password", { method: "POST", body: { current_password: current, new_password: next } });
      setCurrent(""); setNext(""); setConfirm("");
      toast("ok", tr("Mot de passe changé : les autres sessions ont été déconnectées"));
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  };

  return (
    <form onSubmit={change} className="panel space-y-4 p-5 lg:col-span-2">
      <h3 className="font-medium">{tr("Mot de passe")}</h3>
      <div className="grid gap-4 lg:grid-cols-3">
        <Field label={tr("Mot de passe actuel")} type="password" value={current} onChange={(e) => setCurrent(e.target.value)} autoComplete="current-password" />
        <Field label={tr("Nouveau mot de passe")} type="password" value={next} onChange={(e) => setNext(e.target.value)} autoComplete="new-password" hint={tr("12 caractères minimum")} />
        <Field label={tr("Confirmer le nouveau mot de passe")} type="password" value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="new-password" />
      </div>
      {tooShort && <p className="text-sm text-danger">{tr("Au moins 12 caractères.")}</p>}
      {same && <p className="text-sm text-danger">{tr("Le nouveau mot de passe doit différer de l'actuel.")}</p>}
      {mismatch && <p className="text-sm text-danger">{tr("Les deux mots de passe ne correspondent pas.")}</p>}
      {error && <Notice kind="error">{error}</Notice>}
      <Button type="submit" disabled={!ok || busy}>{busy ? "…" : tr("Changer le mot de passe")}</Button>
    </form>
  );
}

export function Compte({ onLoggedOut }: { onLoggedOut: () => void }) {
  const [open, setOpen] = useState<Open>(null);
  const [askAll, setAskAll] = useState(false);
  const [allError, setAllError] = useState<string | null>(null);
  const [allBusy, setAllBusy] = useState(false);
  const who = useQuery({ queryKey: ["me"], staleTime: 60_000, queryFn: () => api<Me>("/api/auth/me") });
  const totp = useQuery({ queryKey: ["totp-status"], queryFn: () => api<TotpStatus>("/api/auth/totp") });
  const close = () => setOpen(null);

  const logoutAll = async () => {
    setAllBusy(true); setAllError(null);
    try { await api("/api/auth/logout-all", { method: "POST" }); onLoggedOut(); }
    catch (e) { setAllError((e as Error).message); setAllBusy(false); }
  };

  return (
    <div className="mx-auto max-w-5xl space-y-8">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">{tr("Compte")}</h1>
        {who.data && <p className="break-words text-muted">{tr("Connecté en tant que {username}, rôle : {role}.", { username: who.data.username, role: ROLE_LABEL[who.data.role]() })}</p>}
      </header>

      <Section title={tr("Sécurité")}>
        <PasswordForm />
        <Card title={tr("Double authentification")} text={tr("Ajoute un code à usage unique (application d'authentification) à ton mot de passe pour te connecter à Kaji.")}
          badge={totp.data && <span className={`rounded-full border px-2 py-0.5 text-xs ${totp.data.enabled ? "border-ok/40 text-ok" : "border-line text-muted"}`}>{totp.data.enabled ? tr("Activée") : tr("Désactivée")}</span>}>
          <Button variant="ghost" onClick={() => setOpen("totp")}>{tr("Double authentification…")}</Button>
        </Card>
        <Card title={tr("Sessions")} text={tr("Déconnecte tous les navigateurs et appareils connectés, y compris celui-ci. Utile si tu penses qu'un accès a fuité.")}>
          {allError && <Notice kind="error">{allError}</Notice>}
          {askAll
            ? <div className="flex flex-wrap gap-2"><Button variant="danger" disabled={allBusy} onClick={logoutAll}>{allBusy ? "…" : tr("Confirmer : tout déconnecter")}</Button><Button variant="ghost" onClick={() => setAskAll(false)}>{tr("Annuler")}</Button></div>
            : <Button variant="ghost" onClick={() => setAskAll(true)}>{tr("Déconnecter toutes les sessions")}</Button>}
        </Card>
      </Section>

      <Section title={"Proxmox"}>
        <Card title={tr("Mon jeton Proxmox")} text={tr("Enregistre TON jeton Proxmox pour que tes actions soient faites avec tes droits et portent ton nom dans le journal de Proxmox.")}>
          <Button variant="ghost" onClick={() => setOpen("token")}>{tr("Mon jeton Proxmox…")}</Button>
        </Card>
      </Section>

      {who.data?.role === "admin" && (
        <Section title={tr("Administration")}>
          <Card title={tr("Utilisateurs de Kaji")} text={tr("Créer des comptes avec un rôle (administrateur, opérateur, lecture seule), les modifier ou les supprimer.")}>
            <Button variant="ghost" onClick={() => setOpen("users")}>{tr("Gérer les utilisateurs…")}</Button>
          </Card>
          <Card title={tr("Authentification")} text={tr("Régler la connexion à Kaji par le SSO (OpenID Connect) ou par un annuaire LDAP / Active Directory.")}>
            <Button variant="ghost" onClick={() => setOpen("auth")}>{tr("Authentification…")}</Button>
          </Card>
          <Card title={tr("Supervision (Zabbix)")} text={tr("Laisser Zabbix lire l'état de Kaji (nœuds, quorum, Ceph, sauvegardes, alertes) avec un jeton dédié.")}>
            <Button variant="ghost" onClick={() => setOpen("monitoring")}>{tr("Supervision…")}</Button>
          </Card>
        </Section>)}

      {open === "users" && who.data && <KajiUsersDialog me={who.data.username} onClose={close} />}
      {open === "token" && <UserTokenDialog onClose={close} />}
      {open === "totp" && <TotpDialog onClose={close} />}
      {open === "auth" && <AuthSettingsDialog onClose={close} />}
      {open === "monitoring" && <MonitoringDialog onClose={close} />}
    </div>
  );
}
