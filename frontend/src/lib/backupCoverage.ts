/** VM et conteneurs sans sauvegarde récente (#625) : requête partagée par le tableau de bord et la page Sauvegardes ; âge maximal choisi gardé dans le navigateur. */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "./api";
import type { BackupCoverage } from "./types/sauvegardes";

const KEY = "kaji.backupDays";
const valid = (n: number) => Number.isInteger(n) && n >= 1 && n <= 365;
const read = () => { try { const n = Number(localStorage.getItem(KEY)); return valid(n) ? n : 7; } catch { return 7; } };

export function useBackupCoverage(connId: number | null) {
  const [days, setState] = useState(read);
  const setDays = (n: number) => { if (!valid(n)) return; setState(n); try { localStorage.setItem(KEY, String(n)); } catch { /* ignoré */ } };
  const query = useQuery({
    queryKey: ["backup-coverage", connId, days], queryFn: () => api<BackupCoverage>(`/api/connections/${connId}/backup-coverage?days=${days}`),
    enabled: connId !== null, staleTime: 60_000, refetchInterval: 300_000,
  });
  return { days, setDays, query };
}
