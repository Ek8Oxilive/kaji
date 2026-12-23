/** Tableau de bord : signale qu'au moins un nœud a des paquets à mettre à jour. Rien si tout est à jour ou si la liste est illisible. */
import { useNodeUpdates } from "../lib/updates";
import { tr } from "../lib/i18n";
import { Button, Notice } from "./ui";

export function UpdatesNotice({ connId, onOpen }: { connId: number | null; onOpen: () => void }) {
  const pending = (useNodeUpdates(connId).data ?? []).filter((n) => n.packages.length > 0);
  if (pending.length === 0) return null;
  return (
    <Notice kind="warn">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="font-medium">{tr("Mises à jour disponibles")}</p>
          <ul>{pending.map((n) => <li key={n.node}>{tr("{node} : {count} paquet(s)", { node: n.node, count: n.packages.length })}</li>)}</ul>
        </div>
        <Button variant="ghost" className="!px-3 !py-1.5" onClick={onOpen}>{tr("Voir les mises à jour")}</Button>
      </div>
    </Notice>
  );
}
