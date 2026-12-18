import { useEffect, useRef, useState } from "react";
import { BackupsTab } from "../components/BackupsTab";
import { CloneDialog } from "../components/CloneDialog";
import { GuestCharts } from "../components/charts/MetricsPanels";
import { GuestTags } from "../components/GuestTags";
import { NotesPanel } from "../components/NotesPanel";
import { GuestTasksTab } from "../components/GuestTasksTab";
import { ConsoleTab } from "../components/ConsoleTab";
import { CloudInitTab } from "../components/CloudInitTab";
import { LxcOptionsTab } from "../components/LxcOptionsTab";
import { MonitorTab } from "../components/MonitorTab";
import { OptionsTab } from "../components/OptionsTab";
import { DevicesTab } from "../components/DevicesTab";
import { PowerActions } from "../components/PowerActions";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { Gauge } from "../components/Gauge";
import { HardwareTab } from "../components/HardwareTab";
import { SnapshotsTab } from "../components/SnapshotsTab";
import { ReplicationTab } from "../components/ReplicationTab";
import { PermissionsTab } from "../components/PermissionsTab";
import { FirewallTab } from "../components/FirewallTab";
import { TemplateDangerZone } from "../components/TemplateDangerZone";
import { Button, Notice, ProxmoxProblem, StatusDot } from "../components/ui";
import type { GuestAction } from "../lib/api";
import { useActiveConnection } from "../lib/connection";
import { bytes, pct, uptime } from "../lib/format";
import { CONFIRM } from "../lib/guestConfirm";
import { guestHash } from "../lib/route";
import { useCluster, useGuestActions } from "../lib/useCluster";

import { tr, T } from "../lib/i18n";
type Tab = "hardware" | "options" | "devices" | "metrics" | "console" | "monitor" | "snapshots" | "cloudinit" | "backups" | "replication" | "firewall" | "permissions" | "tasks";
const TABS: [Tab, string][] = [["hardware", T("Matériel")], ["options", T("Options")], ["devices", T("Périphériques")], ["metrics", T("Performances")], ["console", T("Console")], ["monitor", T("Moniteur")], ["snapshots", T("Snapshots")], ["cloudinit", "Cloud-init"], ["backups", T("Sauvegardes")], ["replication", T("Réplication")], ["firewall", "Pare-feu"], ["permissions", T("Permissions")], ["tasks", T("Tâches")]];

// Ces valeurs viennent de l'adresse : on les contrôle, et elles ne servent qu'à retrouver la machine dans la liste du cluster.
const NODE = /^[A-Za-z0-9]([A-Za-z0-9-]{0,62})$/;
const parse = ([node, type, vmid, tab]: string[]) => {
  if (!node || !NODE.test(node) || (type !== "qemu" && type !== "lxc") || !/^[0-9]{3,9}$/.test(vmid ?? "")) return null;
  return { node, type: type as "qemu" | "lxc", vmid: Number(vmid), tab: (TABS.some(([t]) => t === tab) ? tab : "hardware") as Tab };
};

