/** Section « Maintenance » de la page d'un nœud (et, en version `compact`, de sa carte dans « Mises à jour ») : état de la maintenance de la connexion (une seule à la fois), suivi en direct,
 *  boutons Arrêter / Reprendre / Sortir / Quitter, résumé de la dernière. Un compte non administrateur ne voit que l'état. */
import { useEffect, useRef, useState } from "react";
import { tr } from "../lib/i18n";
import { maintenanceApi, statusLabel, useMaintenance, useRefreshMaintenance } from "../lib/maintenance";
import { nodeHash } from "../lib/route";
import { useClusterUpdateLive } from "../lib/clusterUpdate";
import type { MaintenanceRun } from "../lib/types/maintenance";
import { CloseMaintenanceDialog, RestoreMaintenanceDialog, ResumeMaintenanceDialog, StartMaintenanceDialog } from "./MaintenanceDialogs";
import { MaintenanceRunView } from "./MaintenanceRunView";
import { Button, Notice } from "./ui";

type Dialog = "resume" | "restore" | "close" | null;

/** Pourquoi une maintenance ne peut pas être lancée sur ce nœud (`null` : elle peut). Le serveur refuse les mêmes cas. */
function useStartRefusal(connId: number, online: boolean): string | null {
  const { run } = useMaintenance(connId);
  const updating = useClusterUpdateLive(connId);
  if (!online) return tr("Nœud hors ligne : maintenance impossible.");
  if (updating) return tr("La mise à jour du cluster est en cours : elle gère la maintenance elle-même.");
  return run ? tr("Une maintenance est déjà ouverte sur {node} : termine-la d'abord.", { node: run.node }) : null;
}

/** « Mettre en maintenance… » et sa fenêtre (aperçu, cases, nom retapé). Grisé si le nœud est hors ligne, si une maintenance est déjà ouverte ou si
 *  la mise à jour du cluster est en cours. Rien pour un compte non administrateur. */
export function StartMaintenanceButton({ connId, node, online, className, variant = "primary" }: { connId: number; node: string; online: boolean; className?: string; variant?: "primary" | "ghost" }) {
  const { isAdmin, isLoading, error } = useMaintenance(connId);
  const why = useStartRefusal(connId, online);
  const refresh = useRefreshMaintenance(connId);
  const [open, setOpen] = useState(false);
  if (!isAdmin) return null;
  return <>
    <Button className={className} variant={variant} title={why ?? undefined} disabled={!!why || isLoading || !!error} aria-label={tr("Mettre « {node} » en maintenance", { node })} onClick={() => setOpen(true)}>{tr("Mettre en maintenance…")}</Button>
    {open && <StartMaintenanceDialog connId={connId} node={node} onClose={() => setOpen(false)} onDone={() => { setOpen(false); refresh(); }} />}
  </>;
}

