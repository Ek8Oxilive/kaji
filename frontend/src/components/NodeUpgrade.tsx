/** Mise à jour d'un nœud dans son terminal : vérification des machines, session root@pam, confirmation. Page « Mises à jour » et mise à jour du cluster. */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import type { UpgradeCheck } from "../lib/types/mises-a-jour";
import { AdminTicketDialog } from "./AdminTicketDialog";
import { BlockerMigration } from "./BlockerMigration";
import { UpgradeConsole } from "./ConsoleTab";
import { useMaintenanceNode } from "../lib/maintenance";
import { NodeMaintenance } from "./NodeMaintenance";
import { Button, Notice } from "./ui";

/** Vérification et lancement pour un nœud. La liste des machines bloquantes vient du serveur, qui la revérifie au lancement. */
export function NodeUpgrade({ connId, node, onClose, inCluster }: { connId: number; node: string; onClose?: () => void; inCluster?: boolean }) {
  const [login, setLogin] = useState(false);
  const [typed, setTyped] = useState("");
  const [running, setRunning] = useState(false);
  const check = useQuery({
    queryKey: ["upgrade-check", connId, node], gcTime: 0, refetchInterval: running ? false : 10_000,
    queryFn: () => api<UpgradeCheck>(`/api/connections/${connId}/nodes/${encodeURIComponent(node)}/upgrade`),
  });
  const maintenance = useMaintenanceNode(connId);
  const c = check.data;
  const ready = !!c && c.root_session && c.blockers.length === 0;
  return (
    <div className="space-y-3 rounded-xl border border-line bg-surface2 p-3 text-sm">
      {!running && <>
        {check.isLoading && <p className="text-muted">{tr("Vérification des machines du nœud…")}</p>}
        {check.error && <Notice kind="error">{(check.error as Error).message}</Notice>}
        {c && c.blockers.length === 0 && <p className="text-ok">{c.root_session ? tr("Aucune machine en marche sur ce nœud.") : tr("Aucune machine en marche parmi celles que le jeton de Kaji voit : la vérification complète se fait avec root@pam.")}</p>}
        {c && <BlockerMigration connId={connId} node={node} blockers={c.blockers} onChanged={() => void check.refetch()} />}
        {!inCluster && maintenance === node && <NodeMaintenance connId={connId} node={node} online />}
        {c && !c.root_session && <div className="space-y-2">
          <p className="text-muted">{tr("Proxmox réserve la mise à jour d'un nœud au compte root@pam, par mot de passe (un jeton d'API ne suffit pas). Kaji ne garde pas le mot de passe.")}</p>
          <Button className="!px-3 !py-1.5" onClick={() => setLogin(true)}>{tr("Ouvrir une session root@pam…")}</Button>
        </div>}
        {ready && <label className="block text-xs text-muted">{tr("Retape le nom du nœud « {node} » pour confirmer", { node })}
          <input className="field mt-1" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" autoCapitalize="none" spellCheck={false} /></label>}
      </>}
      <p className="text-xs text-muted">{inCluster
        ? tr("Réponds aux questions d'apt, ne quitte pas cette page avant la fin, puis tape exit.")
        : tr("La mise à jour s'exécute dans un terminal du nœud : réponds aux questions d'apt, ne quitte pas cette page avant la fin, puis tape exit. Kaji ne redémarre jamais le nœud. Actualise la liste juste avant.")}</p>
      <UpgradeConsole connId={connId} node={node} ready={ready && typed === node} onRunning={setRunning} />
      {onClose && <Button variant="ghost" className="!px-3 !py-1.5" disabled={running} onClick={onClose}>{tr("Fermer")}</Button>}
      {login && <AdminTicketDialog connId={connId} onClose={() => setLogin(false)} onOpened={() => { setLogin(false); void check.refetch(); }} />}
    </div>
  );
}
