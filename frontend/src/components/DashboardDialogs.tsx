/** Fenêtres de création, ajout et configuration des tableaux de bord personnalisés. */
import { useState } from "react";
import type { Guest, NodeInfo } from "../lib/api";
import { COL_SPANS, DASHBOARD_PRESETS, WIDGET_ACCENTS, WIDGET_CATALOG, WIDGET_FRAMES, createWidget, type DashboardPreset } from "../lib/dashboardCatalog";
import { tr } from "../lib/i18n";
import type {
  AlertsPanelConfig,
  ClusterSummaryConfig,
  ColSpan,
  CustomDashboard,
  DashboardWidget,
  GuestChartConfig,
  GuestsListConfig,
  KpiStatConfig,
  NodeChartConfig,
  NodesGridConfig,
  NotesWidgetConfig,
  QuickActionItem,
  QuickActionsConfig,
  RecentTasksConfig,
  SectionHeaderConfig,
  StorageUsageConfig,
  WidgetAccent,
  WidgetFrame,
  WidgetType,
} from "../lib/types/dashboards";
import { Modal } from "./Modal";
import { Button } from "./ui";

export function CreateDashboardDialog({
  existing,
  onClose,
  onCreate,
  busy,
  error,
}: {
  existing: CustomDashboard[];
  onClose: () => void;
  onCreate: (name: string, isDefault: boolean, widgets: DashboardWidget[]) => void;
  busy?: boolean;
  error?: string | null;
}) {
  const [name, setName] = useState("");
  const [isDefault, setIsDefault] = useState(false);
  const [source, setSource] = useState<string>("production");
  const [importText, setImportText] = useState("");
  const [importErr, setImportErr] = useState<string | null>(null);

  const handleFile = async (file: File | undefined) => {
    if (!file) return;
    try {
      const txt = await file.text();
      setImportText(txt);
      setImportErr(null);
      const parsed = JSON.parse(txt) as { name?: string };
      if (!name.trim() && typeof parsed.name === "string" && parsed.name.trim()) {
        setName(parsed.name.trim().slice(0, 80));
      }
    } catch {
      setImportErr(tr("Fichier JSON invalide."));
    }
  };

  const handleSubmit = () => {
    const clean = name.trim();
    if (!clean) return;
    if (source === "import") {
      try {
        const parsed = JSON.parse(importText) as { widgets?: DashboardWidget[] } | DashboardWidget[];
        const widgets = Array.isArray(parsed) ? parsed : parsed.widgets;
        if (!Array.isArray(widgets)) {
          setImportErr(tr("Le JSON doit contenir une liste « widgets »."));
          return;
        }
        setImportErr(null);
        onCreate(clean, isDefault, widgets);
      } catch {
        setImportErr(tr("JSON invalide."));
      }
      return;
    }
    if (source.startsWith("copy:")) {
      const id = Number(source.slice(5));
      const found = existing.find((d) => d.id === id);
      onCreate(clean, isDefault, found ? structuredClone(found.widgets) : []);
      return;
    }
    const preset = DASHBOARD_PRESETS.find((p) => p.id === (source as DashboardPreset["id"])) ?? DASHBOARD_PRESETS[0];
    onCreate(clean, isDefault, preset.build());
  };

  return (
    <Modal title={tr("Nouveau tableau de bord")} onClose={onClose} onSubmit={handleSubmit}
      submitLabel={tr("Créer")} busy={busy} error={importErr ?? error} canSubmit={name.trim().length > 0}>
      <label className="block space-y-1 text-sm">
        <span className="text-muted">{tr("Nom")}</span>
        <input className="field" placeholder={tr("Ex. Production, Stockage…")} value={name} onChange={(e) => setName(e.target.value)} maxLength={80} autoFocus />
      </label>
      <div className="space-y-2 text-sm">
        <span className="text-muted">{tr("Modèle de départ")}</span>
        <div className="space-y-2">
          {DASHBOARD_PRESETS.map((p) => (
            <label key={p.id} className={`flex cursor-pointer items-start gap-2.5 rounded-xl border p-3 transition ${source === p.id ? "border-accent bg-accent/10" : "border-line hover:bg-surface2"}`}>
              <input type="radio" name="preset" checked={source === p.id} onChange={() => setSource(p.id)} className="mt-0.5" />
              <div>
                <p className="font-medium">{tr(p.label)}</p>
                <p className="text-xs text-muted">{tr(p.description)}</p>
              </div>
            </label>
          ))}
          {existing.map((d) => (
            <label key={d.id} className={`flex cursor-pointer items-start gap-2.5 rounded-xl border p-3 transition ${source === `copy:${d.id}` ? "border-accent bg-accent/10" : "border-line hover:bg-surface2"}`}>
              <input type="radio" name="preset" checked={source === `copy:${d.id}`} onChange={() => setSource(`copy:${d.id}`)} className="mt-0.5" />
              <div>
                <p className="font-medium">{tr("Dupliquer « {name} »", { name: d.name })}</p>
                <p className="text-xs text-muted">{tr("{n} widget(s)", { n: d.widgets.length })}</p>
              </div>
            </label>
          ))}
          <label className={`flex cursor-pointer items-start gap-2.5 rounded-xl border p-3 transition ${source === "import" ? "border-accent bg-accent/10" : "border-line hover:bg-surface2"}`}>
            <input type="radio" name="preset" checked={source === "import"} onChange={() => setSource("import")} className="mt-0.5" />
            <div className="w-full space-y-2">
              <p className="font-medium">{tr("Importer depuis un JSON")}</p>
              <p className="text-xs text-muted">{tr("Restaurer ou partager un tableau de bord exporté.")}</p>
              {source === "import" && (
                <div className="space-y-2 pt-1" onClick={(e) => e.stopPropagation()}>
                  <input type="file" accept=".json,application/json" className="block text-xs text-muted"
                    onChange={(e) => void handleFile(e.target.files?.[0])} />
                  <textarea className="field min-h-24 font-mono text-xs" placeholder='{"name": "...", "widgets": [...]}'
                    value={importText} onChange={(e) => setImportText(e.target.value)} />
                </div>
              )}
            </div>
          </label>
        </div>
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={isDefault} onChange={(e) => setIsDefault(e.target.checked)} />
        <span>{tr("Définir comme tableau de bord par défaut")}</span>
      </label>
    </Modal>
  );
}