/** `compact` : la maintenance ouverte sur ce nœud, sinon la raison d'un bouton grisé (le bouton de départ est à part, dans la carte). */
export function NodeMaintenance({ connId, node, online, compact }: { connId: number; node: string; online: boolean; compact?: boolean }) {
  const { run, last, isAdmin, error, isLoading } = useMaintenance(connId);
  const updating = useClusterUpdateLive(connId), refusal = useStartRefusal(connId, online);
  const refresh = useRefreshMaintenance(connId);
  const [dialog, setDialog] = useState<Dialog>(null);
  const [stopping, setStopping] = useState(false), [problem, setProblem] = useState<string | null>(null);
  // Les machines changent de nœud pendant la maintenance : on relit les listes à chaque changement d'état.
  const seen = useRef<string>("");
  useEffect(() => { const k = run ? `${run.id}:${run.status}:${run.phase}` : "none"; if (seen.current && seen.current !== k) refresh(); seen.current = k; });

  const done = (_: MaintenanceRun) => { setDialog(null); setProblem(null); refresh(); };
  const stop = async () => {
    if (!run) return;
    setStopping(true); setProblem(null);
    try { await maintenanceApi.stop(connId, run.id); refresh(); } catch (e) { setProblem((e as Error).message); }
    setStopping(false);
  };

  if (compact && run?.node !== node) return isAdmin && online && refusal ? <p className="text-xs text-muted">{refusal}</p> : null;
  if (isLoading) return <div className="panel h-16 animate-pulse" />;
  const mine = run && run.node === node;
  const idle = !!run && run.status !== "running";
  return (
    <section className={compact ? "space-y-3 rounded-xl border border-line bg-surface2 p-3" : "panel space-y-3 p-4"} aria-label={tr("Maintenance")}>
      <h3 className="font-semibold">{tr("Maintenance du nœud")}</h3>
      {error && <Notice kind="error">{error.message}</Notice>}
      {problem && <Notice kind="error">{problem}</Notice>}

      {!run && <>
        <p className="text-sm text-muted">{tr("Déplace les machines vers les autres nœuds avant une mise à jour ou un arrêt, puis les remet ensuite.")}</p>
        <StartMaintenanceButton connId={connId} node={node} online={online} className="w-full sm:w-auto" />
        {isAdmin && refusal && <p className="text-xs text-muted">{refusal}</p>}
      </>}

      {run && !mine && <Notice kind="warn">{tr("Une maintenance est déjà ouverte sur le nœud")}{" "}<a className="underline" href={nodeHash(run.node)}>{run.node}</a>{tr(" : il n'y en a qu'une à la fois par cluster. Termine-la d'abord.")}</Notice>}

      {run && mine && <>
        <MaintenanceRunView run={run} />
        {run.error && <Notice kind="error">{run.error}</Notice>}
        {run.status === "running" && run.stop_requested && <p className="text-sm text-warn" role="status">{tr("Arrêt demandé : la migration en cours est annulée.")}</p>}
        {isAdmin && updating && <p className="text-xs text-muted">{tr("La mise à jour du cluster est en cours : elle gère la maintenance elle-même.")}</p>}
        {isAdmin && !updating && run.status === "running" && <Button variant="danger" className="w-full !py-3 text-base font-semibold" disabled={stopping || run.stop_requested} onClick={stop}>{stopping ? "…" : tr("Arrêter immédiatement")}</Button>}
        {isAdmin && !updating && idle && <div className="flex flex-wrap gap-2">
          {run.status !== "ok" && <Button onClick={() => setDialog("resume")}>{tr("Reprendre")}</Button>}
          {!(run.phase === "restore" && run.status === "ok") && <Button variant="ghost" onClick={() => setDialog("restore")}>{tr("Sortir de la maintenance…")}</Button>}
          <Button variant="ghost" onClick={() => setDialog("close")}>{tr("Quitter sans remettre…")}</Button>
        </div>}
        {!isAdmin && <p className="text-xs text-muted">{tr("Lecture seule : seul un administrateur peut agir.")}</p>}
      </>}

      {last && !run && <details className="text-sm">
        <summary className="cursor-pointer text-muted">{tr("Dernière maintenance : {node} · {status} · {date}", { node: last.node, status: statusLabel(last.status), date: last.created_at.slice(0, 16).replace("T", " ") })}</summary>
        <div className="mt-2"><MaintenanceRunView run={last} />{last.error && <p className="mt-1 break-words text-danger">{last.error}</p>}</div>
      </details>}

      {run && dialog === "resume" && <ResumeMaintenanceDialog connId={connId} run={run} onClose={() => setDialog(null)} onDone={done} />}
      {run && dialog === "restore" && <RestoreMaintenanceDialog connId={connId} node={node} run={run} onClose={() => setDialog(null)} onDone={done} />}
      {run && dialog === "close" && <CloseMaintenanceDialog connId={connId} node={node} run={run} onClose={() => setDialog(null)} onDone={done} />}
    </section>
  );
}
