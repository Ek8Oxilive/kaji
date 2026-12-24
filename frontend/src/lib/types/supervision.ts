/** Supervision par Zabbix (#639) : jetons qui ouvrent `GET /api/monitoring/status`. */
export type MonitoringToken = { id: number; name: string; created_by: string; created_at: string | null; last_used_at: string | null };
export type MonitoringTokens = { max: number; tokens: MonitoringToken[] };
export type NewMonitoringToken = MonitoringToken & { token: string };
