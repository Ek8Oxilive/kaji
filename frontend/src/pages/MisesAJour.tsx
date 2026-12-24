/** Page « Mises à jour » : par nœud, les paquets à installer, l'actualisation (`apt update`) et la mise à jour vérifiée par le serveur. */
import { MaintenanceBadge } from "../components/MaintenanceBadge";
import { useMaintenanceNode } from "../lib/maintenance";
import { WitnessBadge } from "../components/WitnessBadge";
import { useWitness } from "../lib/useWitness";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { AdminTicketDialog } from "../components/AdminTicketDialog";
import { BlockerMigration } from "../components/BlockerMigration";
import { UpgradeConsole } from "../components/ConsoleTab";
import { Button, Notice } from "../components/ui";
import { api } from "../lib/api";
import { useActiveConnection } from "../lib/connection";
import { runTask } from "../lib/tasks";
import type { NodeUpdates, UpgradeCheck } from "../lib/types/mises-a-jour";
import { useNodeUpdates } from "../lib/updates";
import { tr } from "../lib/i18n";

/** Vérification et lancement pour un nœud. La liste des machines bloquantes vient du serveur, qui la revérifie au lancement. */
function Upgrade({ connId, node, onClose }: { connId: number; node: string; onClose: () => void }) {
  const [login, setLogin] = useState(false);
  const [typed, setTyped] = useState("");
  const [running, setRunning] = useState(false);
  const check = useQuery({
    queryKey: ["upgrade-check", connId, node], gcTime: 0, refetchInterval: running ? false : 10_000,
    queryFn: () => api<UpgradeCheck>(`/api/connections/${connId}/nodes/${encodeURIComponent(node)}/upgrade`),
  });
  const c = check.data;
  const ready = !!c && c.root_session && c.blockers.length === 0;
  return (
    <div className="space-y-3 rounded-xl border border-line bg-surface2 p-3 text-sm">
      {!running && <>
        {check.isLoading && <p className="text-muted">{tr("Vérification des machines du nœud…")}</p>}
        {check.error && <Notice kind="error">{(check.error as Error).message}</Notice>}
        {c && c.blockers.length === 0 && <p className="text-ok">{c.root_session ? tr("Aucune machine en marche sur ce nœud.") : tr("Aucune machine en marche parmi celles que le jeton de Kaji voit : la vérification complète se fait avec root@pam.")}</p>}
        {c && <BlockerMigration connId={connId} node={node} blockers={c.blockers} onChanged={() => void check.refetch()} />}
        {c && !c.root_session && <div className="space-y-2">
          <p className="text-muted">{tr("Proxmox réserve la mise à jour d'un nœud au compte root@pam, par mot de passe (un jeton d'API ne suffit pas). Kaji ne garde pas le mot de passe.")}</p>
          <Button className="!px-3 !py-1.5" onClick={() => setLogin(true)}>{tr("Ouvrir une session root@pam…")}</Button>
        </div>}
        {ready && <label className="block text-xs text-muted">{tr("Retape le nom du nœud « {node} » pour confirmer", { node })}
          <input className="field mt-1" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" autoCapitalize="none" spellCheck={false} /></label>}
      </>}
      <p className="text-xs text-muted">{tr("La mise à jour s'exécute dans un terminal du nœud : réponds aux questions d'apt, ne quitte pas cette page avant la fin, puis tape exit. Kaji ne redémarre jamais le nœud. Actualise la liste juste avant.")}</p>
      <UpgradeConsole connId={connId} node={node} ready={ready && typed === node} onRunning={setRunning} />
      <Button variant="ghost" className="!px-3 !py-1.5" disabled={running} onClick={onClose}>{tr("Fermer")}</Button>
      {login && <AdminTicketDialog connId={connId} onClose={() => setLogin(false)} onOpened={() => { setLogin(false); void check.refetch(); }} />}
    </div>
  );
}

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
          <Button className="!px-3 !py-1.5" disabled={open} onClick={() => setOpen(true)}>{tr("Mettre à jour le nœud…")}</Button>
        </div>}
      </div>
      {n.reboot_advised && <Notice kind="warn">{tr("Redémarrage conseillé : un noyau plus récent est installé que celui en marche.")}</Notice>}
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
      {open && <Upgrade connId={connId} node={n.node} onClose={() => { setOpen(false); void qc.invalidateQueries({ queryKey: ["updates", connId] }); }} />}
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
  if (!active || id === null) return <div className="mx-auto max-w-4xl"><Notice kind="error">{tr("Aucun cluster connecté.")}{" "}<button className="underline" onClick={onGoConnections}>{tr("Ajouter un cluster")}</button></Notice></div>;
  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">{tr("Mises à jour")}</h1>
        <p className="text-muted">{active.name}</p>
      </header>
      {q.error && <Notice kind="error">{(q.error as Error).message} — <button className="underline" onClick={() => q.refetch()}>{tr("réessayer")}</button></Notice>}
      {q.isLoading ? <div className="panel h-40 animate-pulse" /> : (q.data ?? []).map((n) => <NodeCardUpdates key={`${id}/${n.node}`} connId={id} n={n} />)}
    </div>
  );
}
