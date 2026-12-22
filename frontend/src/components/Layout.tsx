import { useInstallation } from "./InstallApp";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { AccountDialog } from "./AccountDialog";
import { AppearanceMenu } from "./AppearanceMenu";
import { Logo } from "./Logo";
import { ScrollFade } from "./ScrollFade";
import { TaskBar } from "./TaskBar";
import { Button } from "./ui";

import { tr } from "../lib/i18n";
export type Page = "dashboard" | "connections" | "storage" | "backups" | "access" | "ceph" | "tasks" | "network" | "ha" | "cluster" | "datacenter" | "updates";
// Pictogrammes au trait communs au tiroir tactile et à la navigation bureau.
const icons: Record<Page, string> = {
  dashboard: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  storage: "M3 6a9 3 0 1 0 18 0a9 3 0 1 0-18 0v12a9 3 0 0 0 18 0V6 M3 12a9 3 0 0 0 18 0",
  backups: "M3 5v5h5 M3 10a9 9 0 1 1 2 8 M12 7v5l3 2",
  ceph: "M12 2l9 5v10l-9 5-9-5V7z M3 7l9 5 9-5 M12 12v10",
  tasks: "M3 6l2 2 3-4 M11 6h10 M3 13l2 2 3-4 M11 13h10 M11 20h10",
  network: "M9 3h6v6H9z M3 15h6v6H3z M15 15h6v6h-6z M12 9v3 M6 15v-3h12v3",
  ha: "M2 12h5l3-8 4 16 3-8h5",
  cluster: "M3 3h18v7H3z M3 14h18v7H3z M7 6.5h2 M7 17.5h2",
  datacenter: "M4 21V3h12v18 M2 21h20 M16 9h4v12 M8 8h4 M8 12h4 M8 16h4",
  updates: "M12 3v11 M7 10l5 5 5-5 M4 20h16",
  access: "M12 2l8 3v6q0 7-8 11-8-4-8-11V5z M8 12l3 3 5-6",
  connections: "M9 15l6-6 M8 10l-3 3a4 4 0 0 0 6 6l3-3 M16 14l3-3a4 4 0 0 0-6-6l-3 3",
};
type NavItem = { id: Page; label: string };
// Pages d'usage courant (en haut). Les nouvelles pages s'ajoutent à la fin de cette liste : leur adresse (`#/<id>`) en découle.
export const NAV: NavItem[] = [
  { id: "dashboard", get label() { return tr("Dashboard"); } },
  { id: "storage", get label() { return tr("Stockage"); } },
  { id: "backups", get label() { return tr("Sauvegardes"); } },
  { id: "ceph", get label() { return tr("Ceph"); } },
  { id: "tasks", get label() { return tr("Tâches"); } },
  { id: "network", get label() { return tr("Réseau"); } },
  { id: "ha", label: "HA" },
  { id: "cluster", get label() { return tr("Cluster"); } },
  { id: "datacenter", get label() { return tr("Datacenter"); } },
  { id: "updates", get label() { return tr("Mises à jour"); } },
];
// Réglages rarement utilisés : en bas de la barre, au-dessus de « Compte » et « Déconnexion ».
export const NAV_BOTTOM: NavItem[] = [
  { id: "access", get label() { return tr("Accès"); } },
  { id: "connections", get label() { return tr("Connexions"); } },
];

