/** Mises à jour des nœuds : même requête (et même cache) pour la page et pour l'avis du tableau de bord. */
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import type { NodeUpdates } from "./types/mises-a-jour";

export const useNodeUpdates = (connId: number | null) => useQuery({
  queryKey: ["updates", connId], enabled: connId !== null, staleTime: 5 * 60_000, refetchInterval: 15 * 60_000, retry: false,
  queryFn: () => api<NodeUpdates[]>(`/api/connections/${connId}/updates`),
});