export function Machine({ params, go, onGoConnections }: { params: string[]; go: (hash: string, o?: { replace?: boolean }) => void; onGoConnections: () => void }) {
  const { active, id, conns } = useActiveConnection();
  const { guests, nodes, problem } = useCluster(id);
  const ref = parse(params);
  const tabsRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const row = tabsRef.current;
    const selected = row?.querySelector<HTMLElement>('[aria-selected="true"]');
    if (!row || !selected) return;
    const center = () => { row.scrollLeft = selected.offsetLeft - (row.clientWidth - selected.offsetWidth) / 2; };
    const observer = new ResizeObserver(center);
    observer.observe(row);
    center();
    return () => observer.disconnect();
  }, [ref?.tab, guests.data !== undefined]);

  const { run, busy, effectiveStatus } = useGuestActions(id, problem);
  const [pending, setPending] = useState<Exclude<GuestAction, "start"> | null>(null);
  const [clone, setClone] = useState(false);

  const list = guests.data;
  const guest = ref && list ? list.find((g) => g.node === ref.node && g.type === ref.type && g.vmid === ref.vmid) : undefined;
  // Machine migrée (ou ouverte avec un ancien lien) : même identifiant sur un autre nœud, on suit.
  const moved = ref && list && !guest ? list.find((g) => g.type === ref.type && g.vmid === ref.vmid) : undefined;
  useEffect(() => { if (ref && moved) go(guestHash(moved, ref.tab === "hardware" ? undefined : ref.tab), { replace: true }); }, [moved?.node]); // eslint-disable-line react-hooks/exhaustive-deps

  const back = <Button variant="ghost" onClick={() => go("#/")} className="!px-3 !py-1.5">{tr("← Machines")}</Button>;
  if (!ref) return <div className="mx-auto max-w-4xl space-y-4">{back}<Notice kind="error">{tr("Adresse de machine invalide.")}</Notice></div>;
  if (conns.isLoading || (id && guests.isLoading)) return <div className="mx-auto max-w-4xl space-y-4">{back}<div className="panel h-40 animate-pulse" /></div>;
  if (!active) return <div className="mx-auto max-w-4xl space-y-4">{back}<Notice kind="error">{tr("Aucun cluster connecté.")}{" "}<button className="underline" onClick={onGoConnections}>{tr("Ajouter un cluster")}</button></Notice></div>;
  if (guests.error && !list) return <div className="mx-auto max-w-4xl space-y-4">{back}<Notice kind="error">{(guests.error as Error).message} — <button className="underline" onClick={() => guests.refetch()}>{tr("réessayer")}</button></Notice></div>;
  if (!guest) return <div className="mx-auto max-w-4xl space-y-4">{back}<Notice kind="error">{moved ? tr("Cette machine a changé de nœud, redirection…") : tr("Machine {vmid} introuvable sur le cluster « {name} ».", { vmid: ref.vmid, name: active.name })}</Notice></div>;

  const connId = active.id;
  const status = effectiveStatus(guest), running = status === "running", stopped = status === "stopped";
  // Une VM suspendue est « paused » dans la liste de Proxmox (essai réel, ticket #201) : elle occupe sa mémoire, se reprend ou s'arrête de force.
  const paused = status === "paused", alive = running || paused;
  const busyLabel = busy[`${guest.node}/${guest.type}/${guest.vmid}`], off = !!busyLabel;
  const name = guest.name ?? String(guest.vmid);
  const dot = busyLabel ? "bg-warn animate-pulse" : running ? "bg-ok" : stopped ? "bg-muted" : "bg-warn";
  const text = busyLabel ?? (running ? tr("En marche") : paused ? tr("En pause") : stopped ? tr("Arrêtée") : (status ?? tr("Inconnu")));
  const tabs = TABS.filter(([t]) => (t !== "cloudinit" && t !== "devices" && t !== "monitor") || guest.type === "qemu");
  const tab = tabs.some(([t]) => t === ref.tab) ? ref.tab : "hardware";

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      {back}
      {problem && <ProxmoxProblem problem={problem} />}

      <header className="panel space-y-5 p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h1 className="truncate text-2xl font-semibold tracking-tight">{name}</h1>
            <p className="text-sm text-muted">#{guest.vmid} · {guest.template ? tr("Modèle") : guest.type === "qemu" ? "VM" : "LXC"} · {guest.node}</p>
            <div className="mt-2"><GuestTags connId={connId} guest={guest} /></div>
          </div>
          <span className="flex items-center gap-1.5 text-sm"><StatusDot tone={dot} />{text}</span>
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <Gauge label={tr("CPU")} value={alive ? guest.cpu * 100 : 0} detail={alive ? `${(guest.cpu * 100).toFixed(0)} % · ${guest.maxcpu ?? "?"} vCPU` : `${guest.maxcpu ?? "?"} vCPU`} />
          <Gauge label={tr("RAM")} value={alive ? pct(guest.mem, guest.maxmem) : 0} detail={alive ? `${bytes(guest.mem)} / ${bytes(guest.maxmem)}` : bytes(guest.maxmem)} />
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <p className="mr-auto text-xs text-muted">{running ? `Actif depuis ${uptime(guest.uptime)}` : paused ? tr("En pause : figée en mémoire, à reprendre ou à arrêter de force") : tr("Arrêtée")}</p>
          <Button variant="ghost" onClick={() => setClone(true)} className="!px-3 !py-1.5" title={guest.template ? tr("Créer une machine à partir de ce modèle") : tr("Copier cette machine")}>{tr("Cloner")}</Button>
          {!guest.template && <>
            {stopped && <Button onClick={() => run(guest, "start")} disabled={off} className="!px-3 !py-1.5" title={tr("Démarre la machine")}>{tr("Démarrer")}</Button>}
            {running && <>
              <Button variant="ghost" onClick={() => setPending("reboot")} disabled={off} className="!px-3 !py-1.5" title={tr("Redémarrage propre : le système s'arrête puis redémarre")}>{tr("Redémarrer")}</Button>
              <Button variant="ghost" onClick={() => setPending("shutdown")} disabled={off} className="!px-3 !py-1.5" title={tr("Extinction propre : demande au système de s'arrêter")}>{tr("Éteindre")}</Button>
            </>}
            {alive && <Button variant="danger" onClick={() => setPending("stop")} disabled={off} className="!px-3 !py-1.5" title={tr("Coupure brutale : arrête la machine sans la prévenir (risque de perte de données)")}>{tr("Forcer")}</Button>}
            <PowerActions connId={connId} guest={guest} status={status} disabled={off} />
          </>}
        </div>
      </header>

      <NotesPanel url={`/api/connections/${connId}/guests/${encodeURIComponent(guest.node)}/${guest.type}/${guest.vmid}/notes`} label={tr("Notes")} />

      {guest.template
        ? <>
          <div className="rounded-xl border border-line bg-surface2 p-4 text-sm text-muted">{tr("Cette machine est un modèle : elle ne se démarre pas et son matériel ne se modifie pas ici. Tu peux la cloner.")}</div>
          <TemplateDangerZone connId={connId} guest={guest} onDeleted={() => go("#/")} />
        </>
        : <>
          <div ref={tabsRef} role="tablist" className="tab-scroll relative flex gap-1 overflow-x-auto border-b border-line">
            {tabs.map(([id, label]) => (
              <button key={id} role="tab" aria-selected={tab === id} onClick={() => go(guestHash(guest, id === "hardware" ? undefined : id), { replace: true })}
                className={`-mb-px shrink-0 snap-start whitespace-nowrap border-b-2 px-4 py-2 text-sm transition ${tab === id ? "border-accent font-medium text-fg" : "border-transparent text-muted hover:text-fg"}`}>{tr(label)}</button>
            ))}
          </div>
          {tab === "hardware" && <HardwareTab connId={connId} guest={guest} onDeleted={() => go("#/")} onMigrated={(target) => go(guestHash({ ...guest, node: target }), { replace: true })} />}
          {tab === "options" && (guest.type === "qemu" ? <OptionsTab connId={connId} guest={guest} /> : <LxcOptionsTab connId={connId} guest={guest} />)}
          {tab === "metrics" && <GuestCharts connId={connId} node={guest.node} type={guest.type} vmid={guest.vmid} />}
          {tab === "console" && <ConsoleTab key={`${guest.node}/${guest.type}/${guest.vmid}`} connId={connId} guest={guest} />}
          {tab === "monitor" && guest.type === "qemu" && <MonitorTab connId={connId} guest={guest} running={running} />}
          {tab === "snapshots" && <SnapshotsTab connId={connId} guest={guest} running={running} />}
          {tab === "devices" && guest.type === "qemu" && <DevicesTab connId={connId} guest={guest} />}
          {tab === "cloudinit" && guest.type === "qemu" && <CloudInitTab connId={connId} guest={guest} />}
          {tab === "backups" && <BackupsTab connId={connId} guest={guest} />}
          {tab === "replication" && <ReplicationTab connId={connId} guest={guest} />}
          {tab === "firewall" && <FirewallTab connId={connId} guest={guest} />}
          {tab === "permissions" && <PermissionsTab connId={connId} guest={guest} />}
          {tab === "tasks" && <GuestTasksTab connId={connId} guest={guest} />}
        </>}

      {clone && <CloneDialog connId={connId} guest={guest} nodes={nodes.data ?? []} onClose={() => setClone(false)} />}
      {pending && (
        <ConfirmDialog title={`${CONFIRM[pending].title} « ${name} » ?`} confirmLabel={CONFIRM[pending].verb} danger={pending !== "reboot"}
          onCancel={() => setPending(null)} onConfirm={() => { const a = pending; setPending(null); run(guest, a); }}>
          {CONFIRM[pending].text}
        </ConfirmDialog>
      )}
    </div>
  );
}
