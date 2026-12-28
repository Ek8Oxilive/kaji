/** Aperçu d'une maintenance ou d'une sortie : blocage, avertissements, machines qui bougent et machines qui restent (avec la raison). */
import type { MaintenancePlan } from "../lib/types/maintenance";
import { modeLabel } from "../lib/maintenance";
import { maintenanceReason } from "../lib/migration";
import { tr } from "../lib/i18n";
import { Notice } from "./ui";

/** Machines qui bougent (une machine déjà chez elle a `mode` nul : rien à faire, on ne la liste pas). */
export const movers = (p: MaintenancePlan) => p.machines.filter((m) => !m.reason && m.mode);
export const stayers = (p: MaintenancePlan) => p.machines.filter((m) => m.reason);
/** Une machine en marche va bouger : coupure possible, case obligatoire. */
export const needsRunning = (p: MaintenancePlan) => movers(p).some((m) => m.running);
/** Une machine reste (hors modèles, que le serveur n'exige pas de confirmer) : case obligatoire. */
export const needsRemaining = (p: MaintenancePlan) => stayers(p).some((m) => !m.reason!.startsWith("modèle"));

export function MaintenancePlanView({ plan }: { plan: MaintenancePlan }) {
  const go = movers(plan), stay = stayers(plan);
  return (
    <div className="space-y-3 text-sm">
      {plan.blocked && <Notice kind="error">{tr(plan.blocked)}</Notice>}
      {plan.warnings.map((w, i) => <Notice key={i} kind="warn">{tr(w)}</Notice>)}
      {plan.machines.length === 0 && !plan.blocked && <p className="text-muted">{tr("Aucune machine sur ce nœud.")}</p>}
      {(plan.ha_rules?.length ?? 0) > 0 && <div>
        <p className="font-medium text-warn">{plan.ha_rules!.every((r) => r.mode === "disable") ? tr("Règles HA désactivées puis réactivées par Kaji ({count})", { count: plan.ha_rules!.length })
          : tr("Règles HA mises de côté puis remises par Kaji ({count})", { count: plan.ha_rules!.length })}</p>
        <ul className="divide-y divide-line/60">{plan.ha_rules!.map((r) => (
          <li key={r.rule} className="py-1.5">
            <span className="break-all font-mono">{r.rule}</span>
            <p className="break-words text-muted">{r.mode === "disable" ? tr("Désactivée") : tr("Limitée à {nodes}, sans priorité", { nodes: r.nodes.join(", ") })} · {tr("Machines concernées : {list}", { list: r.vmids.map((id) => { const m = plan.machines.find((x) => x.vmid === id); return m?.name ? `${m.name} (#${id})` : `#${id}`; }).join(", ") })}</p>
          </li>))}
        </ul>
      </div>}
      {go.length > 0 && <div>
        <p className="font-medium">{tr("Machines déplacées ({count})", { count: go.length })}</p>
        <ul className="divide-y divide-line/60">{go.map((m) => (
          <li key={m.vmid} className="py-1.5">
            <span className="break-words font-medium">{m.name ?? `#${m.vmid}`}</span>{" "}<span className="text-muted">#{m.vmid} · {m.type === "qemu" ? "VM" : "LXC"} → {m.target ?? tr("Automatique")}</span>
            <p className={m.running && m.mode === "restart" ? "text-warn" : "text-muted"}>{m.running ? tr("En marche") : tr("Arrêtée")}{m.mode ? ` · ${modeLabel(m.mode)}` : ""}{m.local_disks ? ` · ${tr("disques locaux copiés")}` : ""}</p>
          </li>))}
        </ul>
      </div>}
      {stay.length > 0 && <div>
        <p className="font-medium text-danger">{tr("Machines qui ne bougent pas ({count})", { count: stay.length })}</p>
        <ul className="divide-y divide-line/60">{stay.map((m) => (
          <li key={m.vmid} className="py-1.5">
            <span className="break-words font-medium">{m.name ?? `#${m.vmid}`}</span>{" "}<span className="text-muted">#{m.vmid} · {m.type === "qemu" ? "VM" : "LXC"} · {m.running ? tr("En marche") : tr("Arrêtée")}</span>
            <p className="break-words text-danger">{tr("Reste sur place : {reason}", { reason: maintenanceReason(m.reason!) })}</p>
          </li>))}
        </ul>
      </div>}
    </div>
  );
}
