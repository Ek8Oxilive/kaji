/** Onglet « Essais » de la page Sauvegardes (#637) : essai en cours étape par étape, planification et historique. Cartes empilées : les mêmes fonctions sur PC, mobile et PWA. */
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Guest, type NodeInfo } from "../lib/api";
import { tr } from "../lib/i18n";
import { STEPS, duration, stepLabel, testsKey, toneClass, useRestoreTests, verdict } from "../lib/restoreTests";
import type { RestoreTest, RestoreTestSchedule } from "../lib/types/essais";
import { RestoreTestDialog, WEEK } from "./RestoreTestDialog";
import { when } from "./TaskDrawer";
import { Button, Notice } from "./ui";

const small = "!px-3 !py-1.5";

function Running({ test, admin, busy, onStop }: { test: RestoreTest; admin: boolean; busy: boolean; onStop: () => void }) {
  const at = STEPS.indexOf(test.step as (typeof STEPS)[number]);
  return (
    <div className="panel space-y-3 p-4 text-sm" role="status">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <p className="min-w-0 break-words"><span className="font-medium">{tr("Essai en cours")}</span> · {test.source_name ?? "VM"} #{test.source_vmid} → {tr("copie #{vmid} sur {node}", { vmid: test.vmid, node: test.node })}</p>
        {admin && !test.outcome && <Button variant="danger" className={small} disabled={busy || test.stop_requested} onClick={onStop}>{test.stop_requested ? tr("Arrêt demandé") : tr("Arrêter l'essai")}</Button>}
      </div>
      <ol className="flex flex-wrap gap-2 text-xs">
        {STEPS.map((s, i) => <li key={s} aria-current={i === at ? "step" : undefined} className={`rounded-full border px-2.5 py-1 ${i === at ? "border-accent text-accent" : i < at ? "border-ok/40 text-ok" : "border-line text-muted"}`}>{i < at ? "✓ " : ""}{stepLabel(s)}</li>)}
      </ol>
      {test.stop_requested && !test.outcome && <p className="text-muted">{tr("L'essai s'arrête à la fin de l'étape en cours, puis la copie est supprimée. Une restauration commencée va à son terme.")}</p>}
      {test.orphan && <p className="text-warn">{tr("Kaji a redémarré : la copie va être retrouvée et supprimée.")}</p>}
    </div>
  );
}

function Schedule({ s, name, last, admin, busy, onToggle, onDelete }: { s: RestoreTestSchedule; name?: string | null; last?: RestoreTest; admin: boolean; busy: boolean; onToggle: () => void; onDelete: () => void }) {
  const [asked, setAsked] = useState(false);
  const v = last && verdict(last);
  return (
    <li className="space-y-1 p-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className={`min-w-0 break-words ${s.enabled ? "" : "text-muted"}`}><span className="font-medium">{name ?? "VM"} #{s.vmid}</span>
          <span className="text-muted"> · {s.days.map((d) => WEEK[d]()).join(" ")} {tr("à")} {s.time} ({s.timezone}) · {s.node}/{s.storage}{s.enabled ? "" : ` · ${tr("désactivée")}`}</span></p>
        {admin && <div className="flex flex-wrap gap-2">
          <Button variant="ghost" className={small} disabled={busy} onClick={onToggle}>{s.enabled ? tr("Désactiver") : tr("Activer")}</Button>
          <Button variant="danger" className={small} disabled={busy} onClick={() => (asked ? onDelete() : setAsked(true))}>{asked ? tr("Confirmer la suppression") : tr("Supprimer…")}</Button>
        </div>}
      </div>
      <p className="break-words text-xs text-muted">{s.next_run ? tr("Prochain essai : {date}", { date: when(s.next_run) }) : null}{s.next_run && v ? " · " : ""}{v && <>{tr("Dernier essai : {date}", { date: when(last.created_at) })} <span className={toneClass[v.tone]}>{v.short}</span></>}</p>
    </li>
  );
}

