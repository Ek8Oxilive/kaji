/** Nœuds témoins (vote seulement) d'une connexion : ceux que Kaji ne propose jamais comme destination. Le refus, lui, est appliqué par le serveur. */
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";

export const witnessKey = (connId: number | null) => ["witness", connId];

export function useWitness(connId: number | null): Set<string> {
  // Un compte à périmètre restreint n'a pas droit à cette lecture (refus inscrit à l'audit) : il ne la demande pas.
  const me = useQuery({ queryKey: ["me"], staleTime: 60_000, queryFn: () => api<{ restricted?: boolean }>("/api/auth/me") });
  const q = useQuery({ queryKey: witnessKey(connId), enabled: connId !== null && !!me.data && !me.data.restricted, retry: false, staleTime: 30_000,
    queryFn: () => api<{ nodes: string[] }>(`/api/connections/${connId}/witness-nodes`) });
  return new Set(q.data?.nodes ?? []);
}
