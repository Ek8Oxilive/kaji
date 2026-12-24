/** Tickets GLPI ouverts par les alertes (#640) : réglages, test de connexion et état du ticket d'une alerte. */
export type GlpiSettings = {
  enabled: boolean; url: string; has_app_token: boolean; has_user_token: boolean; entity_id: number | null; category_id: number | null; ca_pem: string; kaji_url: string; max_per_hour: number;
  allow_private: boolean; stats: { sent_last_hour: number; waiting: number; queued: number; failed: number };
};
export type GlpiTest = { ok: boolean; error: string | null; version: string | null; warnings: string[] };
export type AlertTicket = { state: "queued" | "waiting" | "created" | "failed" | "skipped"; id: number | null; url: string | null; error: string | null; followup: string | null; next_at: string | null };