function Row({ t }: { t: RestoreTest }) {
  const v = verdict(t);
  return (
    <li className="space-y-1 p-3 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <p className="min-w-0 break-words"><span className="font-medium">{t.source_name ?? "VM"} #{t.source_vmid}</span><span className="text-muted"> · {when(t.created_at)} · {t.schedule_id ? tr("planifié") : t.created_by}</span></p>
        <span className={`font-medium ${toneClass[v.tone]}`}>{v.short}</span>
      </div>
      <p className="break-words">{v.long}</p>
      <p className="break-words text-xs text-muted">
        {t.backup_time ? tr("Sauvegarde du {date}", { date: when(new Date(t.backup_time * 1000).toISOString()) }) : tr("Aucune sauvegarde lue")} · {t.node}/{t.storage} · {tr("durée {total}", { total: duration(t.duration) })}
        {t.restore_seconds !== null && ` (${tr("restauration {time}", { time: duration(t.restore_seconds) })})`}
        {t.cleanup === "done" && ` · ${tr("copie supprimée")}`}
        {t.cleanup === "left" && <span className="text-danger"> · {tr("copie #{vmid} non supprimée", { vmid: t.vmid })}</span>}
        {t.cleanup === "dismissed" && ` · ${tr("copie #{vmid} laissée en place", { vmid: t.vmid })}`}
      </p>
    </li>
  );
}

export function RestoreTestPanel({ connId, guests, nodes }: { connId: number; guests: Guest[]; nodes: NodeInfo[] }) {
  const qc = useQueryClient();
  const { query, admin } = useRestoreTests(connId);
  const [dialog, setDialog] = useState<"now" | "schedule" | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null), [shown, setShown] = useState(20);
  const base = `/api/connections/${connId}/restore-tests`;
  const d = query.data, names = new Map(guests.map((g) => [g.vmid, g.name]));
  const call = async (path: string, init: { method: string; body?: unknown }) => {
    setBusy(true); setError(null);
    try { await api(`${base}${path}`, init); } catch (e) { setError((e as Error).message); } finally { setBusy(false); await qc.invalidateQueries({ queryKey: testsKey(connId) }); }
  };
  const toggle = ({ id, created_by: _by, next_run: _next, ...s }: RestoreTestSchedule) => call(`/schedules/${id}`, { method: "PUT", body: { ...s, enabled: !s.enabled, confirm: true } });
  const past = d?.items.filter((t) => t.status !== "running") ?? [];
  return (
    <section className="space-y-5" aria-label={tr("Tests de restauration")}>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <p className="max-w-2xl text-sm text-muted">{tr("Kaji restaure une sauvegarde dans une copie temporaire sans réseau, la démarre, vérifie qu'elle tient, puis la supprime. Un essai réussi prouve que la sauvegarde se relit et démarre, pas que les applications fonctionnent. VM seulement.")}</p>
        {admin && <div className="flex flex-wrap gap-2">
          <Button className={small} disabled={!d || !!d.running || d.leftovers.length > 0} onClick={() => setDialog("now")}>{tr("Tester une sauvegarde…")}</Button>
          <Button variant="ghost" className={small} disabled={!d} onClick={() => setDialog("schedule")}>{tr("Planifier…")}</Button>
        </div>}
      </div>
      {error && <Notice kind="error">{error}</Notice>}
      {query.error && <Notice kind="error">{(query.error as Error).message}</Notice>}
      {query.isLoading && <div className="panel h-24 animate-pulse" />}
      {d?.running && <Running test={d.running} admin={admin} busy={busy} onStop={() => call(`/${d.running!.id}/stop`, { method: "POST" })} />}
      {d && d.schedules.length > 0 && <div className="space-y-2">
        <h2 className="text-lg font-semibold">{tr("Essais planifiés")}</h2>
        <ul className="panel divide-y divide-line/60">{d.schedules.map((s) => <Schedule key={s.id} s={s} name={names.get(s.vmid)} last={past.find((t) => t.schedule_id === s.id)} admin={admin} busy={busy}
          onToggle={() => toggle(s)} onDelete={() => call(`/schedules/${s.id}?confirm=true`, { method: "DELETE" })} />)}</ul>
        <p className="text-xs text-muted">{tr("Un seul essai à la fois : deux essais prévus à la même heure, le second n'est pas lancé. Un créneau manqué (Kaji arrêté) n'est jamais rattrapé.")}</p>
      </div>}
      {d && <div className="space-y-2">
        <h2 className="text-lg font-semibold">{tr("Historique des essais")}</h2>
        {past.length === 0 ? <div className="panel p-6 text-muted">{tr("Aucun essai pour l'instant.")}</div> : <ul className="panel divide-y divide-line/60">{past.slice(0, shown).map((t) => <Row key={t.id} t={t} />)}</ul>}
        {past.length > shown && <Button variant="ghost" className={small} onClick={() => setShown(shown + 40)}>{tr("Afficher plus")}</Button>}
      </div>}
      {dialog && <RestoreTestDialog connId={connId} guests={guests} nodes={nodes} schedule={dialog === "schedule"} onClose={() => setDialog(null)} />}
    </section>
  );
}
