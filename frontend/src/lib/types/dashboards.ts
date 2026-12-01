/** Types des tableaux de bord personnalisés et modulaires (`/api/dashboards`). */

export type WidgetType =
  | "cluster_summary"
  | "kpi_stat"
  | "section_header"
  | "nodes_grid"
  | "guests_list"
  | "node_chart"
  | "guest_chart"
  | "storage_usage"
  | "recent_tasks"
  | "alerts_panel"
  | "quick_actions"
  | "notes_widget";

export type ColSpan = 3 | 4 | 6 | 8 | 12;
export type WidgetAccent = "default" | "accent" | "ok" | "warn" | "danger";
export type WidgetFrame = "auto" | "card" | "none";

export type KpiStatMetric =
  | "nodes_online"
  | "guests_running"
  | "guests_total"
  | "cpu_pct"
  | "ram_pct"
  | "ram_used"
  | "vms_count"
  | "lxc_count";

export type KpiStatConfig = {
  metric: KpiStatMetric;
  subtitle: string;
};

export type SectionHeaderConfig = {
  description: string;
};

export type ClusterSummaryConfig = {
  show_nodes: boolean;
  show_guests: boolean;
  show_ram: boolean;
  show_cpu: boolean;
  show_stopped: boolean;
};

export type NodesGridConfig = {
  nodes: string[];
  columns?: 1 | 2 | 3 | 4;
};

export type GuestsListConfig = {
  state: "all" | "running" | "paused" | "stopped";
  kind: "all" | "qemu" | "lxc";
  node: string;
  pool: string;
  tag: string;
  search: string;
  show_filters: boolean;
  max_items: number;
  sort_by?: "vmid" | "name" | "cpu" | "mem";
  view_mode?: "cards" | "compact";
};

export type NodeChartConfig = {
  node: string;
  metric: "cpu" | "mem" | "net" | "load";
  timeframe: "hour" | "day" | "week" | "month" | "year";
};

export type GuestChartConfig = {
  node: string;
  gtype: "qemu" | "lxc";
  vmid: number;
  metric: "cpu" | "mem" | "net" | "disk";
  timeframe: "hour" | "day" | "week" | "month" | "year";
};

export type StorageUsageConfig = {
  node: string;
  only_active: boolean;
};

export type RecentTasksConfig = {
  limit: number;
  only_errors: boolean;
};

export type AlertsPanelConfig = {
  limit: number;
  only_active: boolean;
};

export type QuickActionItem = {
  label: string;
  kind: "page" | "node" | "guest" | "new_vm" | "new_lxc";
  target: string;
  gtype?: "qemu" | "lxc" | null;
  vmid?: number | null;
};

export type QuickActionsConfig = {
  items: QuickActionItem[];
  layout?: "wrap" | "grid";
};

export type NotesWidgetConfig = {
  content: string;
  tone?: "neutral" | "info" | "warn" | "danger";
};

export type WidgetConfigMap = {
  cluster_summary: ClusterSummaryConfig;
  kpi_stat: KpiStatConfig;
  section_header: SectionHeaderConfig;
  nodes_grid: NodesGridConfig;
  guests_list: GuestsListConfig;
  node_chart: NodeChartConfig;
  guest_chart: GuestChartConfig;
  storage_usage: StorageUsageConfig;
  recent_tasks: RecentTasksConfig;
  alerts_panel: AlertsPanelConfig;
  quick_actions: QuickActionsConfig;
  notes_widget: NotesWidgetConfig;
};

export type DashboardWidget<T extends WidgetType = WidgetType> = {
  id: string;
  type: T;
  title: string;
  col_span: ColSpan;
  accent?: WidgetAccent;
  frame?: WidgetFrame;
  compact?: boolean;
  hide_header?: boolean;
  config: WidgetConfigMap[T];
};

export type CustomDashboard = {
  id: number;
  name: string;
  is_default: boolean;
  widgets: DashboardWidget[];
  created_at: string | null;
  updated_at: string | null;
};
