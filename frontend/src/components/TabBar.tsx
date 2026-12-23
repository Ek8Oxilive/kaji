/** Barre d'onglets SANS barre de défilement (demande d'Enzo, 2026-12-18) : les onglets qui tiennent sont affichés, les autres passent dans un menu « Plus ▾ » ; sous 560 px de large, un seul sélecteur « onglet actuel ▾ » ouvre un menu avec tous les onglets. Ne dépend que de la largeur disponible (une seule interface, PC et mobile). */
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { tr } from "../lib/i18n";

export type TabItem = { id: string; label: string };

const GAP = 4;                 // `gap-1`
const MORE_WIDTH = 140;        // place réservée au bouton « Plus ▾ » (son libellé est tronqué au-delà)
const SELECT_BELOW = 560;      // en dessous : un seul sélecteur
const TAB = "relative -mb-px whitespace-nowrap border-b-2 px-4 py-2 text-sm transition";
const tabStyle = (active: boolean) => `${TAB} ${active ? "border-accent font-medium text-fg" : "border-transparent text-muted hover:text-fg"}`;

export function TabBar({ tabs, active, onSelect, label }: { tabs: TabItem[]; active: string; onSelect: (id: string) => void; label?: string }) {
  const box = useRef<HTMLDivElement>(null);
  const probe = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const row = useRef<HTMLDivElement>(null);
  const [shown, setShown] = useState(tabs.length);        // nombre d'onglets visibles (les premiers) ; 0 = sélecteur
  const [open, setOpen] = useState(false);
  const key = tabs.map((t) => t.label).join("|");

  const measure = useCallback(() => {
    const widths = [...(probe.current?.children ?? [])].map((c) => (c as HTMLElement).offsetWidth);
    const avail = box.current?.clientWidth ?? 0;
    if (!widths.length || !avail) return;
    const total = widths.reduce((a, w) => a + w, 0) + GAP * (widths.length - 1);
    if (total <= avail) return setShown(widths.length);
    if (avail < SELECT_BELOW) return setShown(0);
    let used = MORE_WIDTH, n = 0;
    for (const w of widths) { if (used + w + GAP > avail) break; used += w + GAP; n++; }
    setShown(Math.max(1, n));
  }, []);
  useLayoutEffect(() => {
    measure();
    const observer = new ResizeObserver(measure);
    if (box.current) observer.observe(box.current);
    void document.fonts?.ready.then(measure);
    return () => observer.disconnect();
  }, [measure, key]);

  const close = useCallback((focus = false) => { setOpen(false); if (focus) trigger.current?.focus(); }, []);
  useEffect(() => {                                       // clic ou toucher à l'extérieur
    if (!open) return;
    const away = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("pointerdown", away);
    return () => document.removeEventListener("pointerdown", away);
  }, [open]);
  useEffect(() => {                                       // à l'ouverture : le focus va à l'onglet actif (ou au premier), le menu est ramené à l'écran
    if (!open) return;
    const items = menu.current?.querySelectorAll<HTMLElement>('[role^="menuitem"]');
    (menu.current?.querySelector<HTMLElement>('[aria-checked="true"]') ?? items?.[0])?.focus();
    menu.current?.scrollIntoView({ block: "nearest" });
  }, [open]);

  const selector = shown === 0;
  const inRow = selector ? [] : tabs.slice(0, shown);
  const inMenu = selector ? tabs : tabs.slice(shown);
  const activeHidden = inMenu.some((t) => t.id === active);
  const activeLabel = tabs.find((t) => t.id === active)?.label ?? "";
  const focusable = inRow.some((t) => t.id === active) ? active : inRow[0]?.id;

  const onRowKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const buttons = [...(row.current?.querySelectorAll<HTMLElement>('[role="tab"]') ?? [])];
    const at = buttons.indexOf(document.activeElement as HTMLElement);
    const to = e.key === "ArrowRight" ? at + 1 : e.key === "ArrowLeft" ? at - 1 : e.key === "Home" ? 0 : e.key === "End" ? buttons.length - 1 : null;
    if (to === null || at < 0) return;
    e.preventDefault();
    buttons[(to + buttons.length) % buttons.length]?.focus();
  };
  const onMenuKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); return close(true); }
    if (e.key === "Tab") return close();
    const items = [...(menu.current?.querySelectorAll<HTMLElement>('[role^="menuitem"]') ?? [])];
    const at = items.indexOf(document.activeElement as HTMLElement);
    const to = e.key === "ArrowDown" ? at + 1 : e.key === "ArrowUp" ? at - 1 : e.key === "Home" ? 0 : e.key === "End" ? items.length - 1 : null;
    if (to === null) return;
    e.preventDefault();
    items[(to + items.length) % items.length]?.focus();
  };
  const choose = (id: string) => { close(true); if (id !== active) onSelect(id); };

  const more = (
    <button ref={trigger} type="button" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}
      aria-label={selector ? tr("Onglet : {tab}", { tab: activeLabel }) : undefined}
      onKeyDown={(e) => { if (e.key === "ArrowDown" && !open) { e.preventDefault(); setOpen(true); } }}
      className={selector
        ? "flex w-full items-center justify-between gap-3 rounded-xl border border-line bg-surface2 px-4 py-2 text-sm font-medium text-fg transition hover:brightness-125"
        : `${tabStyle(activeHidden)} flex shrink-0 items-center gap-1.5`} style={selector ? undefined : { maxWidth: MORE_WIDTH }}>
      <span className="truncate">{selector || activeHidden ? activeLabel : tr("Plus")}</span><span aria-hidden className="text-xs">▾</span>
    </button>
  );

  return (
    <div ref={box} className="relative">
      <div aria-hidden inert className="pointer-events-none invisible absolute inset-x-0 top-0 h-0 overflow-hidden">
        <div ref={probe} className="flex w-max gap-1">{tabs.map((t) => <span key={t.id} className={tabStyle(true)}>{t.label}</span>)}</div>
      </div>
      {selector ? more : (
        <div className="flex items-end gap-1 border-b border-line">
          <div ref={row} role="tablist" aria-label={label} onKeyDown={onRowKey} className="flex gap-1">
            {inRow.map((t) => (
              <button key={t.id} type="button" role="tab" aria-selected={active === t.id} tabIndex={focusable === t.id ? 0 : -1} onClick={() => onSelect(t.id)}
                className={tabStyle(active === t.id)}>{t.label}</button>
            ))}
          </div>
          {inMenu.length > 0 && more}
        </div>
      )}
      {open && (
        <div ref={menu} role="menu" aria-label={label} onKeyDown={onMenuKey}
          className={`appearance-pop panel rise absolute z-[60] mt-1 flex flex-col p-1 ${selector ? "inset-x-0" : "right-0 w-56 max-w-full"}`}>
          {inMenu.map((t) => (
            <button key={t.id} type="button" role="menuitemradio" aria-checked={active === t.id} onClick={() => choose(t.id)}
              className={`flex w-full items-center rounded-lg px-3 py-2 text-left text-sm transition ${active === t.id ? "bg-accent font-medium text-accentfg" : "text-fg hover:bg-surface2"}`}>{t.label}</button>
          ))}
        </div>
      )}
    </div>
  );
}
