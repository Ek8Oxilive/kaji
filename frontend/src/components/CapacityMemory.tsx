/** Section « RAM si un nœud tombe » de la page Cluster : la RAM libre des autres nœuds suffit-elle à reprendre les machines (lecture seule). */
import { useQuery } from "@tanstack/react-query";
import { Notice } from "./ui";
import { WitnessBadge } from "./WitnessBadge";
import { api } from "../lib/api";
import { bytes } from "../lib/format";
import { tr } from "../lib/i18n";
import type { MemoryCapacity, MemoryFailure } from "../lib/types/capacite";

const signed = (n: number | null) => (n == null ? "–" : n < 0 ? `−${bytes(-n)}` : bytes(n));

function Failure({ f }: { f: MemoryFailure }) {
  const verdict = f.status === "ok" ? <span className="text-ok">{tr("Les autres nœuds peuvent reprendre les machines")}</span>
    : f.status === "short" ? <span className="text-danger">{tr("RAM insuffisante : il manquerait {b}", { b: bytes(Math.abs(f.remaining ?? 0)) })}</span>
    : f.status === "no_survivor" ? <span className="text-danger">{tr("Aucun autre nœud pour reprendre les machines")}</span>
    : <span className="text-muted">{tr("Calcul impossible : mémoire d'un nœud illisible")}</span>;
  return (
    <div className="panel min-w-0 space-y-2 p-4">
      <h3 className="truncate font-mono font-semibold">{tr("Si {node} tombe", { node: f.node })}</h3>
      <p className="text-sm font-medium">{verdict}</p>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-sm">
        <dt className="text-muted">{tr("Machines démarrées")}</dt><dd className="text-right tabular-nums">{f.guests}</dd>
        <dt className="text-muted">{tr("RAM à reprendre")}</dt><dd className="text-right tabular-nums">{bytes(f.needed)}</dd>
        <dt className="text-muted">{tr("RAM libre ailleurs")}</dt><dd className="text-right tabular-nums">{bytes(f.free)}</dd>
        <dt className="text-muted">{tr("Reste")}</dt><dd className={`text-right tabular-nums ${f.remaining != null && f.remaining < 0 ? "text-danger" : ""}`}>{signed(f.remaining)}</dd>
        <dt className="text-muted">{tr("Reste en RAM allouée")}</dt><dd className={`text-right tabular-nums ${f.remaining_allocated != null && f.remaining_allocated < 0 ? "text-warn" : ""}`}>{signed(f.remaining_allocated)}</dd>
      </dl>
      {f.remaining_allocated != null && f.remaining_allocated < 0 && <p className="text-xs text-warn">{tr("Surallocation : les machines démarrées se sont vu allouer plus de RAM que n'en ont les autres nœuds.")}</p>}
      {f.unplaced.length > 0 && (
        <div className="text-xs">
          <p className="text-muted">{tr("Machines sans place ailleurs :")}</p>
          <ul className="mt-1 flex flex-wrap gap-1.5">{f.unplaced.map((u) => <li key={u.vmid} className="max-w-full truncate rounded-full border border-line bg-surface2 px-2 py-0.5">{u.vmid}{u.name ? ` · ${u.name}` : ""}</li>)}</ul>
        </div>
      )}
    </div>
  );
}

export function CapacityMemory({ connId }: { connId: number }) {
  const q = useQuery({ queryKey: ["capacity-memory", connId], queryFn: () => api<MemoryCapacity>(`/api/connections/${connId}/capacity/memory`), staleTime: 30_000 });
  const d = q.data;
  const witnesses = d?.nodes.filter((n) => n.witness) ?? [];
  const offline = d?.nodes.filter((n) => !n.online && !n.witness) ?? [];
  return (
    <section className="space-y-3" aria-label={tr("RAM si un nœud tombe")}>
      <h2 className="text-lg font-semibold">{tr("RAM si un nœud tombe")}</h2>
      {q.isLoading && <div className="panel h-24 animate-pulse" />}
      {q.error && <Notice kind="error">{(q.error as Error).message} — <button className="underline" onClick={() => q.refetch()}>{tr("réessayer")}</button></Notice>}
      {d && d.failures.length === 0 && <p className="text-sm text-muted">{tr("Aucun nœud en ligne à simuler.")}</p>}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">{d?.failures.map((f) => <Failure key={f.node} f={f} />)}</div>
      {witnesses.length > 0 && <p className="text-sm text-muted">{tr("Nœuds témoins, non comptés (vote seulement) :")} {witnesses.map((n) => <span key={n.node} className="mr-2 font-mono">{n.node}<WitnessBadge /></span>)}</p>}
      {offline.length > 0 && <p className="text-sm text-warn">{tr("Nœuds hors ligne, non comptés : {nodes}", { nodes: offline.map((n) => n.node).join(", ") })}</p>}
      <p className="text-xs text-muted">{tr("Calcul de mémoire seule : il ne vérifie ni le quorum, ni le stockage partagé, ni les règles HA.")}</p>
    </section>
  );
}
