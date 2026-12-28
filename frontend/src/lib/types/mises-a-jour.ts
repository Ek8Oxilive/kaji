/** Types de la page « Mises à jour » (`docs/api/mises-a-jour.md`). */
export type NodeUpdates = {
  node: string; online: boolean; state: "ok" | "forbidden" | "error" | "offline"; reboot_advised: boolean | null;
  packages: { package: string; from: string | null; to: string | null; title: string | null; origin: string | null }[];
};
export type UpgradeCheck = { node: string; root_session: boolean; blockers: { vmid: number; type: "qemu" | "lxc"; name: string | null; status: string; protected: boolean; ha?: boolean | null }[] };
export type Blocker = UpgradeCheck["blockers"][number];
