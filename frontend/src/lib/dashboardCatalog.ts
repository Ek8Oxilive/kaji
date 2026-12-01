/** Catalogue des widgets modulaires et modèles de tableaux de bord personnalisés. */
import { T } from "./i18n";
import type { ColSpan, DashboardWidget, WidgetAccent, WidgetConfigMap, WidgetFrame, WidgetType } from "./types/dashboards";

export type WidgetMeta<K extends WidgetType = WidgetType> = {
  type: K;
  label: string;
  description: string;
  defaultTitle: string;
  defaultColSpan: ColSpan;
  defaultConfig: WidgetConfigMap[K];
};

export const WIDGET_CATALOG: WidgetMeta[] = [
  {
    type: "cluster_summary",
    label: T("Résumé du cluster"),
    description: T("Indicateurs clés : nœuds, machines actives, CPU, RAM et machines arrêtées."),
    defaultTitle: T("Résumé du cluster"),
    defaultColSpan: 12,
    defaultConfig: { show_nodes: true, show_guests: true, show_ram: true, show_cpu: true, show_stopped: true },
  },
  {
    type: "kpi_stat",
    label: T("Indicateur unique (KPI)"),
    description: T("Tuile dédiée à un seul indicateur clé (CPU, RAM, nœuds, VM, LXC) avec sous-titre."),
    defaultTitle: T("Indicateur"),
    defaultColSpan: 3,
    defaultConfig: { metric: "guests_running", subtitle: "" },
  },
  {
    type: "section_header",
    label: T("Titre de section"),
    description: T("Bandeau séparateur pour structurer un grand tableau de bord en sections."),
    defaultTitle: T("Section"),
    defaultColSpan: 12,
    defaultConfig: { description: "" },
  },
  {
    type: "nodes_grid",
    label: T("Nœuds"),
    description: T("Cartes d'état des nœuds Proxmox (tous ou sélectionnés)."),
    defaultTitle: T("Nœuds"),
    defaultColSpan: 12,
    defaultConfig: { nodes: [], columns: 3 },
  },
  {
    type: "guests_list",
    label: T("Machines filtrées"),
    description: T("Grille ou liste compacte de VM et LXC avec filtres, tri et limite."),
    defaultTitle: T("Machines"),
    defaultColSpan: 12,
    defaultConfig: { state: "all", kind: "all", node: "", pool: "", tag: "", search: "", show_filters: true, max_items: 0, sort_by: "vmid", view_mode: "cards" },
  },
  {
    type: "node_chart",
    label: T("Graphique d'un nœud"),
    description: T("Courbe historique (CPU, mémoire, réseau ou charge) d'un nœud."),
    defaultTitle: T("Métriques nœud"),
    defaultColSpan: 6,
    defaultConfig: { node: "", metric: "cpu", timeframe: "hour" },
  },
  {
    type: "guest_chart",
    label: T("Graphique d'une machine"),
    description: T("Courbe historique (CPU, mémoire, réseau ou disque) d'une VM ou d'un LXC."),
    defaultTitle: T("Métriques machine"),
    defaultColSpan: 6,
    defaultConfig: { node: "", gtype: "qemu", vmid: 0, metric: "cpu", timeframe: "hour" },
  },
  {
    type: "storage_usage",
    label: T("Stockages"),
    description: T("Espace utilisé et disponible sur les stockages du cluster."),
    defaultTitle: T("Stockages"),
    defaultColSpan: 6,
    defaultConfig: { node: "", only_active: true },
  },
  {
    type: "recent_tasks",
    label: T("Tâches récentes"),
    description: T("Dernières tâches Proxmox du cluster (statut, nœud, utilisateur)."),
    defaultTitle: T("Tâches récentes"),
    defaultColSpan: 6,
    defaultConfig: { limit: 8, only_errors: false },
  },
  {
    type: "alerts_panel",
    label: T("Alertes"),
    description: T("Alertes actives ou récentes détectées sur le cluster."),
    defaultTitle: T("Alertes"),
    defaultColSpan: 6,
    defaultConfig: { limit: 8, only_active: true },
  },
  {
    type: "quick_actions",
    label: T("Raccourcis"),
    description: T("Boutons d'accès rapide vers des pages, nœuds, machines ou assistants."),
    defaultTitle: T("Raccourcis"),
    defaultColSpan: 6,
    defaultConfig: {
      layout: "wrap",
      items: [
        { label: "Nouvelle VM", kind: "new_vm", target: "" },
        { label: "Nouveau LXC", kind: "new_lxc", target: "" },
        { label: "Tâches", kind: "page", target: "tasks" },
        { label: "Stockage", kind: "page", target: "storage" },
      ],
    },
  },
  {
    type: "notes_widget",
    label: T("Bloc-notes"),
    description: T("Notes libres, rappels d'exploitation ou bandeaux d'information."),
    defaultTitle: T("Notes"),
    defaultColSpan: 6,
    defaultConfig: { content: "", tone: "neutral" },
  },
];

export const WIDGET_ACCENTS: { value: WidgetAccent; label: string }[] = [
  { value: "default", label: T("Neutre") },
  { value: "accent", label: T("Accent") },
  { value: "ok", label: T("Vert (OK)") },
  { value: "warn", label: T("Ambre (Attention)") },
  { value: "danger", label: T("Rouge (Critique)") },
];

export const WIDGET_FRAMES: { value: WidgetFrame; label: string }[] = [
  { value: "auto", label: T("Automatique") },
  { value: "none", label: T("Sans cadre (transparent)") },
  { value: "card", label: T("Carte") },
];

export const COL_SPANS: { value: ColSpan; label: string }[] = [
  { value: 3, label: "1/4" },
  { value: 4, label: "1/3" },
  { value: 6, label: "1/2" },
  { value: 8, label: "2/3" },
  { value: 12, label: "100 %" },
];

export function newWidgetId(): string {
  return `w_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
}

export function createWidget<K extends WidgetType>(type: K, title?: string): DashboardWidget<K> {
  const meta = WIDGET_CATALOG.find((m) => m.type === type) as WidgetMeta<K>;
  return {
    id: newWidgetId(),
    type,
    title: title ?? meta.defaultTitle,
    col_span: meta.defaultColSpan,
    config: structuredClone(meta.defaultConfig),
  };
}

export type DashboardPreset = {
  id: "blank" | "production" | "monitoring";
  label: string;
  description: string;
  build: () => DashboardWidget[];
};

export const DASHBOARD_PRESETS: DashboardPreset[] = [
  {
    id: "blank",
    label: T("Vierge"),
    description: T("Commencer avec une page vide et ajouter tes propres widgets."),
    build: () => [],
  },
  {
    id: "production",
    label: T("Vue Production"),
    description: T("Résumé cluster, alertes, machines actives et raccourcis."),
    build: () => [
      createWidget("cluster_summary"),
      { ...createWidget("alerts_panel"), col_span: 6 },
      { ...createWidget("quick_actions"), col_span: 6 },
      { ...createWidget("guests_list"), config: { state: "running", kind: "all", node: "", pool: "", tag: "", search: "", show_filters: true, max_items: 0 } },
    ],
  },
  {
    id: "monitoring",
    label: T("Supervision & Métriques"),
    description: T("Résumé, graphique nœud, stockages et tâches récentes."),
    build: () => [
      createWidget("cluster_summary"),
      { ...createWidget("node_chart"), col_span: 6 },
      { ...createWidget("storage_usage"), col_span: 6 },
      { ...createWidget("recent_tasks"), col_span: 12 },
    ],
  },
];
