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

const HA_NODE = /la HA bloque ce nœud \(([^,]+), règle d'affinité de nœud\)/;
const HA_RES = /la HA bloque ce nœud \(([^,]+), règle d'affinité entre ressources\)/;

/** Une raison de refus du serveur, traduite (certaines portent le nom d'une ressource HA ou d'un stockage). */
function oneReason(r: string): string {
  let m = HA_NODE.exec(r);
  if (m) return tr("la HA bloque ce nœud ({sid}, règle d'affinité de nœud)", { sid: m[1] });
  m = HA_RES.exec(r);
  if (m) return tr("la HA bloque ce nœud ({sid}, règle d'affinité entre ressources)", { sid: m[1] });
  m = /^stockage indisponible : (.+)$/.exec(r);
  if (m) return tr("stockage indisponible : {st}", { st: m[1] });
  return tr(r);
}

export const reasonList = (reasons: string[]) => reasons.map(oneReason).join(", ");

/** Quoi faire quand la HA est la cause ; `null` sinon. */
export function haHint(text: string): string | null {
  if (HA_NODE.test(text)) return tr("La règle HA se modifie dans la page HA : ajoute le nœud à la règle, ou retire la machine de la règle.");
  if (HA_RES.test(text)) return tr("La règle HA se modifie dans la page HA : change ou retire la règle d'affinité entre ressources.");
  return null;
}

/** Raison d'une machine en maintenance, traduite ; celles « sans destination » détaillent les refus nœud par nœud. */
export function maintenanceReason(reason: string): string {
  const [head, ...rest] = reason.split(" — ");
  if (!rest.length) return tr(reason);
  const nodes = rest.join(" — ").split(" · ").map((part) => {
    const [node, ...why] = part.split(" : ");
    return `${node} : ${reasonList(why.join(" : ").split(" ; "))}`;
  });
  const hint = haHint(reason);
  return `${tr(head)} — ${nodes.join(" · ")}${hint ? `. ${hint}` : ""}`;
}

/** `null` si la machine peut partir vers `target` avec la migration groupée, sinon la raison affichée. */
export function whyNot(p: Preflight, qemu: boolean, running: boolean, target: string, localDisks: boolean): string | null {
  const hard = hardBlock(p);
  if (hard) return hard;
  const refused = p.not_allowed.find((n) => n.node === target)?.reasons;
  if (target && !p.allowed_nodes.includes(target) && refused?.length) {
    const why = tr("{node} ne peut pas l'accueillir{p}", { node: target, p: ` : ${reasonList(refused)}` });
    const hint = haHint(refused.join(", "));
    return hint ? `${why}. ${hint}` : why;
  }
  if (!p.allowed_nodes.length) return tr("Aucun nœud ne peut accueillir cette machine.");
  if (target && !p.allowed_nodes.includes(target)) return tr("{node} ne peut pas l'accueillir{p}", { node: target, p: "" });
  if (qemu && running && p.local_resources.length) return tr("Périphérique local transmis à la VM ({p}) : arrête-la avant de migrer.", { p: p.local_resources.join(", ") });
  if (qemu && running && p.local_disks.length && !localDisks) return tr("Disque local : coche « Copier aussi les disques locaux ».");
  return null;
}
