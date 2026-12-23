import { tr } from "../lib/i18n";

/** Marque d'un nœud témoin, partout où le nœud est nommé. */
export function WitnessBadge() {
  return <span className="ml-2 inline-block rounded bg-warn/15 px-1.5 py-0.5 align-middle font-sans text-xs font-normal text-warn" title={tr("Vote seulement : Kaji n'y place aucune machine")}>{tr("témoin")}</span>;
}
