import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import type { MonitoringTokens, NewMonitoringToken } from "../lib/types/supervision";
import { Modal } from "./Modal";
import { when } from "./TaskDrawer";
import { Button, Notice } from "./ui";

const TEMPLATE = "/zabbix/kaji-zabbix-7.0.yaml";

/** Valeur à recopier dans Zabbix : sélectionnée d'un clic, avec un bouton Copier (le presse-papiers est refusé hors HTTPS : le texte reste sélectionnable). */
function CopyField({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => { try { await navigator.clipboard.writeText(value); setCopied(true); setTimeout(() => setCopied(false), 2000); } catch { /* le texte reste sélectionnable */ } };
  return (
    <div className="flex items-end gap-2">
      <label className="block min-w-0 flex-1 text-xs text-muted">{label}<input readOnly className="field mt-1 font-mono text-xs" value={value} onFocus={(e) => e.currentTarget.select()} /></label>
      <Button type="button" variant="ghost" className="shrink-0" onClick={copy}>{copied ? tr("Copié") : tr("Copier")}</Button>
    </div>
  );
}

/** Supervision par Zabbix (administrateurs) : adresse à lire, modèle à importer, jetons dédiés. Un jeton n'est affiché qu'à sa création et ne sort pas de cette fenêtre. */
export function MonitoringDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["monitoring-tokens"], queryFn: () => api<MonitoringTokens>("/api/monitoring/tokens") });
  const [name, setName] = useState(""), [created, setCreated] = useState<NewMonitoringToken | null>(null), [noted, setNoted] = useState(false);
  const [del, setDel] = useState<number | null>(null), [busy, setBusy] = useState(false), [err, setErr] = useState<string | null>(null), [ok, setOk] = useState<string | null>(null);

  const act = async (what: () => Promise<void>) => {
    setBusy(true); setErr(null); setOk(null);
    try { await what(); await qc.invalidateQueries({ queryKey: ["monitoring-tokens"] }); }
    catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };
  const create = () => act(async () => { setCreated(await api<NewMonitoringToken>("/api/monitoring/tokens", { method: "POST", body: { name: name.trim() } })); setName(""); setNoted(false); });
  const revoke = (id: number, label: string) => act(async () => { await api(`/api/monitoring/tokens/${id}?confirm=true`, { method: "DELETE" }); setDel(null); setOk(tr("Jeton révoqué : {name}", { name: label })); });

  if (created) return (
    <Modal title={tr("Jeton de supervision créé")} subtitle={created.name} onClose={() => { if (noted) { setCreated(null); setErr(null); } else setErr(tr("Fermer maintenant perdrait le jeton : copie-le, puis coche la case.")); }}
      onSubmit={() => { setCreated(null); setErr(null); }} submitLabel={tr("Terminer")} canSubmit={noted} error={err} wide>
      <Notice kind="warn">{tr("Copie ce jeton maintenant : Kaji n'en garde que l'empreinte et ne pourra plus l'afficher.")}</Notice>
      <CopyField label={tr("Jeton (macro {macro} dans Zabbix)", { macro: "{$KAJI.TOKEN}" })} value={created.token} />
      <CopyField label={tr("Adresse de Kaji (macro {macro} dans Zabbix)", { macro: "{$KAJI.URL}" })} value={window.location.origin} />
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={noted} onChange={(e) => { setNoted(e.target.checked); setErr(null); }} />{tr("J'ai copié le jeton")}</label>
    </Modal>
  );

  const tokens = q.data?.tokens ?? [];
  const full = q.data !== undefined && tokens.length >= q.data.max;
  return (
    <Modal title={tr("Supervision (Zabbix)")} subtitle={tr("Zabbix lit l'état de Kaji : nœuds, quorum, Ceph, sauvegardes et alertes. Lecture seule, avec un jeton qui n'ouvre rien d'autre.")}
      onClose={busy ? () => {} : onClose} onSubmit={create} submitLabel={tr("Créer le jeton")} busy={busy} error={err} canSubmit={name.trim().length >= 3 && !full} wide>
      {window.location.protocol !== "https:" && <Notice kind="warn">{tr("Kaji est ouvert en HTTP : le jeton circulerait en clair sur le réseau. Active le HTTPS avant de brancher Zabbix.")}</Notice>}
      <CopyField label={tr("Adresse de Kaji (macro {macro} dans Zabbix)", { macro: "{$KAJI.URL}" })} value={window.location.origin} />
      <div className="space-y-1">
        <a className="action-button inline-block rounded-xl border border-line bg-surface2 px-4 py-2 text-sm hover:brightness-125" href={TEMPLATE} download>{tr("Télécharger le modèle Zabbix")}</a>
        <p className="text-xs text-muted">{tr("Pour Zabbix 7.0 ou plus récent. Importe-le, attache-le à un hôte, puis remplis les deux macros. Pas à pas, certificat interne compris : docs/api/supervision-zabbix.md.")}</p>
      </div>
      <div className="space-y-2">
        <h3 className="text-sm font-semibold">{tr("Jetons de supervision")}</h3>
        {q.isLoading ? <div className="h-16 animate-pulse rounded bg-surface2" /> : q.error ? <Notice kind="error">{(q.error as Error).message}</Notice>
          : tokens.length === 0 ? <p className="rounded-xl border border-line p-3 text-sm text-muted">{tr("Aucun jeton : la lecture par Zabbix est désactivée.")}</p> : (
            <ul className="divide-y divide-line/60 rounded-xl border border-line">
              {tokens.map((t) => (
                <li key={t.id} className="flex flex-wrap items-center justify-between gap-2 p-3 text-sm">
                  <div className="min-w-0">
                    <p className="break-words font-medium">{t.name}</p>
                    <p className="text-xs text-muted">{tr("créé par {name}", { name: t.created_by })} · {t.last_used_at ? tr("dernière lecture : {date}", { date: when(t.last_used_at) }) : tr("jamais utilisé")}</p>
                  </div>
                  {del === t.id
                    ? <div className="flex flex-wrap gap-2"><Button type="button" variant="danger" className="!px-3 !py-1" disabled={busy} onClick={() => revoke(t.id, t.name)}>{tr("Confirmer la révocation")}</Button>
                        <Button type="button" variant="ghost" className="!px-3 !py-1" disabled={busy} onClick={() => setDel(null)}>{tr("Garder")}</Button></div>
                    : <Button type="button" variant="danger" className="!px-3 !py-1" disabled={busy} onClick={() => setDel(t.id)}>{tr("Révoquer…")}</Button>}
                </li>))}
            </ul>)}
      </div>
      {ok && <Notice kind="ok">{ok}</Notice>}
      <label className="block text-xs text-muted">{tr("Nom du nouveau jeton")}<input className="field mt-1" value={name} maxLength={64} disabled={full} onChange={(e) => setName(e.target.value)} placeholder="zabbix" autoComplete="off" /></label>
      {full && <p className="text-xs text-muted">{tr("{max} jetons au plus : révoque celui qui ne sert plus.", { max: q.data!.max })}</p>}
    </Modal>
  );
}
