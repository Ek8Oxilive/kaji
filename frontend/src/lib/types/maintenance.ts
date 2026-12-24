/** Types du mode maintenance d'un nœud (`/api/connections/{id}/maintenance`) : plan d'aperçu, maintenance en cours ou close, ses machines. */
export type MaintenanceMode = "live" | "restart" | "offline";
export type MaintenancePhase = "drain" | "restore";
export type MaintenanceStatus = "running" | "ok" | "stopped" | "failed" | "interrupted";
export type MaintenanceItemStatus = "pending" | "migrating" | "moved" | "returned" | "stayed" | "failed";

export type MaintenancePlanMachine = {
  vmid: number; type: "qemu" | "lxc"; name: string | null; running: boolean;
  target: string | null; mode: MaintenanceMode | null;
  reason: string | null;                       // non null : la machine NE BOUGE PAS
  local_disks: boolean;
};

/** Aperçu (`dry_run`) : rien n'est lancé. `blocked` non null : l'action est impossible. */
export type MaintenancePlan = { node: string; dry_run: true; blocked: string | null; warnings: string[]; machines: MaintenancePlanMachine[] };

export type MaintenanceItem = {
  vmid: number; type: "qemu" | "lxc"; name: string | null; was_running: boolean; origin: string;
  target: string | null; status: MaintenanceItemStatus; detail: string | null;
};

export type MaintenanceRun = {
  id: number; node: string; phase: MaintenancePhase; status: MaintenanceStatus; error: string | null;
  stop_requested: boolean; closed: boolean; created_by: string; created_at: string; with_local_disks: boolean;
  items: MaintenanceItem[];
};

export type MaintenanceState = { run: MaintenanceRun | null; last: MaintenanceRun | null };
