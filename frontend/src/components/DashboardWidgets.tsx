/** Rendu modulaire des widgets d'un tableau de bord personnalisé. */
import { useWitness } from "../lib/useWitness";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api, type ClusterStatus, type Guest, type GuestAction, type NodeInfo } from "../lib/api";
import { bytes } from "../lib/format";
import { tr } from "../lib/i18n";
import { guestKey } from "../lib/useCluster";
import type {
  AlertsPanelConfig,
  ClusterSummaryConfig,
  DashboardWidget,
  GuestChartConfig,
  GuestsListConfig,
  KpiStatConfig,
  NodeChartConfig,
  NodesGridConfig,
  NotesWidgetConfig,
  QuickActionsConfig,
  RecentTasksConfig,
  SectionHeaderConfig,
  StorageUsageConfig,
} from "../lib/types/dashboards";
import type { GuestPoint, Metrics, NodePoint } from "../lib/types/mesures";
import type { StorageRow } from "../lib/types/stockage";
import type { TaskList } from "../lib/types/taches";
import { GuestCard } from "./GuestCard";
import { NodeCard } from "./NodeCard";
import { TimeChart } from "./charts/TimeChart";
import { Button, Notice } from "./ui";

export type WidgetContext = {
  connId: number;
  nodes: NodeInfo[];
  guests: Guest[];
  clusterStatus?: ClusterStatus;
  busy: Record<string, string>;
  effectiveStatus: (g: Guest) => string | null;
  onOpenNode: (node: string) => void;
  onOpenGuest: (g: Guest) => void;
  onGuestAction: (g: Guest, action: GuestAction) => void;
  onCloneGuest: (g: Guest) => void;
  onNavigatePage: (page: string) => void;
  onOpenWizard: (kind: "vm" | "lxc") => void;
};

const percent = (v: number) => `${(v * 100).toFixed(v > 0 && v < 0.1 ? 1 : 0)} %`;
const rate = (v: number) => `${bytes(v)}/s`;
const plain = (v: number) => (v >= 10 ? v.toFixed(0) : v.toFixed(2));

function KpiTile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="panel rise p-4">
      <p className="text-xs text-muted">{label}</p>
      <p className="text-2xl font-semibold tabular-nums tracking-tight">{value}</p>
      {sub && <p className="text-xs text-muted">{sub}</p>}
    </div>
  );
}

function ClusterSummaryWidget({ cfg, ctx }: { cfg: ClusterSummaryConfig; ctx: WidgetContext }) {
  const real = ctx.guests.filter((x) => !x.template);
  const running = real.filter((x) => ctx.effectiveStatus(x) === "running").length;
  const online = ctx.nodes.filter((x) => x.status === "online").length;
  const ramUsed = ctx.nodes.reduce((s, x) => s + (x.mem ?? 0), 0);
  const ramMax = ctx.nodes.reduce((s, x) => s + (x.maxmem ?? 0), 0);
  const cpuTot = ctx.nodes.reduce((s, x) => s + (x.maxcpu ?? 0), 0);
  const cpuWeighted = ctx.nodes.reduce((s, x) => s + (x.cpu ?? 0) * (x.maxcpu ?? 0), 0);
  const cpuPct = cpuTot > 0 ? Math.round((cpuWeighted / cpuTot) * 100) : null;

  const tiles: { k: string; label: string; value: string; sub?: string }[] = [];
  if (cfg.show_nodes) {
    tiles.push({
      k: "nodes",
      label: tr("Nœuds en ligne"),
      value: `${online} / ${ctx.nodes.length}`,
      sub: ctx.clusterStatus?.quorate == null ? undefined : ctx.clusterStatus.quorate ? "Quorum OK" : tr("Quorum perdu"),
    });
  }
  if (cfg.show_guests) {
    tiles.push({
      k: "guests",
      label: tr("Machines actives"),
      value: `${running} / ${real.length}`,
      sub: `${real.filter((x) => x.type === "qemu").length} VM · ${real.filter((x) => x.type === "lxc").length} LXC`,
    });
  }
  if (cfg.show_cpu) {
    tiles.push({
      k: "cpu",
      label: tr("CPU du cluster"),
      value: cpuPct === null ? "–" : `${cpuPct} %`,
      sub: cpuTot ? tr("{n} cœurs", { n: cpuTot }) : undefined,
    });
  }
  if (cfg.show_ram) {
    tiles.push({
      k: "ram",
      label: tr("RAM du cluster"),
      value: ramMax ? `${Math.round((ramUsed / ramMax) * 100)} %` : "–",
      sub: `${bytes(ramUsed)} / ${bytes(ramMax)}`,
    });
  }
  if (cfg.show_stopped) {
    tiles.push({ k: "stopped", label: tr("Machines arrêtées"), value: String(real.length - running) });
  }
  if (!tiles.length) return <p className="text-sm text-muted">{tr("Aucun indicateur sélectionné.")}</p>;
  return (
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      {tiles.map((t) => <KpiTile key={t.k} label={t.label} value={t.value} sub={t.sub} />)}
    </div>
  );
}

