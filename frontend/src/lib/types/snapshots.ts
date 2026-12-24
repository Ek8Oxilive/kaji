/** `GET /old-snapshots` (docs/api/vieux-snapshots.md). `state` : volume d'état mémoire, seule taille que Proxmox donne ; `null` : taille inconnue. */
type GuestRow = { vmid: number; type: "qemu" | "lxc"; name: string; node: string | null };
export type OldSnapshot = GuestRow & { node: string; snapshot: string; date: string | null; age_days: number; vmstate: boolean; state: { bytes: number; kind: "used" | "allocated" } | null };
export type OldSnapshots = {
  days: number; total: number; read: number; items: OldSnapshot[]; undated: (GuestRow & { node: string; snapshot: string })[];
  complete: boolean; blind: boolean; hidden: boolean; unreadable: (GuestRow & { message: string })[];
};
