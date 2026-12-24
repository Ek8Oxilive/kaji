/** Types du rapport de santé hebdomadaire : réponses de `/api/connections/{id}/health-report` (docs/api/rapport-sante.md). */
export type HealthSettings = {
  enabled: boolean; weekday: number; time: string; timezone: string; lang: "fr" | "en"; cert_days: number; wear_percent: number; backup_days: number;
  email_enabled: boolean; smtp_host: string; smtp_port: number; smtp_security: "starttls" | "tls" | "none"; smtp_user: string; has_password: boolean;
  mail_from: string; mail_to: string[]; teams_enabled: boolean; has_webhook: boolean;
  next_run: string | null; last_sent_at: string | null; last_status: string | null; last_detail: string | null;
};
export type HealthPreview = { subject: string; warnings: number; unread: number; text: string };