export function Layout({ page, onNavigate, onLogout, restricted = false, children }: { page: Page; onNavigate: (p: Page) => void; onLogout: () => void; restricted?: boolean; children: ReactNode }) {
  const install = useInstallation();
  const opener = useRef<HTMLButtonElement>(null);
  const [account, setAccount] = useState(false);
  const [menu, setMenu] = useState(false);                       // tiroir de navigation (petits écrans seulement)
  const go = (p: Page) => { setMenu(false); onNavigate(p); };
  useEffect(() => {
    if (!menu) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setMenu(false); };
    window.addEventListener("keydown", onKey);
    const desktop = matchMedia("(min-width: 768px)");
    const close = () => setMenu(false);
    desktop.addEventListener("change", close);
    return () => {
      desktop.removeEventListener("change", close);
      window.removeEventListener("keydown", onKey);
      opener.current?.focus({ preventScroll: true });
    };
  }, [menu]);
  const item = (n: NavItem) => (
    <button key={n.id} onClick={() => go(n.id)} aria-current={page === n.id ? "page" : undefined}
      className={`side-item rounded-xl px-3 py-2.5 text-left text-sm transition md:py-2 ${page === n.id ? "bg-accent text-accentfg font-medium" : "text-muted hover:bg-surface2 hover:text-fg"}`}>
      <svg aria-hidden width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d={icons[n.id]} /></svg>
      {n.label}
    </button>
  );
  const nav = (
    <>
      {/* Seules les pages défilent (barre masquée) ; « Compte », « Apparence » et « Déconnexion » restent toujours visibles en bas. */}
      <ScrollFade current={page} className="-m-1 flex flex-1 flex-col gap-2 p-1">
        <nav className="side-stack flex flex-1 flex-col gap-1" aria-label={tr("Navigation principale")}>{(restricted ? NAV.filter((n) => n.id === "dashboard") : NAV).map(item)}</nav>
        {!restricted && <div className="side-stack flex flex-col gap-2">{NAV_BOTTOM.map(item)}</div>}
        {install}
      </ScrollFade>
      <div className="side-actions flex shrink-0 flex-col gap-3">
        <Button variant="ghost" onClick={() => { setMenu(false); setAccount(true); }}>{tr("Compte")}</Button>
        <AppearanceMenu variant="sidebar" />
        <Button variant="ghost" onClick={() => { setMenu(false); onLogout(); }}>{tr("Déconnexion")}</Button>
      </div>
    </>
  );
  return (
    <div className="flex min-h-full flex-col md:flex-row">
      {/* Petit écran : barre du haut (menu, logo) ; la navigation s'ouvre dans un tiroir. */}
      <header inert={menu} className="panel sticky top-2 z-40 m-2 flex items-center gap-2 p-2 md:hidden">
        <button ref={opener} onClick={() => setMenu(true)} aria-label={tr("Ouvrir le menu")} aria-expanded={menu} aria-controls="menu-tiroir"
          className="grid size-10 shrink-0 place-items-center rounded-xl bg-surface2 text-fg hover:brightness-125">
          <svg viewBox="0 0 24 24" className="size-5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden><path d="M4 6h16M4 12h16M4 18h16" /></svg>
        </button>
        <Logo />
      </header>
      {menu && (
        <div className="menu-veil fixed inset-0 z-50 bg-black/60 md:hidden" onClick={() => setMenu(false)}>
          <aside id="menu-tiroir" role="dialog" aria-modal="true" aria-label={tr("Navigation principale")} onClick={(e) => e.stopPropagation()}
            className="side-menu panel rise flex h-full w-[min(18rem,85vw)] flex-col gap-4 overflow-hidden !rounded-none !rounded-r-2xl p-4">
            <div className="flex items-center justify-between"><Logo />
              <button onClick={() => setMenu(false)} aria-label={tr("Fermer le menu")} autoFocus className="grid size-10 place-items-center rounded-xl text-muted hover:bg-surface2 hover:text-fg">✕</button></div>
            {nav}
          </aside>
        </div>
      )}
      {/* Écran large : barre latérale fixe. */}
      <aside className="side-menu panel m-3 hidden shrink-0 md:sticky md:top-3 md:flex md:h-[calc(100dvh-1.5rem)] md:w-48 md:flex-col md:gap-6 md:self-start md:overflow-hidden md:p-4 lg:w-60 lg:p-5">
        <Logo />
        {nav}
      </aside>
      <div inert={menu} className="flex min-w-0 flex-1 flex-col">
        <main className="flex-1 p-3 pt-1 sm:p-4 sm:pt-2 md:px-6">{children}</main>
        {page !== "tasks" && !restricted && <TaskBar onOpenTasks={() => onNavigate("tasks")} />}
      </div>
      {account && <AccountDialog onClose={() => setAccount(false)} onLoggedOut={onLogout} />}
    </div>
  );
}
