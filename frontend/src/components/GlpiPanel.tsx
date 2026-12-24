import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import type { AlertTicket, GlpiSettings, GlpiTest } from "../lib/types/glpi";
import { when } from "./TaskDrawer";
import { Button, Notice } from "./ui";

const whole = (v: string, min: number, max: number) => /^[0-9]{1,10}$/.test(v) && Number(v) >= min && Number(v) <= max;
/** Adresse par laquelle Kaji est ouvert, proposée pour le lien du ticket ; rien en local (le serveur la refuserait, et le lien ne mènerait nulle part). */
const ownAddress = () => (/^(localhost|127\.|\[::1\])/.test(window.location.hostname) ? "" : window.location.origin);

/** Réglages GLPI (administrateurs seulement ; `admin` faux : rien n'est demandé au serveur). */
export function useGlpi() {
  const me = useQuery({ queryKey: ["me"], staleTime: 60_000, queryFn: () => api<{ role: string }>("/api/auth/me") });
  const admin = me.data?.role === "admin";
  const settings = useQuery({ queryKey: ["glpi"], enabled: admin, refetchOnWindowFocus: false, refetchInterval: 60_000, queryFn: () => api<GlpiSettings>("/api/glpi") });
  return { admin, settings };
}

/** Le ticket GLPI d'une alerte : lien quand il est ouvert, sinon où en est l'envoi et pourquoi. */
export function TicketInfo({ ticket }: { ticket: AlertTicket | null | undefined }) {
  if (!ticket) return null;
  const reason = ticket.error ? ` (${tr(ticket.error)})` : "";
  if (ticket.state === "created") return (
    <span className="text-xs text-muted">{" · "}
      {ticket.url ? <a className="text-accent underline" href={ticket.url} target="_blank" rel="noopener noreferrer">{tr("Ticket GLPI n° {id}", { id: ticket.id })}</a> : tr("Ticket GLPI n° {id}", { id: ticket.id })}
      {ticket.followup === "failed" ? <span className="text-danger">{" · "}{tr("résolution non notée dans le ticket")}{reason}</span> : ticket.error ? <span className="text-warn">{" · "}{tr("suivi de résolution à réessayer")}{reason}</span> : null}
    </span>);
  if (ticket.state === "queued") return (
    <span className={`text-xs ${ticket.error ? "text-warn" : "text-muted"}`}>{" · "}{tr("ticket GLPI en cours d'envoi")}{reason}{ticket.next_at ? ` · ${tr("prochain essai : {date}", { date: when(ticket.next_at) })}` : ""}</span>);
  return <span className={`text-xs ${ticket.state === "failed" ? "text-danger" : "text-warn"}`}>{" · "}{ticket.state === "waiting" ? tr("ticket GLPI en attente") : tr("pas de ticket GLPI")}{reason}</span>;
}

/** Tickets GLPI ouverts par les alertes : réglages et test de connexion. Un seul GLPI pour tout Kaji. Administrateurs seulement (le serveur refuse les autres). */
export function GlpiPanel() {
  const { admin, settings } = useGlpi();
  const [open, setOpen] = useState(false);
  if (!admin) return null;
  const s = settings.data;
  return (
    <section className="space-y-3" aria-label={tr("Tickets GLPI")}>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">{tr("Tickets GLPI")}</h2>
          <p className="text-sm text-muted">{tr("Une alerte ouvre un ticket toute seule, si la case « Ticket GLPI » de sa règle est cochée. Un seul ticket par alerte ; à la résolution, Kaji ajoute un suivi sans fermer le ticket. Réglage commun à toutes les connexions.")}</p>
          {s && <p className="text-sm text-muted">{s.enabled ? tr("Activé : {n} ticket(s) sur {max} dans la dernière heure.", { n: s.stats.sent_last_hour, max: s.max_per_hour }) : tr("Désactivé.")}</p>}
        </div>
        <Button variant="ghost" className="!px-3 !py-1.5" onClick={() => setOpen(!open)}>{open ? tr("Fermer") : tr("Régler GLPI…")}</Button>
      </div>
      {settings.error && <Notice kind="error">{(settings.error as Error).message}</Notice>}
      {s?.enabled && s.stats.waiting > 0 && <Notice kind="error">{tr("Plafond de {max} tickets par heure atteint : {n} alerte(s) en cours attendent leur ticket.", { max: s.max_per_hour, n: s.stats.waiting })}</Notice>}
      {s?.enabled && s.stats.failed > 0 && <Notice kind="error">{tr("{n} ticket(s) abandonné(s) depuis 24 h : la raison est dans l'historique des alertes. Enregistrer les réglages relance ceux dont l'alerte dure encore.", { n: s.stats.failed })}</Notice>}
      {open && s && <GlpiForm initial={s} />}
    </section>
  );
}

