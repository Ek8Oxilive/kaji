/** Appels du mode maintenance (aperçu, lancement, arrêt, reprise, sortie, clôture) et lecture de son état. Sert la page du nœud et, plus tard, la mise à jour du cluster. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";
import { tr } from "./i18n";
import type { MaintenancePlan, MaintenanceRun, MaintenanceState } from "./types/maintenance";

export const maintenanceKey = (connId: number | null) => ["maintenance", connId];
const root = (connId: number) => `/api/connections/${connId}`;
const post = <T,>(path: string, body: unknown) => api<T>(path, { method: "POST", body });

export type StartOptions = { with_local_disks: boolean; target: string | null; accept_running: boolean; accept_remaining: boolean; accept_rules: boolean };

export const maintenanceApi = {
  planStart: (c: number, node: string, o: Pick<StartOptions, "with_local_disks" | "target">) =>
    post<MaintenancePlan>(`${root(c)}/nodes/${encodeURIComponent(node)}/maintenance`, { dry_run: true, confirm: false, type_name: "", accept_running: false, accept_remaining: false, accept_rules: false, ...o }),
  start: (c: number, node: string, o: StartOptions & { type_name: string }) =>
    post<MaintenanceRun>(`${root(c)}/nodes/${encodeURIComponent(node)}/maintenance`, { dry_run: false, confirm: true, ...o }),
  stop: (c: number, id: number) => post<MaintenanceRun>(`${root(c)}/maintenance/${id}/stop`, {}),
  resume: (c: number, id: number, accept_running: boolean, accept_remaining: boolean, accept_rules: boolean) => post<MaintenanceRun>(`${root(c)}/maintenance/${id}/resume`, { confirm: true, accept_running, accept_remaining, accept_rules }),
  planRestore: (c: number, id: number, node: string) => post<MaintenancePlan>(`${root(c)}/maintenance/${id}/restore`, { dry_run: true, confirm: false, type_name: node, accept_running: false, accept_remaining: false }),
  restore: (c: number, id: number, node: string, accept_running: boolean, accept_remaining: boolean) => post<MaintenanceRun>(`${root(c)}/maintenance/${id}/restore`, { dry_run: false, confirm: true, type_name: node, accept_running, accept_remaining }),
  close: (c: number, id: number, node: string) => post<MaintenanceRun>(`${root(c)}/maintenance/${id}/close`, { confirm: true, type_name: node }),
};

/** État de la maintenance d'une connexion : relu toutes les 2 s tant qu'elle tourne, sinon toutes les 15 s (badges). Un compte restreint ne la demande pas. */
export function useMaintenance(connId: number | null) {
  const me = useQuery({ queryKey: ["me"], staleTime: 60_000, queryFn: () => api<{ role: string; restricted?: boolean }>("/api/auth/me") });
  const q = useQuery({
    queryKey: maintenanceKey(connId), enabled: connId !== null && !!me.data && !me.data.restricted, retry: false,
    refetchInterval: (query) => ((query.state.data as MaintenanceState | undefined)?.run?.status === "running" ? 2000 : 15_000),
    queryFn: () => api<MaintenanceState>(`${root(connId!)}/maintenance`),
  });
  return { run: q.data?.run ?? null, last: q.data?.last ?? null, isLoading: q.isLoading, error: q.error as Error | null, isAdmin: me.data?.role === "admin", refetch: q.refetch };
}

/** Nom du nœud actuellement en maintenance (ou null), pour les badges. */
export const useMaintenanceNode = (connId: number | null): string | null => useMaintenance(connId).run?.node ?? null;

export function useRefreshMaintenance(connId: number) {
  const qc = useQueryClient();
  return () => { for (const key of [maintenanceKey(connId), ["guests", connId], ["cluster", connId], ["taskbar", connId], ["ha-suspensions"], ["upgrade-check", connId], ["cluster-checks", connId]]) void qc.invalidateQueries({ queryKey: key }); };
}

export const itemLabel = (s: string) => ({
  pending: tr("En attente"), migrating: tr("Migration en cours"), moved: tr("Déplacée"), returned: tr("Remise sur son nœud"), stayed: tr("Reste sur place"), failed: tr("Échec"),
} as Record<string, string>)[s] ?? s;
export const modeLabel = (m: string | null) => m === "live" ? tr("migration à chaud") : m === "restart" ? tr("migration avec redémarrage (coupure)") : m === "offline" ? tr("migration à froid") : "";
export const statusLabel = (s: string) => ({
  running: tr("En cours"), ok: tr("Terminée"), stopped: tr("Arrêtée"), failed: tr("En échec"), interrupted: tr("Interrompue"),
} as Record<string, string>)[s] ?? s;
