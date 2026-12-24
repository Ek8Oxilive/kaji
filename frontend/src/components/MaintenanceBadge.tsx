import { tr } from "../lib/i18n";

/** Marque d'un nœud en maintenance, à côté de son nom (même principe que le badge « témoin »). */
export function MaintenanceBadge() {
  return <span className="ml-2 inline-block rounded bg-accent/15 px-1.5 py-0.5 align-middle font-sans text-xs font-normal text-accent" title={tr("Nœud en maintenance : ses machines ont été déplacées")}>{tr("en maintenance")}</span>;
}
