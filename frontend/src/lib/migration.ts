/** Ce qui empêche de migrer une machine, d'après les vérifications préalables : partagé par la fenêtre de migration et la page « Mises à jour ». */
import type { MigratePreflight } from "./api";
import { tr } from "./i18n";

export type Preflight = MigratePreflight & { local_cdroms?: string[]; bind_mounts?: string[]; devices?: string[]; ha_blocks?: Record<string, string[]> };

/** Blocage quel que soit le nœud de destination et l'état de la machine. */
export function hardBlock(p: Preflight): string | null {
  if (p.local_cdroms?.length) return tr("CD/DVD local monté ({p}) : éjecte-le avant de migrer.", { p: p.local_cdroms.join(", ") });
  if (p.bind_mounts?.length) return tr("Dossier de l'hôte monté dans le conteneur ({p}) : Proxmox ne peut pas le migrer.", { p: p.bind_mounts.join(", ") });
  return null;
}

/** `null` si la machine peut partir vers `target` avec la migration groupée, sinon la raison affichée. */
export function whyNot(p: Preflight, qemu: boolean, running: boolean, target: string, localDisks: boolean): string | null {
  const hard = hardBlock(p);
  if (hard) return hard;
  if (!p.allowed_nodes.length) return tr("Aucun nœud ne peut accueillir cette machine.");
  if (target && !p.allowed_nodes.includes(target)) {
    const why = p.not_allowed.find((n) => n.node === target)?.reasons.join(", ");
    return tr("{node} ne peut pas l'accueillir{p}", { node: target, p: why ? ` : ${why}` : "" });
  }
  if (qemu && running && p.local_resources.length) return tr("Périphérique local transmis à la VM ({p}) : arrête-la avant de migrer.", { p: p.local_resources.join(", ") });
  if (qemu && running && p.local_disks.length && !localDisks) return tr("Disque local : coche « Copier aussi les disques locaux ».");
  return null;
}
