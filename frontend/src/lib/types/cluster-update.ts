/** Types de la mise à jour du cluster (`docs/api/mise-a-jour-cluster.md`). */
export type ClusterCheck = { code: string; level: "ok" | "warn" | "block"; node: string | null; detail: string; accept: string | null };
export type ClusterPlanNode = {
  node: string; online: boolean; witness: boolean; kaji: boolean; packages: number | null; reboot_advised: boolean | null;
  machines: { vmid: number; type: "qemu" | "lxc"; name: string | null; running: boolean; target: string | null; mode: "live" | "restart" | "offline" | null; reason: string | null }[];
};
export type ClusterPlan = { name: string; nodes: ClusterPlanNode[]; checks: ClusterCheck[] };
export type ClusterRun = {
  id: number; status: "running" | "waiting" | "ok" | "stopped" | "failed" | "interrupted"; wait: "upgrade" | "kaji" | null;
  error_code: string | null; error_detail: string | null; current: number; created_by: string; created_at: string;
  nodes: { node: string; witness: boolean; step: string; packages: number | null; rebooted: boolean }[];
};
