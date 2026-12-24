/** Machines sans sauvegarde récente (#625) : avis du tableau de bord et onglet de la page Sauvegardes (cartes empilées, lisibles sur mobile). */
import { useState } from "react";
import { useBackupCoverage } from "../lib/backupCoverage";
import { locale, tr } from "../lib/i18n";
import type { UncoveredGuest } from "../lib/types/sauvegardes";
import { Button, Notice } from "./ui";

const state = (g: UncoveredGuest) => g.status === "none" ? tr("Aucune sauvegarde") : tr("Dernière sauvegarde il y a {days} j", { days: g.age_days ?? 0 });

function Guests({ items }: { items: UncoveredGuest[] }) {
  return (
    <ul className="divide-y divide-line/60">
      {items.map((g) => (
        <li key={g.vmid} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 py-2 text-sm">
          <span className="min-w-0"><span className="font-medium">{g.name || "–"}</span>{" "}
            <span className="text-xs text-muted">{g.type === "qemu" ? "VM" : "LXC"} #{g.vmid}{g.node ? ` · ${g.node}` : ""}</span></span>
          <span className="text-right">
            <span className={g.status === "none" ? "text-danger" : "text-warn"} title={g.last_backup ? new Date(g.last_backup).toLocaleString(locale()) : undefined}>{state(g)}</span>
            {g.in_job === false && <span className="ml-2 text-xs text-muted">{tr("dans aucun job planifié")}</span>}
          </span>
        </li>))}
    </ul>
  );
}

/** Tableau de bord : rien si tout est sauvegardé ou si la requête échoue ; un avis si rien ne permet de conclure. */
export function BackupCoverageNotice({ connId, onOpen }: { connId: number | null; onOpen?: () => void }) {
  const { days, query } = useBackupCoverage(connId);
  const [open, setOpen] = useState(false);
  const items = query.data?.items ?? [];
  if (query.data?.blind) return <Notice kind="warn">{tr("Sauvegardes : lecture impossible (aucun stockage visible ou droits insuffisants). Aucune machine n'est déclarée sans sauvegarde.")}</Notice>;
  if (items.length === 0) return null;
  return (
    <Notice kind="warn">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="font-medium">{tr("{count} machine(s) sans sauvegarde de moins de {days} j", { count: items.length, days })}</p>
        <div className="flex flex-wrap gap-2">
          <Button variant="ghost" className="!px-3 !py-1.5" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? tr("Masquer") : tr("Voir la liste")}</Button>
          {onOpen && <Button variant="ghost" className="!px-3 !py-1.5" onClick={() => { try { sessionStorage.setItem("kaji.backupsTab", "coverage"); } catch { /* ignoré */ } onOpen(); }}>{tr("Ouvrir les sauvegardes")}</Button>}
        </div>
      </div>
      {!query.data?.complete && <p className="mt-1 text-xs">{tr("Certains stockages n'ont pas pu être lus : la liste peut être fausse.")}</p>}
      {open && <div className="mt-2 max-h-72 overflow-y-auto"><Guests items={items} /></div>}
    </Notice>
  );
}

/** Onglet « Sans sauvegarde » de la page Sauvegardes. */
export function BackupCoveragePanel({ connId }: { connId: number }) {
  const { days, setDays, query } = useBackupCoverage(connId);
  const [draft, setDraft] = useState(String(days));
  const d = query.data;
  return (
    <section className="space-y-3" aria-label={tr("Sans sauvegarde")}>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <label className="block text-xs text-muted">{tr("Âge maximal (jours)")}
          <input className="field mt-1 !w-32" inputMode="numeric" value={draft} autoComplete="off"
            onChange={(e) => { const v = e.target.value.trim(); setDraft(v); if (/^[0-9]{1,3}$/.test(v)) setDays(Number(v)); }} onBlur={() => setDraft(String(days))} /></label>
        <Button variant="ghost" className="!px-3 !py-1.5" disabled={query.isFetching} onClick={() => query.refetch()}>{tr("Actualiser")}</Button>
      </div>
      {query.error && <Notice kind="error">{(query.error as Error).message}</Notice>}
      {d?.no_storage && <Notice kind="warn">{tr("Aucun stockage de sauvegarde configuré sur ce cluster.")}</Notice>}
      {d && !d.complete && <Notice kind="warn">{d.blind ? tr("Sauvegardes : lecture impossible (aucun stockage visible ou droits insuffisants). Aucune machine n'est déclarée sans sauvegarde.") : tr("Certains stockages n'ont pas pu être lus : la liste peut être fausse.")}
        {d.unreadable.map((u) => <span key={`${u.node}/${u.storage}`} className="block text-xs">{u.storage ? `${u.storage} · ` : ""}{u.node} : {tr(u.message)}</span>)}</Notice>}
      {query.isLoading ? <div className="panel h-24 animate-pulse" />
        : !d || d.blind ? null
        : d.items.length === 0 ? <div className="panel p-6 text-muted">{tr("Toutes les machines ({total}) ont une sauvegarde de moins de {days} j.", { total: d.total, days: d.days })}</div>
        : <div className="panel px-4 py-2"><p className="py-2 text-sm text-muted">{tr("{count} machine(s) sur {total}", { count: d.items.length, total: d.total })}</p><Guests items={d.items} /></div>}
      <p className="text-xs text-muted">{tr("L'âge vient des fichiers présents sur les stockages de sauvegarde. Les modèles sont ignorés. Pour être averti, crée une règle « Sauvegarde trop ancienne ou absente » dans Tâches › Alertes.")}</p>
    </section>
  );
}
