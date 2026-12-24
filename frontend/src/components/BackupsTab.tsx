import { useQuery } from "@tanstack/react-query";
import { api, type Guest } from "../lib/api";
import { bytes } from "../lib/format";
import type { Backup } from "../lib/types/sauvegardes";
import { LastTest } from "./RestoreTestNotice";
import { Notice } from "./ui";

import { tr, locale } from "../lib/i18n";
const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" }) : "–");

/**
 * Onglet « Sauvegardes » de la page Machine : lecture seule. Cherche les sauvegardes de cette machine sur les stockages du
 * nœud où elle se trouve (celles d'un stockage local d'un autre nœud n'apparaissent pas). Lancer, restaurer ou supprimer
 * une sauvegarde : page « Sauvegardes » (ticket M5-6).
 */
export function BackupsTab({ connId, guest }: { connId: number; guest: Guest }) {
  const base = `/api/connections/${connId}/nodes/${encodeURIComponent(guest.node)}`;
  const q = useQuery({
    queryKey: ["guest-backups", connId, guest.node, guest.vmid],
    queryFn: async () => {
      const stores = await api<{ storage: string }[]>(`${base}/storages?content=backup`);
      const lists = await Promise.all(stores.map((s) =>
        api<Backup[]>(`${base}/storage/${encodeURIComponent(s.storage)}/backups?vmid=${guest.vmid}`)
          .then((rows) => rows.map((r) => ({ ...r, storage: s.storage })))));
      return lists.flat().sort((a, b) => (b.ctime ?? 0) - (a.ctime ?? 0));
    },
    staleTime: 15_000,
  });

  if (q.isLoading) return <div className="space-y-2">{[0, 1, 2].map((i) => <div key={i} className="h-10 animate-pulse rounded-xl bg-surface2" />)}</div>;
  if (q.error) return <Notice kind="error">{(q.error as Error).message} — <button className="underline" onClick={() => q.refetch()}>{tr("réessayer")}</button></Notice>;
  const rows = q.data ?? [];
  if (rows.length === 0) return <div className="rounded-xl border border-line bg-surface2 p-6 text-muted">{tr("Aucune sauvegarde de cette machine sur les stockages du nœud {node}.", { node: guest.node })}</div>;
  return (
    <div className="space-y-2">
      {guest.type === "qemu" && <p className="text-sm"><LastTest connId={connId} vmid={guest.vmid} none /></p>}
      <div className="overflow-x-auto rounded-xl border border-line">
        <table className="w-full min-w-[34rem] text-sm">
          <thead>
            <tr className="border-b border-line text-left text-xs text-muted">
              <th scope="col" className="px-4 py-2 font-normal">{tr("Date")}</th><th scope="col" className="px-4 py-2 font-normal">{tr("Stockage")}</th>
              <th scope="col" className="px-4 py-2 font-normal">{tr("Format")}</th><th scope="col" className="px-4 py-2 text-right font-normal">{tr("Taille")}</th>
              <th scope="col" className="px-4 py-2 font-normal">{tr("Notes")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((b) => (
              <tr key={b.volid} className="border-b border-line/60 last:border-0">
                <td className="whitespace-nowrap px-4 py-2" title={b.name}>{when(b.date)}</td>
                <td className="px-4 py-2 text-muted">{b.storage}</td>
                <td className="px-4 py-2 text-muted">{b.format ?? "–"}</td>
                <td className="px-4 py-2 text-right tabular-nums">{bytes(b.size)}</td>
                <td className="max-w-xs truncate px-4 py-2 text-muted">{b.protected ? tr("Protégée") : ""}{b.protected && b.notes ? " · " : ""}{b.notes}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted">{tr("Sauvegardes des stockages du nœud {node} uniquement. Pour lancer, restaurer ou supprimer une sauvegarde :", { node: guest.node })}{" "}<a href="#/backups" className="underline">{tr("page « Sauvegardes »")}</a>.</p>
    </div>
  );
}