const NODES_COLS: Record<1 | 2 | 3 | 4, string> = {
  1: "grid-cols-1",
  2: "grid-cols-1 md:grid-cols-2",
  3: "grid-cols-1 md:grid-cols-2 lg:grid-cols-3",
  4: "grid-cols-1 md:grid-cols-2 lg:grid-cols-4",
};

function KpiStatWidget({ cfg, ctx }: { cfg: KpiStatConfig; ctx: WidgetContext }) {
  const real = ctx.guests.filter((x) => !x.template);
  const running = real.filter((x) => ctx.effectiveStatus(x) === "running").length;
  const online = ctx.nodes.filter((x) => x.status === "online").length;
  const ramUsed = ctx.nodes.reduce((s, x) => s + (x.mem ?? 0), 0);
  const ramMax = ctx.nodes.reduce((s, x) => s + (x.maxmem ?? 0), 0);
  const cpuTot = ctx.nodes.reduce((s, x) => s + (x.maxcpu ?? 0), 0);
  const cpuWeighted = ctx.nodes.reduce((s, x) => s + (x.cpu ?? 0) * (x.maxcpu ?? 0), 0);
  const cpuPct = cpuTot > 0 ? Math.round((cpuWeighted / cpuTot) * 100) : null;

  let value = "–";
  let defaultSub = "";
  switch (cfg.metric) {
    case "nodes_online":
      value = `${online} / ${ctx.nodes.length}`;
      defaultSub = tr("Nœuds en ligne");
      break;
    case "guests_running":
      value = `${running} / ${real.length}`;
      defaultSub = tr("Machines actives");
      break;
    case "guests_total":
      value = String(real.length);
      defaultSub = `${real.filter((x) => x.type === "qemu").length} VM · ${real.filter((x) => x.type === "lxc").length} LXC`;
      break;
    case "cpu_pct":
      value = cpuPct === null ? "–" : `${cpuPct} %`;
      defaultSub = cpuTot ? tr("{n} cœurs", { n: cpuTot }) : "";
      break;
    case "ram_pct":
      value = ramMax ? `${Math.round((ramUsed / ramMax) * 100)} %` : "–";
      defaultSub = ramMax ? `${bytes(ramUsed)} / ${bytes(ramMax)}` : "";
      break;
    case "ram_used":
      value = bytes(ramUsed);
      defaultSub = ramMax ? tr("sur {max}", { max: bytes(ramMax) }) : "";
      break;
    case "vms_count":
      value = String(real.filter((x) => x.type === "qemu").length);
      defaultSub = tr("Machines virtuelles");
      break;
    case "lxc_count":
      value = String(real.filter((x) => x.type === "lxc").length);
      defaultSub = tr("Conteneurs LXC");
      break;
  }
  return (
    <div className="flex flex-col justify-center gap-1 py-1">
      <p className="text-3xl font-semibold tabular-nums tracking-tight">{value}</p>
      {(cfg.subtitle || defaultSub) && <p className="text-xs text-muted">{cfg.subtitle || defaultSub}</p>}
    </div>
  );
}

