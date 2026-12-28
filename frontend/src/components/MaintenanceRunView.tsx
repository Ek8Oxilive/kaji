/** Suivi d'une maintenance : phase, état, barre de progression et une ligne par machine (statut, destination, détail). */
import type { MaintenanceRun } from "../lib/types/maintenance";
import { itemLabel, statusLabel } from "../lib/maintenance";
import { maintenanceReason } from "../lib/migration";
import { tr } from "../lib/i18n";

const DONE = new Set(["moved", "returned", "stayed", "failed"]);
const tone = (s: string) => s === "failed" ? "text-danger" : s === "migrating" ? "text-accent" : s === "pending" ? "text-muted" : s === "stayed" ? "text-warn" : "text-ok";

export function MaintenanceRunView({ run }: { run: MaintenanceRun }) {
  const done = run.items.filter((i) => DONE.has(i.status)).length, total = run.items.length;
  const ratio = total ? Math.round((done / total) * 100) : 100;
  return (
    <div className="space-y-2 text-sm">
      <p className="text-muted">
        {run.phase === "drain" ? tr("Évacuation du nœud") : tr("Retour des machines")} · {statusLabel(run.status)} · {tr("{done} sur {total}", { done, total })}
      </p>
      <div className="h-2 overflow-hidden rounded-full bg-surface2" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={ratio}>
        <div className="h-full bg-accent transition-all" style={{ width: `${ratio}%` }} />
      </div>
      <ul className="divide-y divide-line/60">{run.items.map((i) => (
        <li key={i.vmid} className="py-1.5">
          <span className="break-words font-medium">{i.name ?? `#${i.vmid}`}</span>{" "}<span className="text-muted">#{i.vmid} · {i.type === "qemu" ? "VM" : "LXC"}</span>
          <p className={tone(i.status)}>{itemLabel(i.status)}{i.target ? ` → ${i.target}` : ""}{i.detail ? <span className="break-words text-muted"> · {maintenanceReason(i.detail)}</span> : null}</p>
        </li>))}
      </ul>
    </div>
  );
}