export function WidgetCatalogDialog({
  onClose,
  onAdd,
}: {
  onClose: () => void;
  onAdd: (w: DashboardWidget) => void;
}) {
  return (
    <Modal title={tr("Ajouter un widget")} subtitle={tr("Choisis un module à ajouter à ton tableau de bord.")}
      onClose={onClose} onSubmit={onClose} submitLabel={tr("Fermer")} wide>
      <div className="grid gap-3 sm:grid-cols-2">
        {WIDGET_CATALOG.map((m) => (
          <button key={m.type} type="button"
            onClick={() => { onAdd(createWidget(m.type as WidgetType, tr(m.defaultTitle))); onClose(); }}
            className="flex flex-col items-start gap-1 rounded-xl border border-line bg-surface2/50 p-3.5 text-left transition hover:border-accent hover:bg-surface2">
            <span className="font-medium text-fg">{tr(m.label)}</span>
            <span className="text-xs text-muted">{tr(m.description)}</span>
          </button>
        ))}
      </div>
    </Modal>
  );
}

export function WidgetConfigDialog({
  widget,
  nodes,
  guests,
  onClose,
  onSave,
}: {
  widget: DashboardWidget;
  nodes: NodeInfo[];
  guests: Guest[];
  onClose: () => void;
  onSave: (updated: DashboardWidget) => void;
}) {
  const [title, setTitle] = useState(widget.title);
  const [colSpan, setColSpan] = useState<ColSpan>(widget.col_span);
  const [accent, setAccent] = useState<WidgetAccent>(widget.accent ?? "default");
  const [frame, setFrame] = useState<WidgetFrame>(widget.frame ?? "auto");
  const [compact, setCompact] = useState(Boolean(widget.compact));
  const [hideHeader, setHideHeader] = useState(Boolean(widget.hide_header));
  const [cfg, setCfg] = useState<Record<string, unknown>>(structuredClone(widget.config) as Record<string, unknown>);

  const pools = [...new Set(guests.map((g) => g.pool).filter((p): p is string => !!p))].sort();
  const tags = [...new Set(guests.flatMap((g) => g.tags ?? []))].sort();
  const realGuests = guests.filter((g) => !g.template);

  const save = () => {
    const clean = title.trim();
    if (!clean) return;
    onSave({
      ...widget,
      title: clean,
      col_span: colSpan,
      accent,
      frame,
      compact,
      hide_header: hideHeader,
      config: cfg as DashboardWidget["config"],
    });
    onClose();
  };

  const setField = (k: string, v: unknown) => setCfg((prev) => ({ ...prev, [k]: v }));

  return (
    <Modal title={tr("Configurer le widget")} onClose={onClose} onSubmit={save} submitLabel={tr("Enregistrer")} canSubmit={title.trim().length > 0} wide>
      <div className="grid gap-3 sm:grid-cols-4">
        <label className="block space-y-1 text-sm sm:col-span-2">
          <span className="text-muted">{tr("Titre du widget")}</span>
          <input className="field" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={80} />
        </label>
        <label className="block space-y-1 text-sm">
          <span className="text-muted">{tr("Largeur")}</span>
          <select className="field" value={colSpan} onChange={(e) => setColSpan(Number(e.target.value) as ColSpan)}>
            {COL_SPANS.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
        </label>
        <label className="block space-y-1 text-sm">
          <span className="text-muted">{tr("Couleur")}</span>
          <select className="field" value={accent} onChange={(e) => setAccent(e.target.value as WidgetAccent)}>
            {WIDGET_ACCENTS.map((a) => <option key={a.value} value={a.value}>{tr(a.label)}</option>)}
          </select>
        </label>
        <label className="block space-y-1 text-sm sm:col-span-2">
          <span className="text-muted">{tr("Cadre du widget")}</span>
          <select className="field" value={frame} onChange={(e) => setFrame(e.target.value as WidgetFrame)}>
            {WIDGET_FRAMES.map((f) => <option key={f.value} value={f.value}>{tr(f.label)}</option>)}
          </select>
        </label>
      </div>
      <div className="flex flex-wrap gap-4 text-sm">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={compact} onChange={(e) => setCompact(e.target.checked)} />
          <span>{tr("Mode compact")}</span>
        </label>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={hideHeader} onChange={(e) => setHideHeader(e.target.checked)} />
          <span>{tr("Masquer l'en-tête hors édition")}</span>
        </label>
      </div>

      {widget.type === "kpi_stat" && (() => {
        const c = cfg as KpiStatConfig;
        return (
          <div className="grid gap-3 sm:grid-cols-2 text-sm">
            <label className="space-y-1">
              <span className="text-muted">{tr("Indicateur")}</span>
              <select className="field" value={c.metric} onChange={(e) => setField("metric", e.target.value)}>
                <option value="guests_running">{tr("Machines actives")}</option>
                <option value="guests_total">{tr("Total machines")}</option>
                <option value="nodes_online">{tr("Nœuds en ligne")}</option>
                <option value="cpu_pct">{tr("CPU du cluster (%)")}</option>
                <option value="ram_pct">{tr("RAM du cluster (%)")}</option>
                <option value="ram_used">{tr("RAM utilisée")}</option>
                <option value="vms_count">{tr("Nombre de VM")}</option>
                <option value="lxc_count">{tr("Nombre de LXC")}</option>
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-muted">{tr("Sous-titre personnalisé (optionnel)")}</span>
              <input className="field" value={c.subtitle ?? ""} maxLength={80} onChange={(e) => setField("subtitle", e.target.value)} />
            </label>
          </div>
        );
      })()}

      {widget.type === "section_header" && (() => {
        const c = cfg as SectionHeaderConfig;
        return (
          <label className="block space-y-1 text-sm">
            <span className="text-muted">{tr("Description (optionnelle)")}</span>
            <input className="field" value={c.description ?? ""} maxLength={200} onChange={(e) => setField("description", e.target.value)} />
          </label>
        );
      })()}

      {widget.type === "cluster_summary" && (() => {
        const c = cfg as ClusterSummaryConfig;
        const opts: [keyof ClusterSummaryConfig, string][] = [
          ["show_nodes", tr("Nœuds en ligne")],
          ["show_guests", tr("Machines actives")],
          ["show_cpu", tr("CPU du cluster")],
          ["show_ram", tr("RAM du cluster")],
          ["show_stopped", tr("Machines arrêtées")],
        ];
        return (
          <div className="space-y-2 text-sm">
            <span className="text-muted">{tr("Indicateurs affichés")}</span>
            <div className="grid gap-2 sm:grid-cols-2">
              {opts.map(([k, lbl]) => (
                <label key={k} className="flex items-center gap-2">
                  <input type="checkbox" checked={Boolean(c[k])} onChange={(e) => setField(k, e.target.checked)} />
                  <span>{lbl}</span>
                </label>
              ))}
            </div>
          </div>
        );
      })()}

      {widget.type === "nodes_grid" && (() => {
        const c = cfg as NodesGridConfig;
        const toggle = (name: string) => {
          const cur = c.nodes ?? [];
          setField("nodes", cur.includes(name) ? cur.filter((n) => n !== name) : [...cur, name]);
        };
        return (
          <div className="space-y-3 text-sm">
            <label className="block space-y-1 sm:w-48">
              <span className="text-muted">{tr("Colonnes")}</span>
              <select className="field" value={c.columns ?? 3} onChange={(e) => setField("columns", Number(e.target.value))}>
                <option value={1}>1</option><option value={2}>2</option><option value={3}>3</option><option value={4}>4</option>
              </select>
            </label>
            <div className="space-y-2">
              <span className="text-muted">{tr("Nœuds à afficher (aucun coché = tous)")}</span>
              <div className="flex flex-wrap gap-3">
                {nodes.map((n) => (
                  <label key={n.node} className="flex items-center gap-2">
                    <input type="checkbox" checked={(c.nodes ?? []).includes(n.node)} onChange={() => toggle(n.node)} />
                    <span>{n.node}</span>
                  </label>
                ))}
              </div>
            </div>
          </div>
        );
      })()}

      {widget.type === "guests_list" && (() => {
        const c = cfg as GuestsListConfig;
        return (
          <div className="grid gap-3 sm:grid-cols-2 text-sm">
            <label className="space-y-1">
              <span className="text-muted">{tr("État")}</span>
              <select className="field" value={c.state} onChange={(e) => setField("state", e.target.value)}>
                <option value="all">{tr("Tous les états")}</option><option value="running">{tr("En marche")}</option>
                <option value="paused">{tr("En pause")}</option><option value="stopped">{tr("Arrêtées")}</option>
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-muted">{tr("Type")}</span>
              <select className="field" value={c.kind} onChange={(e) => setField("kind", e.target.value)}>
                <option value="all">{tr("VM + LXC")}</option><option value="qemu">{tr("VM")}</option><option value="lxc">{tr("LXC")}</option>
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-muted">{tr("Nœud")}</span>
              <select className="field" value={c.node} onChange={(e) => setField("node", e.target.value)}>
                <option value="">{tr("Tous les nœuds")}</option>
                {nodes.map((n) => <option key={n.node} value={n.node}>{n.node}</option>)}
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-muted">{tr("Pool")}</span>
              <select className="field" value={c.pool} onChange={(e) => setField("pool", e.target.value)}>
                <option value="">{tr("Tous les pools")}</option>
                {pools.map((p) => <option key={p} value={p}>{p}</option>)}
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-muted">{tr("Étiquette")}</span>
              <select className="field" value={c.tag} onChange={(e) => setField("tag", e.target.value)}>
                <option value="">{tr("Toutes les étiquettes")}</option>
                {tags.map((t) => <option key={t} value={t}>{t}</option>)}
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-muted">{tr("Nombre max (0 = illimité)")}</span>
              <input type="number" min={0} max={200} className="field" value={c.max_items} onChange={(e) => setField("max_items", Math.max(0, Math.min(200, Number(e.target.value) || 0)))} />
            </label>
            <label className="space-y-1">
              <span className="text-muted">{tr("Trier par")}</span>
              <select className="field" value={c.sort_by ?? "vmid"} onChange={(e) => setField("sort_by", e.target.value)}>
                <option value="vmid">{tr("VMID")}</option>
                <option value="name">{tr("Nom")}</option>
                <option value="cpu">{tr("CPU décroissant")}</option>
                <option value="mem">{tr("RAM décroissante")}</option>
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-muted">{tr("Affichage")}</span>
              <select className="field" value={c.view_mode ?? "cards"} onChange={(e) => setField("view_mode", e.target.value)}>
                <option value="cards">{tr("Cartes")}</option>
                <option value="compact">{tr("Liste compacte")}</option>
              </select>
            </label>
            <label className="flex items-center gap-2 sm:col-span-2">
              <input type="checkbox" checked={c.show_filters} onChange={(e) => setField("show_filters", e.target.checked)} />
              <span>{tr("Afficher la barre de filtres rapides dans le widget")}</span>
            </label>
          </div>
        );
      })()}

      {widget.type === "node_chart" && (() => {
        const c = cfg as NodeChartConfig;
        return (
          <div className="grid gap-3 sm:grid-cols-3 text-sm">
            <label className="space-y-1">
              <span className="text-muted">{tr("Nœud")}</span>
              <select className="field" value={c.node} onChange={(e) => setField("node", e.target.value)}>
                <option value="">{tr("Premier nœud en ligne")}</option>
                {nodes.map((n) => <option key={n.node} value={n.node}>{n.node}</option>)}
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-muted">{tr("Métrique")}</span>
              <select className="field" value={c.metric} onChange={(e) => setField("metric", e.target.value)}>
                <option value="cpu">{tr("Processeur")}</option><option value="mem">{tr("Mémoire")}</option>
                <option value="net">{tr("Réseau")}</option><option value="load">{tr("Charge")}</option>
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-muted">{tr("Période")}</span>
              <select className="field" value={c.timeframe} onChange={(e) => setField("timeframe", e.target.value)}>
                <option value="hour">{tr("Heure")}</option><option value="day">{tr("Jour")}</option>
                <option value="week">{tr("Semaine")}</option><option value="month">{tr("Mois")}</option><option value="year">{tr("Année")}</option>
              </select>
            </label>
          </div>
        );
      })()}

      {widget.type === "guest_chart" && (() => {
        const c = cfg as GuestChartConfig;
        const selectedKey = c.vmid ? `${c.node}:${c.gtype}:${c.vmid}` : "";
        return (
          <div className="grid gap-3 sm:grid-cols-3 text-sm">
            <label className="space-y-1 sm:col-span-3">
              <span className="text-muted">{tr("Machine")}</span>
              <select className="field" value={selectedKey} onChange={(e) => {
                const [node, gtype, vmid] = e.target.value.split(":");
                setCfg((prev) => ({ ...prev, node: node ?? "", gtype: (gtype as "qemu" | "lxc") ?? "qemu", vmid: Number(vmid) || 0 }));
              }}>
                <option value="">{tr("Première machine disponible")}</option>
                {realGuests.map((g) => (
                  <option key={`${g.node}:${g.type}:${g.vmid}`} value={`${g.node}:${g.type}:${g.vmid}`}>
                    #{g.vmid} {g.name ?? ""} ({g.type.toUpperCase()} · {g.node})
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1 sm:col-span-2">
              <span className="text-muted">{tr("Métrique")}</span>
              <select className="field" value={c.metric} onChange={(e) => setField("metric", e.target.value)}>
                <option value="cpu">{tr("Processeur")}</option><option value="mem">{tr("Mémoire")}</option>
                <option value="net">{tr("Réseau")}</option><option value="disk">{tr("Disque")}</option>
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-muted">{tr("Période")}</span>
              <select className="field" value={c.timeframe} onChange={(e) => setField("timeframe", e.target.value)}>
                <option value="hour">{tr("Heure")}</option><option value="day">{tr("Jour")}</option>
                <option value="week">{tr("Semaine")}</option><option value="month">{tr("Mois")}</option><option value="year">{tr("Année")}</option>
              </select>
            </label>
          </div>
        );
      })()}

      {widget.type === "storage_usage" && (() => {
        const c = cfg as StorageUsageConfig;
        return (
          <div className="space-y-3 text-sm">
            <label className="block space-y-1">
              <span className="text-muted">{tr("Nœud")}</span>
              <select className="field" value={c.node} onChange={(e) => setField("node", e.target.value)}>
                <option value="">{tr("Tous les nœuds")}</option>
                {nodes.map((n) => <option key={n.node} value={n.node}>{n.node}</option>)}
              </select>
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={c.only_active} onChange={(e) => setField("only_active", e.target.checked)} />
              <span>{tr("Uniquement les stockages actifs")}</span>
            </label>
          </div>
        );
      })()}

      {widget.type === "recent_tasks" && (() => {
        const c = cfg as RecentTasksConfig;
        return (
          <div className="space-y-3 text-sm">
            <label className="block space-y-1">
              <span className="text-muted">{tr("Nombre de tâches")}</span>
              <input type="number" min={1} max={30} className="field" value={c.limit} onChange={(e) => setField("limit", Math.max(1, Math.min(30, Number(e.target.value) || 8)))} />
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={c.only_errors} onChange={(e) => setField("only_errors", e.target.checked)} />
              <span>{tr("Uniquement les erreurs et avertissements")}</span>
            </label>
          </div>
        );
      })()}

      {widget.type === "alerts_panel" && (() => {
        const c = cfg as AlertsPanelConfig;
        return (
          <div className="space-y-3 text-sm">
            <label className="block space-y-1">
              <span className="text-muted">{tr("Nombre d'alertes")}</span>
              <input type="number" min={1} max={30} className="field" value={c.limit} onChange={(e) => setField("limit", Math.max(1, Math.min(30, Number(e.target.value) || 8)))} />
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={c.only_active} onChange={(e) => setField("only_active", e.target.checked)} />
              <span>{tr("Uniquement les alertes actives")}</span>
            </label>
          </div>
        );
      })()}

      {widget.type === "quick_actions" && (() => {
        const c = cfg as QuickActionsConfig;
        const items = c.items ?? [];
        const updateItem = (idx: number, patch: Partial<QuickActionItem>) =>
          setField("items", items.map((it, i) => (i === idx ? { ...it, ...patch } : it)));
        const addItem = () => {
          if (items.length >= 12) return;
          setField("items", [...items, { label: tr("Tâches"), kind: "page", target: "tasks" }]);
        };
        const removeItem = (idx: number) => setField("items", items.filter((_, i) => i !== idx));
        return (
          <div className="space-y-3 text-sm">
            <label className="block space-y-1 sm:w-48">
              <span className="text-muted">{tr("Disposition")}</span>
              <select className="field" value={c.layout ?? "wrap"} onChange={(e) => setField("layout", e.target.value)}>
                <option value="wrap">{tr("En ligne (pilules)")}</option>
                <option value="grid">{tr("Grille 2 colonnes")}</option>
              </select>
            </label>
            <div className="flex items-center justify-between">
              <span className="text-muted">{tr("Boutons de raccourci")}</span>
              <Button type="button" variant="ghost" onClick={addItem} disabled={items.length >= 12} className="!px-2.5 !py-1 text-xs">{tr("+ Ajouter")}</Button>
            </div>
            <div className="space-y-2">
              {items.map((it, idx) => (
                <div key={idx} className="flex flex-wrap items-center gap-2 rounded-xl border border-line p-2">
                  <input className="field !w-36 !py-1 text-xs" placeholder={tr("Libellé")} value={it.label} maxLength={50}
                    onChange={(e) => updateItem(idx, { label: e.target.value })} />
                  <select className="field !w-auto !py-1 text-xs" value={it.kind}
                    onChange={(e) => updateItem(idx, { kind: e.target.value as QuickActionItem["kind"], target: "" })}>
                    <option value="page">{tr("Page")}</option><option value="node">{tr("Nœud")}</option>
                    <option value="guest">{tr("Machine")}</option><option value="new_vm">{tr("Nouvelle VM")}</option><option value="new_lxc">{tr("Nouveau LXC")}</option>
                  </select>
                  {it.kind === "page" && (
                    <select className="field !w-auto !py-1 text-xs" value={it.target} onChange={(e) => updateItem(idx, { target: e.target.value })}>
                      <option value="storage">{tr("Stockage")}</option><option value="backups">{tr("Sauvegardes")}</option>
                      <option value="ceph">{tr("Ceph")}</option><option value="tasks">{tr("Tâches")}</option>
                      <option value="network">{tr("Réseau")}</option><option value="ha">HA</option>
                      <option value="cluster">{tr("Cluster")}</option><option value="datacenter">{tr("Datacenter")}</option>
                    </select>
                  )}
                  {it.kind === "node" && (
                    <select className="field !w-auto !py-1 text-xs" value={it.target} onChange={(e) => updateItem(idx, { target: e.target.value })}>
                      <option value="">{tr("Choisir…")}</option>
                      {nodes.map((n) => <option key={n.node} value={n.node}>{n.node}</option>)}
                    </select>
                  )}
                  {it.kind === "guest" && (
                    <select className="field !w-auto !py-1 text-xs" value={it.vmid ? String(it.vmid) : ""}
                      onChange={(e) => {
                        const g = realGuests.find((x) => x.vmid === Number(e.target.value));
                        updateItem(idx, { vmid: g?.vmid ?? null, gtype: g?.type ?? null, target: g?.node ?? "" });
                      }}>
                      <option value="">{tr("Choisir…")}</option>
                      {realGuests.map((g) => <option key={g.vmid} value={g.vmid}>#{g.vmid} {g.name ?? ""}</option>)}
                    </select>
                  )}
                  <button type="button" onClick={() => removeItem(idx)} className="ml-auto text-xs text-danger hover:underline">{tr("Retirer")}</button>
                </div>
              ))}
            </div>
          </div>
        );
      })()}

      {widget.type === "notes_widget" && (() => {
        const c = cfg as NotesWidgetConfig;
        return (
          <div className="space-y-3 text-sm">
            <label className="block space-y-1 sm:w-48">
              <span className="text-muted">{tr("Style")}</span>
              <select className="field" value={c.tone ?? "neutral"} onChange={(e) => setField("tone", e.target.value)}>
                <option value="neutral">{tr("Standard")}</option>
                <option value="info">{tr("Information")}</option>
                <option value="warn">{tr("Avertissement")}</option>
                <option value="danger">{tr("Critique")}</option>
              </select>
            </label>
            <label className="block space-y-1">
              <span className="text-muted">{tr("Contenu")}</span>
              <textarea className="field min-h-36" value={c.content} maxLength={4000} onChange={(e) => setField("content", e.target.value)} />
            </label>
          </div>
        );
      })()}
    </Modal>
  );
}