function SectionHeaderWidget({ cfg, title }: { cfg: SectionHeaderConfig; title: string }) {
  return (
    <div className="space-y-0.5">
      <p className="text-base font-semibold tracking-tight">{title}</p>
      {cfg.description && <p className="text-xs text-muted">{cfg.description}</p>}
    </div>
  );
}

function NodesGridWidget({ cfg, ctx }: { cfg: NodesGridConfig; ctx: WidgetContext }) {
  const witness = useWitness(ctx.connId);
  const list = cfg.nodes.length ? ctx.nodes.filter((n) => cfg.nodes.includes(n.node)) : ctx.nodes;
  if (!list.length) return <p className="text-sm text-muted">{tr("Aucun nœud à afficher.")}</p>;
  const cols = NODES_COLS[cfg.columns ?? 3] ?? NODES_COLS[3];
  return (
    <div className={`grid gap-4 ${cols}`}>
      {list.map((x) => (
        <NodeCard key={x.node} node={x} witness={witness.has(x.node)} onOpen={() => ctx.onOpenNode(x.node)}
          ip={ctx.clusterStatus?.nodes.find((s) => s.name === x.node)?.ip} />
      ))}
    </div>
  );
}

function GuestsListWidget({ cfg, ctx }: { cfg: GuestsListConfig; ctx: WidgetContext }) {
  const [q, setQ] = useState(cfg.search);
  const [st, setSt] = useState(cfg.state);
  const [kind, setKind] = useState(cfg.kind);
  const sortBy = cfg.sort_by ?? "vmid";
  const viewMode = cfg.view_mode ?? "cards";
  const filtered = useMemo(() => {
    const items = ctx.guests.filter((g) =>
      (st === "all" || ctx.effectiveStatus(g) === st)
      && (kind === "all" || g.type === kind)
      && (!cfg.node || g.node === cfg.node)
      && (!cfg.pool || g.pool === cfg.pool)
      && (!cfg.tag || (g.tags ?? []).includes(cfg.tag))
      && (!q || `${g.name ?? ""} ${g.vmid}`.toLowerCase().includes(q.toLowerCase())));
    items.sort((a, b) => {
      if (sortBy === "name") return (a.name ?? String(a.vmid)).localeCompare(b.name ?? String(b.vmid));
      if (sortBy === "cpu") return (b.cpu ?? 0) - (a.cpu ?? 0);
      if (sortBy === "mem") return (b.mem ?? 0) - (a.mem ?? 0);
      return a.vmid - b.vmid;
    });
    return cfg.max_items > 0 ? items.slice(0, cfg.max_items) : items;
  }, [ctx, st, kind, cfg.node, cfg.pool, cfg.tag, cfg.max_items, q, sortBy]);

  const sel = "field !w-auto !py-1 text-xs";
  return (
    <div className="space-y-3">
      {cfg.show_filters && (
        <div className="flex flex-wrap gap-2">
          <input className={`${sel} min-w-36`} placeholder={tr("Rechercher…")} aria-label={tr("Rechercher une machine")} value={q} onChange={(e) => setQ(e.target.value)} />
          <select className={sel} aria-label={tr("État")} value={st} onChange={(e) => setSt(e.target.value as GuestsListConfig["state"])}>
            <option value="all">{tr("Tous les états")}</option><option value="running">{tr("En marche")}</option>
            <option value="paused">{tr("En pause")}</option><option value="stopped">{tr("Arrêtées")}</option>
          </select>
          <select className={sel} aria-label={tr("Type")} value={kind} onChange={(e) => setKind(e.target.value as GuestsListConfig["kind"])}>
            <option value="all">{tr("VM + LXC")}</option><option value="qemu">{tr("VM")}</option><option value="lxc">{tr("LXC")}</option>
          </select>
        </div>
      )}
      {!filtered.length ? <p className="text-sm text-muted">{tr("Aucune machine ne correspond aux filtres.")}</p> : viewMode === "compact" ? (
        <div className="divide-y divide-line text-xs">
          {filtered.map((x) => {
            const s = ctx.effectiveStatus(x);
            const cpuPct = x.cpu != null ? `${Math.round(x.cpu * 100)} %` : "–";
            const memTxt = x.mem != null && x.maxmem ? `${bytes(x.mem)} / ${bytes(x.maxmem)}` : "–";
            return (
              <div key={guestKey(x)} className="flex flex-wrap items-center justify-between gap-2 py-2">
                <button type="button" onClick={() => ctx.onOpenGuest(x)} className="flex min-w-0 items-center gap-2 text-left hover:text-accent">
                  <span className={`h-2 w-2 shrink-0 rounded-full ${s === "running" ? "bg-ok" : s === "paused" ? "bg-warn" : "bg-muted"}`} />
                  <span className="font-medium truncate">#{x.vmid} {x.name ?? ""}</span>
                  <span className="rounded bg-surface2 px-1.5 py-0.5 text-[10px] uppercase text-muted">{x.type}</span>
                  <span className="text-muted">{x.node}</span>
                </button>
                <div className="flex items-center gap-3 tabular-nums text-muted">
                  <span>CPU {cpuPct}</span>
                  <span>RAM {memTxt}</span>
                  {s === "running" ? (
                    <button type="button" onClick={() => ctx.onGuestAction(x, "shutdown")} className="rounded px-1.5 py-0.5 text-xs text-warn hover:bg-warn/10">{tr("Arrêter")}</button>
                  ) : (
                    <button type="button" onClick={() => ctx.onGuestAction(x, "start")} className="rounded px-1.5 py-0.5 text-xs text-ok hover:bg-ok/10">{tr("Démarrer")}</button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {filtered.map((x) => (
            <GuestCard key={guestKey(x)} connId={ctx.connId} guest={x}
              status={ctx.effectiveStatus(x)} busyLabel={ctx.busy[guestKey(x)]}
              onOpen={() => ctx.onOpenGuest(x)} onClone={() => ctx.onCloneGuest(x)}
              onAction={(a) => ctx.onGuestAction(x, a)} />
          ))}
        </div>
      )}
    </div>
  );
}

function NodeChartWidget({ cfg, ctx }: { cfg: NodeChartConfig; ctx: WidgetContext }) {
  const targetNode = cfg.node || ctx.nodes.find((n) => n.status === "online")?.node || ctx.nodes[0]?.node || "";
  const url = `/api/connections/${ctx.connId}/nodes/${encodeURIComponent(targetNode)}/metrics?timeframe=${cfg.timeframe}`;
  const q = useQuery({
    queryKey: ["widget-node-metrics", ctx.connId, targetNode, cfg.timeframe],
    queryFn: () => api<Metrics<NodePoint>>(url),
    enabled: !!targetNode,
    placeholderData: keepPreviousData,
    staleTime: 10_000,
    refetchInterval: cfg.timeframe === "hour" ? 30_000 : 60_000,
  });
  if (!targetNode) return <p className="text-sm text-muted">{tr("Aucun nœud disponible.")}</p>;
  if (q.error) return <Notice kind="error">{(q.error as Error).message}</Notice>;
  const pts = q.data?.points ?? [];
  const times = pts.map((p) => p.t);
  const col = (k: keyof NodePoint) => pts.map((p) => p[k] as number | null);
  if (cfg.metric === "mem") {
    const memTot = pts.reduce<number | undefined>((acc, p) => (p.mem_total != null ? p.mem_total : acc), undefined);
    return <TimeChart title={`${targetNode} · ${tr("Mémoire")}`} times={times} timeframe={cfg.timeframe} loading={q.isFetching}
      format={bytes} bytes domainMax={memTot} series={[{ id: "mem", label: tr("Utilisée"), slot: 1, values: col("mem_used") }]} />;
  }
  if (cfg.metric === "net") {
    return <TimeChart title={`${targetNode} · ${tr("Réseau")}`} times={times} timeframe={cfg.timeframe} loading={q.isFetching}
      format={rate} bytes series={[{ id: "in", label: tr("Entrant"), slot: 1, values: col("net_in") }, { id: "out", label: tr("Sortant"), slot: 2, values: col("net_out") }]} />;
  }
  if (cfg.metric === "load") {
    return <TimeChart title={`${targetNode} · ${tr("Charge")}`} times={times} timeframe={cfg.timeframe} loading={q.isFetching}
      format={plain} series={[{ id: "load", label: tr("Charge"), slot: 1, values: col("load") }]} />;
  }
  return <TimeChart title={`${targetNode} · ${tr("Processeur")}`} times={times} timeframe={cfg.timeframe} loading={q.isFetching}
    format={percent} domainMax={1} series={[{ id: "cpu", label: tr("Utilisation"), slot: 1, values: col("cpu") }, { id: "io", label: tr("Attente disque"), slot: 2, values: col("iowait") }]} />;
}

function GuestChartWidget({ cfg, ctx }: { cfg: GuestChartConfig; ctx: WidgetContext }) {
  const fallback = ctx.guests.find((g) => !g.template);
  const node = cfg.node || fallback?.node || "";
  const gtype = cfg.vmid ? cfg.gtype : (fallback?.type ?? "qemu");
  const vmid = cfg.vmid || fallback?.vmid || 0;
  const url = `/api/connections/${ctx.connId}/guests/${encodeURIComponent(node)}/${gtype}/${vmid}/metrics?timeframe=${cfg.timeframe}`;
  const q = useQuery({
    queryKey: ["widget-guest-metrics", ctx.connId, node, gtype, vmid, cfg.timeframe],
    queryFn: () => api<Metrics<GuestPoint>>(url),
    enabled: !!node && vmid > 0,
    placeholderData: keepPreviousData,
    staleTime: 10_000,
    refetchInterval: cfg.timeframe === "hour" ? 30_000 : 60_000,
  });
  if (!node || !vmid) return <p className="text-sm text-muted">{tr("Aucune machine configurée.")}</p>;
  if (q.error) return <Notice kind="error">{(q.error as Error).message}</Notice>;
  const pts = q.data?.points ?? [];
  const times = pts.map((p) => p.t);
  const col = (k: keyof GuestPoint) => pts.map((p) => p[k] as number | null);
  const label = `#${vmid}`;
  if (cfg.metric === "mem") {
    const memTot = pts.reduce<number | undefined>((acc, p) => (p.mem_total != null ? p.mem_total : acc), undefined);
    return <TimeChart title={`${label} · ${tr("Mémoire")}`} times={times} timeframe={cfg.timeframe} loading={q.isFetching}
      format={bytes} bytes domainMax={memTot} series={[{ id: "mem", label: tr("Utilisée"), slot: 1, values: col("mem_used") }]} />;
  }
  if (cfg.metric === "net") {
    return <TimeChart title={`${label} · ${tr("Réseau")}`} times={times} timeframe={cfg.timeframe} loading={q.isFetching}
      format={rate} bytes series={[{ id: "in", label: tr("Entrant"), slot: 1, values: col("net_in") }, { id: "out", label: tr("Sortant"), slot: 2, values: col("net_out") }]} />;
  }
  if (cfg.metric === "disk") {
    return <TimeChart title={`${label} · ${tr("Disque")}`} times={times} timeframe={cfg.timeframe} loading={q.isFetching}
      format={rate} bytes series={[{ id: "dr", label: tr("Lecture"), slot: 1, values: col("disk_read") }, { id: "dw", label: tr("Écriture"), slot: 2, values: col("disk_write") }]} />;
  }
  return <TimeChart title={`${label} · ${tr("Processeur")}`} times={times} timeframe={cfg.timeframe} loading={q.isFetching}
    format={percent} domainMax={1} series={[{ id: "cpu", label: tr("Utilisation"), slot: 1, values: col("cpu") }]} />;
}

function StorageUsageWidget({ cfg, ctx }: { cfg: StorageUsageConfig; ctx: WidgetContext }) {
  const q = useQuery({
    queryKey: ["storages", ctx.connId],
    queryFn: () => api<StorageRow[]>(`/api/connections/${ctx.connId}/storages`),
    staleTime: 15_000,
  });
  if (q.isLoading) return <div className="h-24 animate-pulse rounded-xl bg-surface2" />;
  if (q.error) return <Notice kind="error">{(q.error as Error).message}</Notice>;
  const rows = (q.data ?? []).filter((r) => (!cfg.node || r.node === cfg.node || r.shared) && (!cfg.only_active || r.active));
  if (!rows.length) return <p className="text-sm text-muted">{tr("Aucun stockage trouvé.")}</p>;
  return (
    <div className="space-y-2.5">
      {rows.map((r) => {
        const pct = r.total && r.used != null ? Math.min(100, Math.round((r.used / r.total) * 100)) : null;
        return (
          <div key={`${r.storage}-${r.node ?? "shared"}`} className="space-y-1">
            <div className="flex items-center justify-between text-xs">
              <span className="font-medium">{r.storage}{r.node && !r.shared ? ` · ${r.node}` : ""}</span>
              <span className="tabular-nums text-muted">
                {r.used != null && r.total ? `${bytes(r.used)} / ${bytes(r.total)} (${pct} %)` : (r.type ?? "–")}
              </span>
            </div>
            {pct !== null && (
              <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface2">
                <div className={`h-full rounded-full ${pct >= 90 ? "bg-danger" : pct >= 75 ? "bg-warn" : "bg-accent"}`} style={{ width: `${pct}%` }} />
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function RecentTasksWidget({ cfg, ctx }: { cfg: RecentTasksConfig; ctx: WidgetContext }) {
  const q = useQuery({
    queryKey: ["tasks-widget", ctx.connId],
    queryFn: () => api<TaskList>(`/api/connections/${ctx.connId}/tasks?limit=30`),
    staleTime: 10_000,
    refetchInterval: 20_000,
  });
  if (q.isLoading) return <div className="h-24 animate-pulse rounded-xl bg-surface2" />;
  if (q.error) return <Notice kind="error">{(q.error as Error).message}</Notice>;
  const items = (q.data?.tasks ?? []).filter((t) => !cfg.only_errors || t.state === "error" || t.state === "warning").slice(0, cfg.limit);
  if (!items.length) return <p className="text-sm text-muted">{tr("Aucune tâche récente.")}</p>;
  return (
    <div className="divide-y divide-line text-xs">
      {items.map((t) => (
        <div key={t.upid} className="flex items-center justify-between gap-2 py-2">
          <div className="min-w-0">
            <p className="truncate font-medium">{t.type ?? tr("Tâche")}{t.id ? ` #${t.id}` : ""}</p>
            <p className="truncate text-muted">{t.node ?? "–"} · {t.user ?? "–"}</p>
          </div>
          <span className={`shrink-0 rounded-full px-2 py-0.5 font-medium ${
            t.state === "ok" ? "bg-ok/15 text-ok" : t.state === "error" ? "bg-danger/15 text-danger"
              : t.state === "warning" ? "bg-warn/15 text-warn" : "bg-accent/15 text-accent"}`}>
            {t.state === "running" ? tr("En cours") : t.state === "ok" ? "OK" : t.state === "warning" ? tr("Alerte") : tr("Erreur")}
          </span>
        </div>
      ))}
    </div>
  );
}

type AlertEventRow = { id: number; rule: string; subject: string; status: string; value: number | null; detail: string | null };

function AlertsPanelWidget({ cfg, ctx }: { cfg: AlertsPanelConfig; ctx: WidgetContext }) {
  const q = useQuery({
    queryKey: ["alerts-widget", ctx.connId, cfg.limit],
    queryFn: () => api<AlertEventRow[]>(`/api/connections/${ctx.connId}/alerts/events?limit=${cfg.limit}`),
    staleTime: 15_000,
    refetchInterval: 30_000,
  });
  if (q.isLoading) return <div className="h-24 animate-pulse rounded-xl bg-surface2" />;
  if (q.error) return <Notice kind="error">{(q.error as Error).message}</Notice>;
  const rows = (q.data ?? []).filter((e) => !cfg.only_active || e.status === "firing" || e.status === "pending").slice(0, cfg.limit);
  if (!rows.length) return <p className="text-sm text-ok">{tr("Aucune alerte active.")}</p>;
  return (
    <div className="divide-y divide-line text-xs">
      {rows.map((e) => (
        <div key={e.id} className="flex items-center justify-between gap-2 py-2">
          <div className="min-w-0">
            <p className="truncate font-medium">{e.rule} · {e.subject}</p>
            {e.detail && <p className="truncate text-muted">{e.detail}</p>}
          </div>
          <span className={`shrink-0 rounded-full px-2 py-0.5 font-medium ${
            e.status === "firing" ? "bg-danger/15 text-danger" : e.status === "pending" ? "bg-warn/15 text-warn" : "bg-ok/15 text-ok"}`}>
            {e.status}
          </span>
        </div>
      ))}
    </div>
  );
}

function QuickActionsWidget({ cfg, ctx }: { cfg: QuickActionsConfig; ctx: WidgetContext }) {
  if (!cfg.items.length) return <p className="text-sm text-muted">{tr("Aucun raccourci configuré.")}</p>;
  const runItem = (it: QuickActionsConfig["items"][number]) => {
    if (it.kind === "new_vm") return ctx.onOpenWizard("vm");
    if (it.kind === "new_lxc") return ctx.onOpenWizard("lxc");
    if (it.kind === "node" && it.target) return ctx.onOpenNode(it.target);
    if (it.kind === "guest" && it.vmid) {
      const g = ctx.guests.find((x) => x.vmid === it.vmid);
      if (g) return ctx.onOpenGuest(g);
    }
    if (it.kind === "page" && it.target) return ctx.onNavigatePage(it.target);
  };
  return (
    <div className={cfg.layout === "grid" ? "grid gap-2 sm:grid-cols-2" : "flex flex-wrap gap-2"}>
      {cfg.items.map((it, idx) => (
        <Button key={`${it.kind}-${it.target}-${idx}`} variant="ghost" onClick={() => runItem(it)} className="!px-3 !py-1.5 text-sm">
          {it.label}
        </Button>
      ))}
    </div>
  );
}

const NOTE_TONE: Record<NonNullable<NotesWidgetConfig["tone"]>, string> = {
  neutral: "text-fg",
  info: "rounded-xl border border-accent/30 bg-accent/10 p-3 text-fg",
  warn: "rounded-xl border border-warn/30 bg-warn/10 p-3 text-fg",
  danger: "rounded-xl border border-danger/30 bg-danger/10 p-3 text-fg",
};

function NotesWidget({ cfg }: { cfg: NotesWidgetConfig }) {
  if (!cfg.content.trim()) return <p className="text-sm text-muted">{tr("Aucune note. Utilise le bouton de configuration pour écrire.")}</p>;
  return <div className={`whitespace-pre-wrap text-sm leading-relaxed ${NOTE_TONE[cfg.tone ?? "neutral"]}`}>{cfg.content}</div>;
}

export function RenderWidget({ widget, ctx }: { widget: DashboardWidget; ctx: WidgetContext }) {
  switch (widget.type) {
    case "cluster_summary":
      return <ClusterSummaryWidget cfg={widget.config as ClusterSummaryConfig} ctx={ctx} />;
    case "kpi_stat":
      return <KpiStatWidget cfg={widget.config as KpiStatConfig} ctx={ctx} />;
    case "section_header":
      return <SectionHeaderWidget cfg={widget.config as SectionHeaderConfig} title={widget.title} />;
    case "nodes_grid":
      return <NodesGridWidget cfg={widget.config as NodesGridConfig} ctx={ctx} />;
    case "guests_list":
      return <GuestsListWidget cfg={widget.config as GuestsListConfig} ctx={ctx} />;
    case "node_chart":
      return <NodeChartWidget cfg={widget.config as NodeChartConfig} ctx={ctx} />;
    case "guest_chart":
      return <GuestChartWidget cfg={widget.config as GuestChartConfig} ctx={ctx} />;
    case "storage_usage":
      return <StorageUsageWidget cfg={widget.config as StorageUsageConfig} ctx={ctx} />;
    case "recent_tasks":
      return <RecentTasksWidget cfg={widget.config as RecentTasksConfig} ctx={ctx} />;
    case "alerts_panel":
      return <AlertsPanelWidget cfg={widget.config as AlertsPanelConfig} ctx={ctx} />;
    case "quick_actions":
      return <QuickActionsWidget cfg={widget.config as QuickActionsConfig} ctx={ctx} />;
    case "notes_widget":
      return <NotesWidget cfg={widget.config as NotesWidgetConfig} />;
  }
}
