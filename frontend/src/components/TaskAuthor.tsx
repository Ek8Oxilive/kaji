import type { TaskRow } from "../lib/types/taches";

import { tr } from "../lib/i18n";
const proxmoxUser = (t: TaskRow) => `${t.user ?? "–"}${t.token ? `!${t.token}` : ""}`;

/** Le compte de Kaji qui a lancé la tâche, en une ligne ; vide si Kaji ne le sait pas (tâche lancée dans Proxmox, par la HA…). */
export const authorName = (t: TaskRow) => (t.scheduled ? (t.kaji_user ? tr("{name} (planifiée)", { name: t.kaji_user }) : tr("Action planifiée")) : t.kaji_user ?? "");

/** Auteur d'une tâche : le compte de Kaji d'abord, l'utilisateur ou le jeton Proxmox en discret ; sans compte connu, l'utilisateur Proxmox seul. */
export function TaskAuthor({ t, inline = false }: { t: TaskRow; inline?: boolean }) {
  const name = authorName(t);
  const badge = t.by_kaji && <span className="ml-2 rounded-md border border-line px-1.5 py-0.5 text-[0.7rem]">{tr("Kaji")}</span>;
  if (!name) return <>{proxmoxUser(t)}{badge}</>;
  if (inline) return <><span className="font-medium text-fg">{name}</span> · {proxmoxUser(t)}</>;
  return <><span className="block font-medium text-fg">{name}</span><span className="block text-xs">{proxmoxUser(t)}</span></>;
}
