import { useQuery } from "@tanstack/react-query";
import { api, type Guest } from "./api";

/**
 * Noms des machines pour les écrans qui les désignent par leur identifiant (`vm:100`, `ct:200`, ou vmid seul).
 * La liste vient de `…/guests`, déjà filtrée par le serveur (droits Proxmox, périmètre du compte) : une machine qui n'y est pas garde son identifiant seul.
 */
export function useGuestNames(connId: number | null) {
  const guests = useQuery({ queryKey: ["guests", connId], queryFn: () => api<Guest[]>(`/api/connections/${connId}/guests`), enabled: connId !== null, staleTime: 10_000 });
  const sidOf = (g: Guest) => `${g.type === "lxc" ? "ct" : "vm"}:${g.vmid}`;
  const names = new Map((guests.data ?? []).flatMap((g) => (g.name ? [[sidOf(g), g.name] as const] : [])));
  /** « nom · vm:100 », ou l'identifiant seul. */
  const label = (sid: string) => { const n = names.get(sid); return n ? `${n} ·\u00a0${sid}` : sid; };
  return {
    label,
    /** Même chose à partir du vmid seul (jobs de réplication). */
    vmidLabel: (vmid: number) => { const g = (guests.data ?? []).find((x) => x.vmid === vmid); return g?.name ? label(sidOf(g)) : String(vmid); },
    /** Nomme les identifiants cités dans un message du serveur. */
    inText: (text: string) => text.replace(/\b(?:vm|ct):\d+\b/g, label),
  };
}
