import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import type { HealthPreview, HealthSettings } from "../lib/types/rapport";
import { when } from "./TaskDrawer";
import { Button, Notice } from "./ui";

const DAYS = [() => tr("lun"), () => tr("mar"), () => tr("mer"), () => tr("jeu"), () => tr("ven"), () => tr("sam"), () => tr("dim")];
const whole = (v: string, min: number, max: number) => /^[0-9]{1,5}$/.test(v) && Number(v) >= min && Number(v) <= max;
const addresses = (v: string) => v.split(/[\s,;]+/).filter(Boolean);

/** Rapport de santé hebdomadaire (disques, certificats, mises à jour) par e-mail ou Teams : réglages, aperçu et envoi de test. Administrateurs seulement (le serveur refuse les autres). */
export function HealthReportPanel({ connId }: { connId: number }) {
  const me = useQuery({ queryKey: ["me"], staleTime: 60_000, queryFn: () => api<{ role: string }>("/api/auth/me") });
  const admin = me.data?.role === "admin";
  const saved = useQuery({ queryKey: ["health-report", connId], enabled: admin, refetchOnWindowFocus: false, queryFn: () => api<HealthSettings>(`/api/connections/${connId}/health-report`) });
  const [open, setOpen] = useState(false);
  if (!admin) return null;
  const s = saved.data;
  return (
    <section className="space-y-3" aria-label={tr("Rapport de santé")}>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">{tr("Rapport de santé")}</h2>
          <p className="text-sm text-muted">{tr("Chaque semaine, par e-mail ou Teams : disques (SMART), certificats, mises à jour disponibles et sauvegardes. Lecture seule ; un créneau manqué (Kaji arrêté) n'est jamais rattrapé.")}</p>
          {s && <p className="text-sm text-muted">{s.enabled && s.next_run ? tr("Prochain envoi : {date}", { date: when(s.next_run) }) : tr("Envoi désactivé.")}
            {s.last_sent_at && <span className={s.last_status === "error" ? "text-danger" : ""}>{" · "}{tr("Dernier envoi : {date}", { date: when(s.last_sent_at) })} ({s.last_detail})</span>}</p>}
        </div>
        <Button variant="ghost" className="!px-3 !py-1.5" onClick={() => setOpen(!open)}>{open ? tr("Fermer") : tr("Régler le rapport…")}</Button>
      </div>
      {saved.error && <Notice kind="error">{(saved.error as Error).message}</Notice>}
      {open && s && <ReportForm key={connId} connId={connId} initial={s} />}
    </section>
  );
}

