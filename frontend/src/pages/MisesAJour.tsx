/** Page « Mises à jour » : par nœud, les paquets à installer, l'actualisation (`apt update`) et la mise à jour vérifiée par le serveur ; en tête, la mise à jour de Kaji. */
import { MaintenanceBadge } from "../components/MaintenanceBadge";
import { useMaintenanceNode } from "../lib/maintenance";
import { WitnessBadge } from "../components/WitnessBadge";
import { useWitness } from "../lib/useWitness";
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ClusterUpdate } from "../components/ClusterUpdate";
import { KajiUpdatePanel } from "../components/KajiUpdatePanel";
import { NodeMaintenance, StartMaintenanceButton } from "../components/NodeMaintenance";
import { NodeUpgrade } from "../components/NodeUpgrade";
import { Button, Notice } from "../components/ui";
import { api } from "../lib/api";
import { useActiveConnection } from "../lib/connection";
import { runTask } from "../lib/tasks";
import type { NodeUpdates } from "../lib/types/mises-a-jour";
import { useNodeUpdates } from "../lib/updates";
import { tr } from "../lib/i18n";

function NodeCardUpdates({ connId, n }: { connId: number; n: NodeUpdates }) {
  const qc = useQueryClient();
  const witness = useWitness(connId);
  const maintenance = useMaintenanceNode(connId);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [open, setOpen] = useState(false);
  const refresh = async () => {
    setBusy(true); setMsg(null);
    try {
      await runTask(connId, n.node, () => api(`/api/connections/${connId}/nodes/${encodeURIComponent(n.node)}/apt/update`, { method: "POST" }), tr("Actualisation"), 300);
      setMsg({ kind: "ok", text: tr("Liste des paquets actualisée.") });
    } catch (e) { setMsg({ kind: "error", text: (e as Error).message }); }
    setBusy(false);
    void qc.invalidateQueries({ queryKey: ["updates", connId] });
    void qc.invalidateQueries({ queryKey: ["node-system", connId, n.node] });
  };
  return (
    <section className="panel space-y-3 p-4" aria-label={n.node}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-lg font-semibold">{n.node}{witness.has(n.node) && <WitnessBadge />}{maintenance === n.node && <MaintenanceBadge />}</h2>
          <p className={`text-sm ${n.state === "ok" && n.packages.length === 0 ? "text-ok" : "text-muted"}`}>
            {n.state === "offline" ? tr("Nœud hors ligne.")
              : n.state === "forbidden" ? tr("Droit manquant pour lire les mises à jour (Sys.Modify sur /nodes).")
              : n.state === "error" ? tr("Lecture impossible.")
              : n.packages.length === 0 ? tr("Le nœud est à jour (selon la dernière actualisation).")
              : tr("{length} paquet(s) peuvent être mis à jour.", { length: n.packages.length })}
          </p>
        </div>
        {n.online && <div className="flex flex-wrap gap-2">
          <Button variant="ghost" className="!px-3 !py-1.5" disabled={busy} onClick={refresh}>{busy ? tr("Actualisation…") : tr("Actualiser la liste")}</Button>
          {!witness.has(n.node) && maintenance !== n.node && <StartMaintenanceButton connId={connId} node={n.node} online={n.online} variant="ghost" className="!px-3 !py-1.5" />}
          <Button className="!px-3 !py-1.5" disabled={open} onClick={() => setOpen(true)}>{tr("Mettre à jour le nœud…")}</Button>
        </div>}
      </div>
      {(!witness.has(n.node) || maintenance === n.node) && <NodeMaintenance connId={connId} node={n.node} online={n.online} compact />}
      {n.reboot_advised && <Notice kind="warn">{tr("Redémarrage conseillé : un noyau plus récent est installé que celui en marche.")}</Notice>}
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
      {open && <NodeUpgrade connId={connId} node={n.node} onClose={() => { setOpen(false); void qc.invalidateQueries({ queryKey: ["updates", connId] }); }} />}
      {n.packages.length > 0 && <ul className="max-h-96 divide-y divide-line/60 overflow-y-auto text-sm">
        {n.packages.map((p) => (
          <li key={p.package} className="grid gap-x-3 py-1.5 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
            <span className="break-all font-medium" title={p.title ?? undefined}>{p.package}</span>
            <span className="break-all text-muted">{p.from ?? "–"} → {p.to ?? "–"}</span>
          </li>
        ))}
      </ul>}
    </section>
  );
}

export function MisesAJour({ onGoConnections }: { onGoConnections: () => void }) {
  const { conns, active, id } = useActiveConnection();
  const q = useNodeUpdates(id);
  if (conns.isLoading) return <div className="panel mx-auto h-40 max-w-4xl animate-pulse" />;
  if (!active || id === null) return <div className="mx-auto max-w-4xl space-y-4"><KajiUpdatePanel /><Notice kind="error">{tr("Aucun cluster connecté.")}{" "}<button className="underline" onClick={onGoConnections}>{tr("Ajouter un cluster")}</button></Notice></div>;
  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">{tr("Mises à jour")}</h1>
        <p className="text-muted">{active.name}</p>
      </header>
      <KajiUpdatePanel />
      {q.error && <Notice kind="error">{(q.error as Error).message} — <button className="underline" onClick={() => q.refetch()}>{tr("réessayer")}</button></Notice>}
      {(q.data?.length ?? 0) > 1 && <ClusterUpdate key={id} connId={id} />}
      {q.isLoading ? <div className="panel h-40 animate-pulse" /> : (q.data ?? []).map((n) => <NodeCardUpdates key={`${id}/${n.node}`} connId={id} n={n} />)}
    </div>
  );
}
