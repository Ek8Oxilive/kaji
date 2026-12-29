/** État de la mise à jour du cluster, partagé par sa carte et par les boutons de maintenance (qu'elle pilote elle-même tant qu'elle est en cours). */
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import type { ClusterRun } from "./types/cluster-update";

export const clusterUpdateKey = (connId: number) => ["cluster-update", connId];

export function useClusterUpdate(connId: number, enabled = true) {
  return useQuery({ queryKey: clusterUpdateKey(connId), enabled, retry: false, refetchInterval: (s) => s.state.data?.run?.status === "running" ? 3000 : 15000,
    queryFn: () => api<{ run: ClusterRun | null }>(`/api/connections/${connId}/cluster-update`) });
}

/** Vrai tant qu'elle tourne ou attend (arrêtée ou en échec : la maintenance se reprend à la main). Un compte restreint ne la demande pas ; le serveur refuse de toute façon. */
export function useClusterUpdateLive(connId: number): boolean {
  const me = useQuery({ queryKey: ["me"], staleTime: 60_000, queryFn: () => api<{ role: string; restricted?: boolean }>("/api/auth/me") });
  const status = useClusterUpdate(connId, !!me.data && !me.data.restricted).data?.run?.status;
  return status === "running" || status === "waiting";
}
