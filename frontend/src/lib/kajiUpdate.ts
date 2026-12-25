/** Mise à jour de Kaji : même requête pour la page « Mises à jour » et l'avis du tableau de bord. Administrateurs seulement ; suivi rapproché pendant une mise à jour. */
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import type { KajiUpdate } from "./types/kaji-update";

export const updating = (d?: KajiUpdate) => d?.request === "pending" || d?.run?.state === "en_cours";

export function useKajiUpdate() {
  const me = useQuery({ queryKey: ["me"], staleTime: 60_000, queryFn: () => api<{ role: string }>("/api/auth/me") });
  const admin = me.data?.role === "admin";
  const query = useQuery({
    queryKey: ["kaji-update"], enabled: admin, staleTime: 60_000, retry: false,
    refetchInterval: (q) => (updating(q.state.data) ? 4_000 : 15 * 60_000),
    queryFn: () => api<KajiUpdate>("/api/kaji-update"),
  });
  return { admin, query };
}
