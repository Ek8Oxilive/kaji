/** Mise à jour de Kaji lui-même (`/api/kaji-update`). */
export type KajiRun = {
  state: "en_cours" | "reussie" | "a_jour" | "echec" | "annulee" | "casse" | "interrompue";
  step: "preparation" | "sauvegarde" | "telechargement" | "construction" | "demarrage" | "controle" | "retour";
  from: string | null; to: string | null; started_at: string | null; finished_at: string | null;
};
export type KajiUpdate = {
  version: string | null; installed: boolean; check_allowed: boolean; check_enabled: boolean; notify: boolean;
  checked_at: string | null; error: "network" | "rate_limit" | "unknown_version" | "reply" | null;
  available: number | null; latest: string | null; changes: string[]; request: "pending" | "ignored" | null; run: KajiRun | null;
};
