/** Affichage et édition modulaire d'un tableau de bord personnalisé (grille 12 colonnes, glisser-déposer, redimensionnement et configuration). */
import { useState } from "react";
import { COL_SPANS, newWidgetId } from "../lib/dashboardCatalog";
import { tr } from "../lib/i18n";
import type { ColSpan, CustomDashboard, DashboardWidget, WidgetAccent, WidgetType } from "../lib/types/dashboards";
import { ConfirmDialog } from "./ConfirmDialog";
import { WidgetCatalogDialog, WidgetConfigDialog } from "./DashboardDialogs";
import { RenderWidget, type WidgetContext } from "./DashboardWidgets";
import { Button, Notice } from "./ui";

const SPAN_CLASS: Record<ColSpan, string> = {
  3: "lg:col-span-3",
  4: "lg:col-span-4",
  6: "lg:col-span-6",
  8: "lg:col-span-8",
  12: "lg:col-span-12",
};

const ACCENT_CLASS: Record<WidgetAccent, string> = {
  default: "",
  accent: "border-l-4 border-l-accent",
  ok: "border-l-4 border-l-ok",
  warn: "border-l-4 border-l-warn",
  danger: "border-l-4 border-l-danger",
};

const SELF_CONTAINED_TYPES = new Set<WidgetType>([
  "cluster_summary",
  "nodes_grid",
  "guests_list",
  "node_chart",
  "guest_chart",
  "section_header",
]);

function isFramed(w: DashboardWidget): boolean {
  const f = w.frame ?? "auto";
  if (f === "card") return true;
  if (f === "none") return false;
  return !SELF_CONTAINED_TYPES.has(w.type);
}

