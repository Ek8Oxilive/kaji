/** Section « Prévision de remplissage » de la page Stockage : « plein dans X jours » par stockage (lecture seule). */
import { useQuery } from "@tanstack/react-query";
import { Gauge } from "./Gauge";
import { Notice } from "./ui";
import { api } from "../lib/api";
import { bytes, pct } from "../lib/format";
import { tr } from "../lib/i18n";
import type { StorageCapacity, StorageForecast } from "../lib/types/capacite";

function Verdict({ s, minDays }: { s: StorageForecast; minDays: number }) {
  const per = s.per_day != null ? tr("{b} par jour", { b: bytes(Math.abs(s.per_day)) }) : "";
  switch (s.status) {
    case "full": return <p className="text-sm font-medium text-danger">{tr("Plein")}</p>;
    case "filling": return <p className={`text-sm font-medium ${(s.days_left ?? 0) <= 30 ? "text-danger" : (s.days_left ?? 0) <= 90 ? "text-warn" : ""}`}>
      {tr("Plein dans {n} jours", { n: s.days_left ?? 0 })}<span className="font-normal text-muted">{per && ` · ${per}`}</span></p>;
    case "irregular": return <p className="text-sm text-warn">{tr("Plein dans environ {n} jours (estimation peu fiable : tendance irrégulière)", { n: s.days_left ?? 0 })}</p>;
    case "stable": return <p className="text-sm text-ok">{tr("Pas de remplissage prévisible (stable, en baisse ou dans plus de 10 ans)")}</p>;
    case "insufficient": return <p className="text-sm text-muted">{tr("Historique insuffisant : {have} jours disponibles, {min} jours nécessaires pour une prévision", { have: Math.floor(s.history_days), min: minDays })}</p>;
    case "unreadable": return <p className="text-sm text-muted">{tr("Historique illisible : Proxmox le refuse ou ne l'a pas fourni")}</p>;
    case "inactive": return <p className="text-sm text-muted">{tr("Stockage inactif : pas de prévision")}</p>;
  }
}

export function CapacityStorage({ connId }: { connId: number }) {
  const q = useQuery({ queryKey: ["capacity-storage", connId], queryFn: () => api<StorageCapacity>(`/api/connections/${connId}/capacity/storage`), staleTime: 60_000 });
  const list = q.data?.storages ?? [];
  return (
    <section className="space-y-3" aria-label={tr("Prévision de remplissage")}>
      <h2 className="text-lg font-semibold">{tr("Prévision de remplissage")}</h2>
      {q.isLoading && <div className="panel h-24 animate-pulse" />}
      {q.error && <Notice kind="error">{(q.error as Error).message} — <button className="underline" onClick={() => q.refetch()}>{tr("réessayer")}</button></Notice>}
      {q.data && list.length === 0 && <p className="text-sm text-muted">{tr("Aucun stockage à prévoir sur ce cluster.")}</p>}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {list.map((s) => (
          <div key={`${s.storage}@${s.node ?? ""}`} className="panel min-w-0 space-y-2 p-4">
            <div className="min-w-0">
              <h3 className="truncate font-semibold">{s.storage}</h3>
              <p className="truncate text-xs text-muted">{s.shared ? tr("partagé") : s.node ?? "–"}</p>
            </div>
            <Verdict s={s} minDays={q.data!.min_days} />
            {s.used != null && s.total != null && s.total > 0 && <Gauge label={tr("Espace utilisé")} value={pct(s.used, s.total)} detail={`${bytes(s.used)} / ${bytes(s.total)}`} />}
          </div>
        ))}
      </div>
      {q.data && list.length > 0 && <p className="text-xs text-muted">{tr("Prévision d'après l'historique d'occupation fourni par Proxmox (lecture seule).")}</p>}
    </section>
  );
}