/** Le formulaire du rapport : le mot de passe SMTP et l'adresse Teams sont en écriture seule, vidés après l'enregistrement. */
function ReportForm({ connId, initial }: { connId: number; initial: HealthSettings }) {
  const qc = useQueryClient();
  const base = `/api/connections/${connId}/health-report`;
  const [f, setF] = useState(initial);
  const [port, setPort] = useState(String(initial.smtp_port)), [certDays, setCertDays] = useState(String(initial.cert_days)), [wear, setWear] = useState(String(initial.wear_percent)), [backupDays, setBackupDays] = useState(String(initial.backup_days));
  const [to, setTo] = useState(initial.mail_to.join(", ")), [password, setPassword] = useState(""), [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false), [err, setErr] = useState<string | null>(null), [msg, setMsg] = useState<string | null>(null);
  const [preview, setPreview] = useState<HealthPreview | null>(null), [dirty, setDirty] = useState(false);
  const set = <K extends keyof HealthSettings>(k: K, v: HealthSettings[K]) => { setF((x) => ({ ...x, [k]: v })); setDirty(true); };
  const edit = (setter: (v: string) => void) => (e: { target: { value: string } }) => { setter(e.target.value); setDirty(true); };
  const valid = whole(port, 1, 65535) && whole(certDays, 1, 365) && whole(wear, 1, 100) && whole(backupDays, 1, 365) && /^([01][0-9]|2[0-3]):[0-5][0-9]$/.test(f.time);

  const run = async (what: () => Promise<void>) => {
    setBusy(true); setErr(null); setMsg(null);
    try { await what(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };
  const save = () => run(async () => {
    const res = await api<HealthSettings>(base, { method: "PUT", body: {
      enabled: f.enabled, weekday: f.weekday, time: f.time, timezone: f.timezone, lang: f.lang, cert_days: Number(certDays), wear_percent: Number(wear), backup_days: Number(backupDays),
      email_enabled: f.email_enabled, smtp_host: f.smtp_host.trim(), smtp_port: Number(port), smtp_security: f.smtp_security, smtp_user: f.smtp_user.trim(),
      mail_from: f.mail_from.trim(), mail_to: addresses(to), teams_enabled: f.teams_enabled, ...(password ? { smtp_password: password } : {}), ...(url ? { teams_url: url.trim() } : {}),
    } });
    setF(res); setPassword(""); setUrl(""); setDirty(false); setMsg(tr("Réglages enregistrés"));
    qc.setQueryData(["health-report", connId], res);
  });
  const show = () => run(async () => setPreview(await api<HealthPreview>(`${base}/preview?lang=${f.lang}`)));
  const test = (channel: "email" | "teams") => run(async () => {
    const res = await api<{ sent: boolean; error: string | null }>(`${base}/test?channel=${channel}&confirm=true`, { method: "POST" });
    if (res.sent) setMsg(tr("Message de test envoyé")); else setErr(`${tr("L'envoi du message de test a échoué")} : ${tr(res.error ?? "")}`);
  });

  return (
    <form className="panel space-y-4 p-4 text-sm" onSubmit={(e) => { e.preventDefault(); if (valid && !busy) void save(); }}>
      <label className="flex items-center gap-2"><input type="checkbox" checked={f.enabled} onChange={(e) => set("enabled", e.target.checked)} />{tr("Envoyer le rapport chaque semaine")}</label>
      <div className="grid gap-2 sm:grid-cols-4">
        <label className="block text-xs text-muted">{tr("Jour")}<select className="field mt-1" value={f.weekday} onChange={(e) => set("weekday", Number(e.target.value))}>{DAYS.map((d, i) => <option key={i} value={i}>{d()}</option>)}</select></label>
        <label className="block text-xs text-muted">{tr("Heure (HH:MM)")}<input className="field mt-1" value={f.time} onChange={(e) => set("time", e.target.value.trim())} autoComplete="off" /></label>
        <label className="block text-xs text-muted">{tr("Fuseau horaire")}<input className="field mt-1" value={f.timezone} onChange={(e) => set("timezone", e.target.value.trim())} autoComplete="off" /></label>
        <label className="block text-xs text-muted">{tr("Langue du rapport")}<select className="field mt-1" value={f.lang} onChange={(e) => set("lang", e.target.value as "fr" | "en")}><option value="fr">{"Français"}</option><option value="en">{"English"}</option></select></label>
      </div>
      <div className="grid gap-2 sm:grid-cols-4">
        <label className="block text-xs text-muted sm:col-span-2">{tr("Signaler un certificat qui expire avant (jours)")}<input className="field mt-1" inputMode="numeric" value={certDays} onChange={edit(setCertDays)} autoComplete="off" /></label>
        <label className="block text-xs text-muted sm:col-span-2">{tr("Signaler un disque à partir de cette usure (%)")}<input className="field mt-1" inputMode="numeric" value={wear} onChange={edit(setWear)} autoComplete="off" /></label>
        <label className="block text-xs text-muted sm:col-span-2">{tr("Signaler une machine sans sauvegarde depuis (jours)")}<input className="field mt-1" inputMode="numeric" value={backupDays} onChange={edit(setBackupDays)} autoComplete="off" /></label>
      </div>

      <fieldset className="space-y-2 rounded-xl border border-line p-3">
        <legend className="px-1"><label className="flex items-center gap-2"><input type="checkbox" checked={f.email_enabled} onChange={(e) => set("email_enabled", e.target.checked)} />{tr("E-mail (SMTP)")}</label></legend>
        <div className="grid gap-2 sm:grid-cols-4">
          <label className="block text-xs text-muted sm:col-span-2">{tr("Serveur SMTP")}<input className="field mt-1" value={f.smtp_host} onChange={(e) => set("smtp_host", e.target.value)} placeholder="smtp.example.org" autoComplete="off" spellCheck={false} /></label>
          <label className="block text-xs text-muted">{tr("Port")}<input className="field mt-1" inputMode="numeric" value={port} onChange={edit(setPort)} autoComplete="off" /></label>
          <label className="block text-xs text-muted">{tr("Chiffrement")}<select className="field mt-1" value={f.smtp_security} onChange={(e) => set("smtp_security", e.target.value as HealthSettings["smtp_security"])}>
            <option value="starttls">{"STARTTLS"}</option><option value="tls">{"TLS"}</option><option value="none">{tr("Aucun (sans identifiants)")}</option></select></label>
          <label className="block text-xs text-muted sm:col-span-2">{tr("Identifiant (facultatif)")}<input className="field mt-1" value={f.smtp_user} onChange={(e) => set("smtp_user", e.target.value)} autoComplete="off" spellCheck={false} /></label>
          <label className="block text-xs text-muted sm:col-span-2">{tr("Mot de passe (écriture seule)")}<input className="field mt-1" type="password" value={password} onChange={edit(setPassword)} placeholder={f.has_password ? tr("défini : laisser vide pour le garder") : ""} autoComplete="new-password" /></label>
          <label className="block text-xs text-muted sm:col-span-2">{tr("Expéditeur")}<input className="field mt-1" value={f.mail_from} onChange={(e) => set("mail_from", e.target.value)} placeholder="kaji@example.org" autoComplete="off" spellCheck={false} /></label>
          <label className="block text-xs text-muted sm:col-span-2">{tr("Destinataires (10 au plus, séparés par des virgules)")}<input className="field mt-1" value={to} onChange={edit(setTo)} autoComplete="off" spellCheck={false} /></label>
        </div>
      </fieldset>

      <fieldset className="space-y-2 rounded-xl border border-line p-3">
        <legend className="px-1"><label className="flex items-center gap-2"><input type="checkbox" checked={f.teams_enabled} onChange={(e) => set("teams_enabled", e.target.checked)} />{tr("Microsoft Teams (webhook)")}</label></legend>
        <label className="block text-xs text-muted">{tr("Adresse du webhook (écriture seule)")}<input className="field mt-1" type="password" value={url} onChange={edit(setUrl)} placeholder={f.has_webhook ? tr("définie : laisser vide pour la garder") : "https://…"} autoComplete="off" spellCheck={false} /></label>
      </fieldset>

      {err && <Notice kind="error">{err}</Notice>}
      {msg && <Notice kind="ok">{msg}</Notice>}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={busy || !valid}>{tr("Enregistrer")}</Button>
        <Button type="button" variant="ghost" disabled={busy} onClick={show}>{tr("Aperçu")}</Button>
        <Button type="button" variant="ghost" disabled={busy || dirty || !f.mail_to.length} onClick={() => test("email")}>{tr("Envoyer un e-mail de test")}</Button>
        <Button type="button" variant="ghost" disabled={busy || dirty || !f.has_webhook} onClick={() => test("teams")}>{tr("Envoyer un test Teams")}</Button>
      </div>
      {dirty && <p className="text-xs text-muted">{tr("Enregistre avant de tester. L'aperçu utilise les seuils enregistrés.")}</p>}
      {preview && (
        <div className="space-y-1">
          <p className="font-medium">{preview.subject}</p>
          <pre className="max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-line bg-surface2 p-3 text-xs">{preview.text}</pre>
        </div>)}
    </form>
  );
}