/** Le formulaire : les deux jetons sont en écriture seule, vidés après l'enregistrement. */
function GlpiForm({ initial }: { initial: GlpiSettings }) {
  const qc = useQueryClient();
  const [s, setS] = useState(initial);
  const [enabled, setEnabled] = useState(initial.enabled), [url, setUrl] = useState(initial.url), [appToken, setAppToken] = useState(""), [userToken, setUserToken] = useState(""), [clearApp, setClearApp] = useState(false);
  const [entity, setEntity] = useState(initial.entity_id === null ? "" : String(initial.entity_id)), [category, setCategory] = useState(initial.category_id === null ? "" : String(initial.category_id));
  const [ca, setCa] = useState(initial.ca_pem), [kajiUrl, setKajiUrl] = useState(initial.kaji_url || (initial.url ? "" : ownAddress())), [max, setMax] = useState(String(initial.max_per_hour));
  const [busy, setBusy] = useState(false), [err, setErr] = useState<string | null>(null), [msg, setMsg] = useState<string | null>(null), [warnings, setWarnings] = useState<string[]>([]), [dirty, setDirty] = useState(false);
  const edit = (setter: (v: string) => void) => (e: { target: { value: string } }) => { setter(e.target.value); setDirty(true); };
  const flag = (setter: (v: boolean) => void) => (e: { target: { checked: boolean } }) => { setter(e.target.checked); setDirty(true); };
  const valid = whole(max, 1, 100) && (!entity.trim() || whole(entity.trim(), 0, 2_000_000_000)) && (!category.trim() || whole(category.trim(), 1, 2_000_000_000));

  const run = async (what: () => Promise<void>) => {
    setBusy(true); setErr(null); setMsg(null); setWarnings([]);
    try { await what(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };
  const save = () => run(async () => {
    const res = await api<GlpiSettings>("/api/glpi", { method: "PUT", body: {
      enabled, url: url.trim(), entity_id: entity.trim() ? Number(entity) : null, category_id: category.trim() ? Number(category) : null, ca_pem: ca, kaji_url: kajiUrl.trim(), max_per_hour: Number(max),
      ...(appToken ? { app_token: appToken.trim() } : {}), ...(clearApp && !appToken ? { clear_app_token: true } : {}), ...(userToken ? { user_token: userToken.trim() } : {}),
    } });
    setS(res); setUrl(res.url); setKajiUrl(res.kaji_url); setAppToken(""); setUserToken(""); setClearApp(false); setDirty(false); setMsg(tr("Réglages enregistrés"));
    qc.setQueryData(["glpi"], res);
  });
  const test = () => run(async () => {
    const res = await api<GlpiTest>("/api/glpi/test", { method: "POST" });
    if (res.ok) setMsg(res.version ? tr("Connexion réussie (GLPI {version}). Aucun ticket créé.", { version: res.version }) : tr("Connexion réussie. Aucun ticket créé."));
    else setErr(tr(res.error ?? ""));
    setWarnings(res.warnings);
  });

  return (
    <form className="panel space-y-4 p-4 text-sm" onSubmit={(e) => { e.preventDefault(); if (valid && !busy) void save(); }}>
      <label className="flex items-center gap-2"><input type="checkbox" checked={enabled} onChange={flag(setEnabled)} />{tr("Ouvrir des tickets GLPI")}</label>
      <div className="grid gap-2 sm:grid-cols-2">
        <label className="block text-xs text-muted">{tr("Adresse de GLPI (https)")}<input className="field mt-1" inputMode="url" value={url} onChange={edit(setUrl)} placeholder={"https://glpi.example.org"} autoComplete="off" autoCapitalize="none" spellCheck={false} /></label>
        <label className="block text-xs text-muted">{tr("Adresse de Kaji (lien mis dans le ticket, facultatif)")}<input className="field mt-1" inputMode="url" value={kajiUrl} onChange={edit(setKajiUrl)} placeholder={"https://kaji.example.org"} autoComplete="off" autoCapitalize="none" spellCheck={false} /></label>
        <label className="block text-xs text-muted">{tr("Jeton utilisateur (user_token, écriture seule)")}<input className="field mt-1" type="password" value={userToken} onChange={edit(setUserToken)} placeholder={s.has_user_token ? tr("défini : laisser vide pour le garder") : ""} autoComplete="new-password" /></label>
        <label className="block text-xs text-muted">{tr("Jeton d'application (App-Token, écriture seule)")}<input className="field mt-1" type="password" value={appToken} onChange={edit(setAppToken)} placeholder={s.has_app_token ? tr("défini : laisser vide pour le garder") : tr("facultatif, selon le client d'API de GLPI")} autoComplete="new-password" /></label>
      </div>
      {s.has_app_token && <label className="flex items-center gap-2 text-xs text-muted"><input type="checkbox" checked={clearApp} onChange={flag(setClearApp)} />{tr("Retirer le jeton d'application")}</label>}
      <div className="grid gap-2 sm:grid-cols-3">
        <label className="block text-xs text-muted">{tr("Entité (numéro, facultatif)")}<input className="field mt-1" inputMode="numeric" value={entity} onChange={edit(setEntity)} placeholder={tr("celle du compte GLPI")} autoComplete="off" /></label>
        <label className="block text-xs text-muted">{tr("Catégorie (numéro, facultatif)")}<input className="field mt-1" inputMode="numeric" value={category} onChange={edit(setCategory)} autoComplete="off" /></label>
        <label className="block text-xs text-muted">{tr("Tickets par heure au plus (1 à 100)")}<input className="field mt-1" inputMode="numeric" value={max} onChange={edit(setMax)} autoComplete="off" /></label>
      </div>
      <details>
        <summary className="cursor-pointer text-muted">{tr("Autorité de certification interne (facultatif)")}</summary>
        <label className="mt-2 block text-xs text-muted">{tr("Certificat de l'autorité au format PEM (public, jamais la clé privée)")}<textarea className="field mt-1 font-mono text-xs" rows={5} value={ca} onChange={edit(setCa)} placeholder={"-----BEGIN CERTIFICATE-----"} autoComplete="off" spellCheck={false} /></label>
      </details>
      <p className="text-xs text-muted">{s.allow_private
        ? tr("Les adresses internes sont permises sur ce Kaji (KAJI_WEBHOOK_ALLOW_PRIVATE=true).")
        : tr("Kaji ne contacte que des adresses publiques. Pour un GLPI interne : mettre KAJI_WEBHOOK_ALLOW_PRIVATE=true dans le fichier .env, puis redémarrer Kaji.")}</p>
      {err && <Notice kind="error">{err}</Notice>}
      {msg && <Notice kind="ok">{msg}</Notice>}
      {warnings.map((w) => <p key={w} className="text-warn">{tr(w)}</p>)}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={busy || !valid}>{tr("Enregistrer")}</Button>
        <Button type="button" variant="ghost" disabled={busy || dirty || !s.has_user_token || !s.url} onClick={test}>{tr("Tester la connexion")}</Button>
      </div>
      {dirty && <p className="text-xs text-muted">{tr("Enregistre avant de tester. Le test ne crée aucun ticket.")}</p>}
    </form>
  );
}
