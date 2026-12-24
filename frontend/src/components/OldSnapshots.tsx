/** Onglet « Vieux snapshots » de la page Sauvegardes (#638) : lecture seule, cartes empilées lisibles sur mobile ; la suppression se fait dans l'onglet Snapshots de la machine. */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { bytes } from "../lib/format";
import { locale, tr } from "../lib/i18n";
import { guestHash } from "../lib/route";
import type { OldSnapshot, OldSnapshots } from "../lib/types/snapshots";
import { Button, Notice } from "./ui";

const KEY = "kaji.snapshotDays";
const valid = (n: number) => Number.isInteger(n) && n >= 1 && n <= 365;
const saved = () => { try { const n = Number(localStorage.getItem(KEY)); return valid(n) ? n : 30; } catch { return 30; } };
const machine = (g: { type: string; vmid: number; node: string | null }) => `${g.type === "qemu" ? "VM" : "LXC"} #${g.vmid}${g.node ? ` · ${g.node}` : ""}`;
const link = "text-accent underline-offset-2 hover:underline";

/** Proxmox ne donne pas la place prise par les disques d'un snapshot : on le dit, on n'estime rien. */
function size(s: OldSnapshot) {
  if (!s.state) return s.vmstate ? tr("Avec mémoire · taille inconnue") : tr("Taille inconnue");
  const v = { size: bytes(s.state.bytes) };
  return s.state.kind === "used" ? tr("État mémoire : {size} occupés · disques : taille inconnue", v) : tr("État mémoire : {size} réservés · disques : taille inconnue", v);
}

export function OldSnapshotsPanel({ connId }: { connId: number }) {
  const [days, setDays] = useState(saved);
  const [draft, setDraft] = useState(String(days));
  const query = useQuery({ queryKey: ["old-snapshots", connId, days], staleTime: 60_000, queryFn: () => api<OldSnapshots>(`/api/connections/${connId}/old-snapshots?days=${days}`) });
  const d = query.data;
  const commit = () => {
    const n = Number(draft);
    if (!valid(n)) { setDraft(String(days)); return; }
    setDays(n);
    try { localStorage.setItem(KEY, String(n)); } catch { /* ignoré */ }
  };
  return (
    <section className="space-y-3" aria-label={tr("Vieux snapshots")}>
      <form className="flex flex-wrap items-end justify-between gap-3" onSubmit={(e) => { e.preventDefault(); commit(); }}>
        <label className="block text-xs text-muted">{tr("Plus vieux que (jours)")}
          <input className="field mt-1 block !w-32" inputMode="numeric" value={draft} autoComplete="off" enterKeyHint="done" onChange={(e) => setDraft(e.target.value.trim())} onBlur={commit} /></label>
        <Button type="button" variant="ghost" className="!px-3 !py-1.5" disabled={query.isFetching} onClick={() => query.refetch()}>{tr("Actualiser")}</Button>
      </form>
      {query.error && <Notice kind="error">{(query.error as Error).message}</Notice>}
      {d && !d.complete && (
        <Notice kind="warn">
          <p className="font-medium">{d.blind ? tr("Lecture impossible : on ne peut pas dire s'il y a de vieux snapshots.")
            : d.unreadable.length > 0 ? tr("Lecture impossible pour {count} machine(s) sur {total} : la liste est incomplète.", { count: d.unreadable.length, total: d.total })
            : tr("La liste est peut-être incomplète.")}</p>
          {d.hidden && <p className="text-xs">{tr("Le jeton Proxmox ne voit peut-être pas toutes les machines (droit VM.Audit absent sur /vms).")}</p>}
          {d.unreadable.length > 0 && <ul className="mt-1 max-h-40 overflow-y-auto text-xs">{d.unreadable.map((u) => <li key={u.vmid}>{u.name || "–"} ({machine(u)}) : {tr(u.message)}</li>)}</ul>}
        </Notice>)}
      {query.isLoading ? <div className="panel h-24 animate-pulse" />
        : !d || d.blind ? null
        : d.items.length === 0 ? <div className="panel p-6 text-muted">{tr("Aucun snapshot de plus de {days} j sur les {read} machine(s) lues.", { days: d.days, read: d.read })}</div>
        : (
          <div className="panel px-4 py-2">
            <p className="py-2 text-sm text-muted">{tr("{count} snapshot(s) de plus de {days} j, sur {guests} machine(s)", { count: d.items.length, days: d.days, guests: new Set(d.items.map((i) => i.vmid)).size })}</p>
            <ul className="divide-y divide-line/60">
              {d.items.map((s) => (
                <li key={`${s.vmid}/${s.snapshot}`} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 py-2 text-sm">
                  <div className="min-w-0">
                    <p className="break-words font-medium">{s.snapshot}</p>
                    <p className="break-words text-xs text-muted">{s.name || "–"} · {machine(s)}</p>
                    <p className="text-xs text-muted">{size(s)}</p>
                  </div>
                  <div className="sm:text-right">
                    <p><span className="text-warn">{tr("{days} j", { days: s.age_days })}</span>{s.date && <span className="text-xs text-muted"> · {new Date(s.date).toLocaleString(locale(), { dateStyle: "medium", timeStyle: "short" })}</span>}</p>
                    <a className={`text-xs ${link}`} href={guestHash({ node: s.node, type: s.type, vmid: s.vmid }, "snapshots")}>{tr("Voir les snapshots de la machine")}</a>
                  </div>
                </li>))}
            </ul>
          </div>)}
      {d && d.undated.length > 0 && (
        <div className="panel p-3 text-sm text-muted">
          <p>{tr("{count} snapshot(s) sans date chez Proxmox : âge inconnu, non comptés.", { count: d.undated.length })}</p>
          <ul className="mt-1 max-h-40 overflow-y-auto text-xs">{d.undated.map((u, i) => <li key={i}><a className={link} href={guestHash({ node: u.node, type: u.type, vmid: u.vmid }, "snapshots")}>{u.snapshot}</a> · {u.name || "–"} ({machine(u)})</li>)}</ul>
        </div>)}
      <p className="text-xs text-muted">{tr("Proxmox ne donne pas la place prise par les disques d'un snapshot, seulement celle de son état mémoire. Kaji ne supprime rien tout seul : la suppression se fait dans la page de la machine. Pour être averti, crée une règle « Snapshot trop ancien » dans Tâches › Alertes.")}</p>
    </section>
  );
}