export function CustomDashboardView({
  dashboard,
  ctx,
  saving,
  error,
  onSave,
  onDelete,
}: {
  dashboard: CustomDashboard;
  ctx: WidgetContext;
  saving?: boolean;
  error?: string | null;
  onSave: (patch: { name: string; is_default: boolean; widgets: DashboardWidget[] }) => void;
  onDelete: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [catalog, setCatalog] = useState(false);
  const [configTarget, setConfigTarget] = useState<DashboardWidget | null>(null);
  const [confirmDel, setConfirmDel] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [draftName, setDraftName] = useState(dashboard.name);
  const [dragId, setDragId] = useState<string | null>(null);
  const [dragOverId, setDragOverId] = useState<string | null>(null);

  const widgets = dashboard.widgets;

  const commitWidgets = (next: DashboardWidget[]) => {
    onSave({ name: dashboard.name, is_default: dashboard.is_default, widgets: next });
  };

  const moveWidget = (idx: number, dir: -1 | 1) => {
    const target = idx + dir;
    if (target < 0 || target >= widgets.length) return;
    const copy = [...widgets];
    const [moved] = copy.splice(idx, 1);
    copy.splice(target, 0, moved);
    commitWidgets(copy);
  };

  const dropOn = (targetId: string) => {
    if (!dragId || dragId === targetId) return;
    const from = widgets.findIndex((w) => w.id === dragId);
    const to = widgets.findIndex((w) => w.id === targetId);
    if (from === -1 || to === -1) return;
    const copy = [...widgets];
    const [moved] = copy.splice(from, 1);
    copy.splice(to, 0, moved);
    setDragId(null);
    commitWidgets(copy);
  };

  const setSpan = (id: string, col_span: ColSpan) => {
    commitWidgets(widgets.map((w) => (w.id === id ? { ...w, col_span } : w)));
  };

  const removeWidget = (id: string) => {
    commitWidgets(widgets.filter((w) => w.id !== id));
  };

  const updateWidget = (updated: DashboardWidget) => {
    commitWidgets(widgets.map((w) => (w.id === updated.id ? updated : w)));
  };

  const addWidget = (w: DashboardWidget) => {
    commitWidgets([...widgets, w]);
  };

  const duplicateWidget = (idx: number) => {
    const src = widgets[idx];
    if (!src) return;
    const copy: DashboardWidget = {
      ...structuredClone(src),
      id: newWidgetId(),
      title: `${src.title} (copie)`.slice(0, 80),
    };
    const next = [...widgets];
    next.splice(idx + 1, 0, copy);
    commitWidgets(next);
  };

  const exportJson = () => {
    const payload = JSON.stringify({ name: dashboard.name, widgets }, null, 2);
    const blob = new Blob([payload], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${dashboard.name.toLowerCase().replace(/[^a-z0-9_-]+/g, "-") || "dashboard"}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const submitRename = () => {
    const clean = draftName.trim();
    setRenaming(false);
    if (clean && clean !== dashboard.name) {
      onSave({ name: clean, is_default: dashboard.is_default, widgets });
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-line bg-surface/60 px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          {renaming ? (
            <form onSubmit={(e) => { e.preventDefault(); submitRename(); }} className="flex items-center gap-2">
              <input className="field !w-52 !py-1 text-sm" value={draftName} onChange={(e) => setDraftName(e.target.value)} maxLength={80} autoFocus />
              <Button type="submit" className="!px-2.5 !py-1 text-xs">{tr("OK")}</Button>
              <Button type="button" variant="ghost" onClick={() => { setRenaming(false); setDraftName(dashboard.name); }} className="!px-2.5 !py-1 text-xs">{tr("Annuler")}</Button>
            </form>
          ) : (
            <>
              <h2 className="text-base font-semibold">{dashboard.name}</h2>
              {dashboard.is_default && (
                <span className="rounded-full bg-accent/15 px-2 py-0.5 text-xs font-medium text-accent">{tr("Par défaut")}</span>
              )}
            </>
          )}
          {saving && <span className="text-xs text-muted">{tr("Enregistrement…")}</span>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {editing && (
            <>
              <Button onClick={() => setCatalog(true)} className="!px-3 !py-1.5 text-xs">{tr("+ Ajouter un widget")}</Button>
              <Button variant="ghost" onClick={() => { setDraftName(dashboard.name); setRenaming(true); }} className="!px-2.5 !py-1.5 text-xs">{tr("Renommer")}</Button>
              <Button variant="ghost" onClick={exportJson} className="!px-2.5 !py-1.5 text-xs">{tr("Exporter JSON")}</Button>
              {!dashboard.is_default && (
                <Button variant="ghost" onClick={() => onSave({ name: dashboard.name, is_default: true, widgets })} className="!px-2.5 !py-1.5 text-xs">
                  {tr("Définir par défaut")}
                </Button>
              )}
              <Button variant="ghost" onClick={() => setConfirmDel(true)} className="!px-2.5 !py-1.5 text-xs text-danger">
                {tr("Supprimer")}
              </Button>
            </>
          )}
          <Button variant={editing ? "primary" : "ghost"} onClick={() => setEditing((e) => !e)} className="!px-3 !py-1.5 text-xs">
            {editing ? tr("Terminer l'édition") : tr("Personnaliser")}
          </Button>
        </div>
      </div>

      {error && <Notice kind="error">{error}</Notice>}

      {widgets.length === 0 ? (
        <div className="panel flex flex-col items-center justify-center gap-3 p-10 text-center">
          <p className="text-muted">{tr("Ce tableau de bord est vide.")}</p>
          <Button onClick={() => { setEditing(true); setCatalog(true); }}>{tr("+ Ajouter un widget")}</Button>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          {widgets.map((w, idx) => {
            const framed = isFramed(w);
            const showHeader = editing || (!w.hide_header && w.type !== "section_header");
            const shellClass = framed
              ? `panel ${w.compact ? "gap-2 p-3" : "gap-3 p-4"}`
              : editing
                ? "rounded-2xl border border-dashed border-accent/40 gap-2 p-3"
                : w.compact ? "gap-1.5" : "gap-2.5";
            return (
              <section
                key={w.id}
                draggable={editing}
                onDragStart={() => setDragId(w.id)}
                onDragOver={(e) => { if (editing) { e.preventDefault(); setDragOverId(w.id); } }}
                onDragLeave={() => { if (dragOverId === w.id) setDragOverId(null); }}
                onDrop={() => { setDragOverId(null); if (editing) dropOn(w.id); }}
                onDragEnd={() => { setDragId(null); setDragOverId(null); }}
                className={`col-span-1 flex flex-col ${shellClass} ${SPAN_CLASS[w.col_span] ?? "lg:col-span-6"} ${ACCENT_CLASS[w.accent ?? "default"]} ${framed && editing ? "ring-1 ring-accent/30" : ""} ${dragOverId === w.id && dragId !== w.id ? "ring-2 ring-accent" : ""} ${dragId === w.id ? "opacity-50" : ""}`}
              >
                {showHeader && (
                  <header className={`flex flex-wrap items-center justify-between gap-2 ${framed || editing ? `border-b border-line ${w.compact ? "pb-1.5" : "pb-2"}` : ""}`}>
                    <div className="flex items-center gap-2 min-w-0">
                      {editing && (
                        <span className="cursor-grab select-none text-muted" title={tr("Glisser pour réordonner")} aria-hidden>⋮⋮</span>
                      )}
                      <h3 className={`truncate ${framed || editing ? "text-sm font-semibold" : "text-sm font-medium uppercase tracking-wider text-muted"}`}>{w.title}</h3>
                    </div>
                    {editing && (
                      <div className="flex flex-wrap items-center gap-1">
                        <button type="button" onClick={() => moveWidget(idx, -1)} disabled={idx === 0}
                          aria-label={tr("Monter le widget")} className="rounded-lg px-1.5 py-0.5 text-xs text-muted hover:bg-surface2 hover:text-fg disabled:opacity-30">↑</button>
                        <button type="button" onClick={() => moveWidget(idx, 1)} disabled={idx === widgets.length - 1}
                          aria-label={tr("Descendre le widget")} className="rounded-lg px-1.5 py-0.5 text-xs text-muted hover:bg-surface2 hover:text-fg disabled:opacity-30">↓</button>
                        <select aria-label={tr("Largeur")} className="field !w-auto !py-0.5 !px-1.5 text-xs" value={w.col_span}
                          onChange={(e) => setSpan(w.id, Number(e.target.value) as ColSpan)}>
                          {COL_SPANS.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
                        </select>
                        <button type="button" onClick={() => duplicateWidget(idx)} title={tr("Dupliquer le widget")}
                          aria-label={tr("Dupliquer le widget")} className="rounded-lg px-1.5 py-0.5 text-xs text-muted hover:bg-surface2 hover:text-fg">⧉</button>
                        <button type="button" onClick={() => setConfigTarget(w)}
                          aria-label={tr("Configurer le widget")} className="rounded-lg px-2 py-0.5 text-xs text-muted hover:bg-surface2 hover:text-fg">{tr("Configurer")}</button>
                        <button type="button" onClick={() => removeWidget(w.id)}
                          aria-label={tr("Retirer le widget")} className="rounded-lg px-2 py-0.5 text-xs text-danger hover:bg-danger/10">✕</button>
                      </div>
                    )}
                  </header>
                )}
                <div className="min-w-0 flex-1">
                  <RenderWidget widget={w} ctx={ctx} />
                </div>
              </section>
            );
          })}
        </div>
      )}

      {catalog && <WidgetCatalogDialog onClose={() => setCatalog(false)} onAdd={addWidget} />}
      {configTarget && (
        <WidgetConfigDialog
          widget={configTarget}
          nodes={ctx.nodes}
          guests={ctx.guests}
          onClose={() => setConfigTarget(null)}
          onSave={updateWidget}
        />
      )}
      {confirmDel && (
        <ConfirmDialog
          title={tr("Supprimer le tableau de bord « {name} » ?", { name: dashboard.name })}
          confirmLabel={tr("Supprimer")}
          danger
          onCancel={() => setConfirmDel(false)}
          onConfirm={() => { setConfirmDel(false); onDelete(); }}
        >
          {tr("Cette action supprime définitivement la disposition et les widgets de ce tableau de bord.")}
        </ConfirmDialog>
      )}
    </div>
  );
}
