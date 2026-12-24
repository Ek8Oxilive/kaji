/** Types des tests de restauration : réponses de `/api/connections/{id}/restore-tests` (docs/api/test-restauration.md). */
export type TestReason = { reason: string; what: string };
export type RestoreTest = {
  id: number; schedule_id: number | null; source_vmid: number; source_name: string | null; volid: string | null; backup_time: number | null; node: string; storage: string;
  vmid: number | null; copy_name: string; hold_seconds: number; status: "running" | "ok" | "failed" | "stopped" | "interrupted" | "refused"; outcome: string | null; step: string;
  error: string | null; error_what: string | null; error_step: string | null; proof: "none" | "started" | "responds"; agent: "absent" | "silent" | "denied" | "answered";
  restore_seconds: number | null; cleanup: "none" | "pending" | "done" | "left" | "dismissed"; cleanup_detail: string | null; stop_requested: boolean; identity: string | null;
  created_by: string; created_at: string; finished_at: string | null; duration: number | null; orphan: boolean;
};
export type RestoreTestSchedule = {
  id: number; vmid: number; node: string; storage: string; hold_seconds: number; days: number[]; time: string; timezone: string; enabled: boolean; created_by: string; next_run: string | null;
};
export type RestoreTestState = { running: RestoreTest | null; leftovers: RestoreTest[]; items: RestoreTest[]; schedules: RestoreTestSchedule[] };
/** Aperçu (`dry_run`) : `blocked` non nul = l'essai serait refusé. */
export type RestoreTestPlan = {
  source: { vmid: number; name: string | null }; backup: { volid: string; storage: string; ctime: number; size: number | null } | null; node: string; storage: string; vmid: number | null;
  removed: string[]; disk_bytes: number | null; free_bytes: number | null; memory_bytes: number | null; free_memory: number | null; agent: boolean; reasons: TestReason[]; warnings: TestReason[];
  missing: { path: string; privileges: string[] }[]; identity: string | null; identity_kind: string | null; blocked: string | null; can_schedule: boolean;
};
