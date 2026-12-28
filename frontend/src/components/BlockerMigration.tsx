/** Page « Mises à jour » : les machines qui empêchent la mise à jour d'un nœud, avec les boutons pour les migrer ou les éteindre.
 *  Une par une : la fenêtre de migration de la page Machine. Toutes : la migration groupée du nœud (mêmes contrôles serveur, nom retapé). */
import { useWitness } from "../lib/useWitness";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type ClusterStatus } from "../lib/api";
import { whyNot, type Preflight } from "../lib/migration";
import { guestHash } from "../lib/route";
import { LONG_TASK_SECONDS, waitTask } from "../lib/tasks";
import type { BulkResult } from "../lib/types/groupees";
import type { Blocker } from "../lib/types/mises-a-jour";
import { tr } from "../lib/i18n";
import { ShutdownDialog, useBlockerShutdown } from "./BlockerShutdown";
import { MigrateDialog } from "./HardwareDialogs";
import { Modal } from "./Modal";
import { StartMaintenanceDialog } from "./MaintenanceDialogs";
import { useRefreshMaintenance } from "../lib/maintenance";
import { Button, Notice } from "./ui";

const MAX_BULK = 50;                                        // même limite que le serveur (`bulkspec.MAX_VMS`)
const label = (g: Blocker) => g.name ?? `#${g.vmid}`;
const kind = (g: Blocker) => (g.type === "qemu" ? "VM" : "LXC");
const base = (connId: number, node: string, g: Blocker) => `/api/connections/${connId}/guests/${encodeURIComponent(node)}/${g.type}/${g.vmid}`;

export function BlockerMigration({ connId, node, blockers, onChanged }: { connId: number; node: string; blockers: Blocker[]; onChanged: () => void }) {
  const qc = useQueryClient();
  const [one, setOne] = useState<Blocker | null>(null);
  const [all, setAll] = useState<Blocker[] | null>(null);
  const [running, setRunning] = useState(false);
  const [msg, setMsg] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [drain, setDrain] = useState(false);
  const refreshMaintenance = useRefreshMaintenance(connId);
  const others = blockers.filter((g) => !g.protected);
  const refresh = () => {
    onChanged();
    for (const key of [["guests", connId], ["cluster", connId], ["taskbar", connId]]) void qc.invalidateQueries({ queryKey: key });
  };
  const off = useBlockerShutdown(connId, node, refresh);
  const [ask, setAsk] = useState<Blocker | null>(null);
  const follow = async (upid: string | null) => {
    setAll(null); setRunning(true); setMsg(null);
    void qc.invalidateQueries({ queryKey: ["taskbar", connId] });
    try {
      const t = upid ? await waitTask(connId, node, upid, LONG_TASK_SECONDS) : null;
      if (upid && !t) throw new Error(tr("{what} : la tâche prend trop de temps", { what: tr("Migration") }));
      if (t && !t.ok) throw new Error(tr("{what} : la tâche a échoué ({p})", { what: tr("Migration"), p: t.exitstatus ?? tr("erreur") }));
      setMsg({ kind: "ok", text: tr("Migration terminée : vérification des machines du nœud.") });
    } catch (e) { setMsg({ kind: "error", text: (e as Error).message }); }
    setRunning(false);
    refresh();
  };
  return (
    <div className="space-y-2">
      {blockers.length > 0 && <Notice kind="error">
        <p>{tr("Mise à jour impossible : {count} machine(s) à migrer ou arrêter d'abord.", { count: blockers.length })}</p>
        <ul className="mt-2 divide-y divide-line/60">{blockers.map((g) => (
          <li key={g.vmid} className="flex flex-wrap items-center gap-2 py-1.5">
            <span className="min-w-0 flex-[1_1_12rem] break-words">
              <a className="underline" href={guestHash({ node, type: g.type, vmid: g.vmid })}>{label(g)}</a>{" "}
              <span className="text-muted">#{g.vmid} · {kind(g)} · {g.status === "running" ? tr("En marche") : g.status}{g.protected ? ` · ${tr("protégée, à migrer en dernier")}` : ""}</span>
            </span>
            <span className="ml-auto flex flex-wrap gap-2">
              {!g.protected && g.status === "running" && <Button variant="ghost" className="!px-3 !py-1" disabled={running || off.state[g.vmid]?.busy} aria-label={tr("Éteindre « {name} »", { name: label(g) })} onClick={() => { setMsg(null); setAsk(g); }}>{off.state[g.vmid]?.busy ? tr("Arrêt en cours…") : tr("Éteindre")}</Button>}
              <Button variant="ghost" className="!px-3 !py-1" disabled={running || off.state[g.vmid]?.busy} aria-label={tr("Migrer « {name} »", { name: label(g) })} onClick={() => { setMsg(null); setOne(g); }}>{tr("Migrer")}</Button>
            </span>
          </li>))}
        </ul>
        {others.length > 0 && <Button className="mt-2 !px-3 !py-1.5" disabled={running || off.busy} onClick={() => { setMsg(null); setAll(others); }}>{running ? tr("Migration en cours…") : tr("Migrer toutes les machines…")}</Button>}
        {running && <p className="mt-1 text-muted" role="status">{tr("Migration en cours : suis-la dans la barre des tâches.")}</p>}
      </Notice>}
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
      {Object.entries(off.state).map(([vmid, s]) => !s.busy && <Notice key={vmid} kind={s.error ? "error" : "ok"}>{s.error ? `${s.name} : ${s.error}` : tr("« {name} » est éteinte.", { name: s.name })}</Notice>)}
      {ask && <ShutdownDialog guest={ask} onClose={() => setAsk(null)} onConfirm={() => { setAsk(null); void off.stop(ask); }} />}
      {one && <MigrateDialog connId={connId} node={node} gtype={one.type} vmid={one.vmid} name={label(one)} running={one.status === "running"} base={base(connId, node, one)}
        warning={one.protected ? tr("Machine protégée par Kaji. Si c'est le conteneur qui héberge Kaji, l'interface sera coupée pendant la migration : Proxmox la termine seul, recharge la page une ou deux minutes après.") : undefined}
        onClose={() => { setOne(null); refresh(); }} onDone={async () => { refresh(); }} />}
      {all && <MigrateAllDialog connId={connId} node={node} machines={all} kept={blockers.filter((g) => g.protected)} onClose={() => setAll(null)} onStarted={follow}
        onMaintenance={() => { setAll(null); setDrain(true); }} />}
      {drain && <StartMaintenanceDialog connId={connId} node={node} onClose={() => setDrain(false)} onDone={() => { setDrain(false); refreshMaintenance(); refresh(); }} />}
    </div>
  );
}

function MigrateAllDialog({ connId, node, machines, kept, onClose, onStarted, onMaintenance }: {
  connId: number; node: string; machines: Blocker[]; kept: Blocker[]; onClose: () => void; onStarted: (upid: string | null) => void; onMaintenance: () => void;
}) {
  const cluster = useQuery({ queryKey: ["cluster-status", connId], queryFn: () => api<ClusterStatus>(`/api/connections/${connId}/cluster/status`) });
  const witness = useWitness(connId);
  const nodes = (cluster.data?.nodes ?? []).filter((n) => n.online && n.name !== node && !witness.has(n.name)).map((n) => n.name);
  const pre = useQueries({ queries: machines.map((g) => ({ queryKey: ["migrate", connId, node, g.vmid], retry: false, staleTime: 0, queryFn: () => api<Preflight>(`${base(connId, node, g)}/migrate`) })) });
  const [picked, setPicked] = useState(""), [localDisks, setLocalDisks] = useState(true), [accept, setAccept] = useState(false), [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  const welcomes = (name: string) => pre.filter((q) => q.data?.allowed_nodes.includes(name)).length;
  const target = picked || [...nodes].sort((a, b) => welcomes(b) - welcomes(a))[0] || "";
  const loading = cluster.isLoading || pre.some((q) => q.isLoading);
  const rows = machines.map((g, i) => ({ g, reason: pre[i].data ? whyNot(pre[i].data!, g.type === "qemu", g.status === "running", target, localDisks) : pre[i].error ? (pre[i].error as Error).message : null, data: pre[i].data }));
  const movable = rows.filter((r) => r.data && !r.reason).slice(0, MAX_BULK);
  const live = movable.filter((r) => r.g.status === "running");
  const hasLocal = rows.some((r) => r.g.type === "qemu" && (r.data?.local_disks.length ?? 0) > 0);
  const haBlocked = rows.some((r) => !!r.data?.ha_blocks?.[target]);
  const mode = (g: Blocker) => g.status !== "running" ? tr("migration à froid") : g.type === "qemu" ? tr("migration à chaud") : tr("migration avec redémarrage (coupure)");
  const ready = !loading && !!target && movable.length > 0 && typed === node && (live.length === 0 || accept);
  const run = async () => {
    setBusy(true); setError(null);
    try {
      const r = await api<BulkResult>(`/api/connections/${connId}/nodes/${encodeURIComponent(node)}/bulk`, { method: "POST", body: {
        action: "migrateall", vmids: movable.map((m) => m.g.vmid), target, with_local_disks: localDisks && hasLocal, max_workers: 1,
        confirm: true, type_name: typed, accept_running: accept } });
      onStarted(r.upid);
    } catch (e) { setError((e as Error).message); setBusy(false); }
  };
  return (
    <Modal title={tr("Migrer les machines de « {node} »", { node })} subtitle={tr("Une migration à la fois, vers le même nœud.")} onClose={busy ? () => {} : onClose} onSubmit={run}
      submitLabel={tr("Migrer {count} machine(s)", { count: movable.length })} danger busy={busy} error={error} canSubmit={ready} wide>
      {!cluster.isLoading && nodes.length === 0
        ? <Notice kind="error">{tr("Aucun autre nœud en ligne : arrête les machines à la place.")}</Notice>
        : <label className="block space-y-1 text-sm"><span className="text-muted">{tr("Nœud de destination")}</span>
            <select className="field" value={target} onChange={(e) => { setPicked(e.target.value); setAccept(false); }}>{nodes.map((n) => <option key={n}>{n}</option>)}</select></label>}
      {hasLocal && <label className="flex items-center gap-2 text-sm"><input type="checkbox" className="size-4 accent-[var(--accent)]" checked={localDisks} onChange={(e) => { setLocalDisks(e.target.checked); setAccept(false); }} />{" "}{tr("Copier aussi les disques locaux")}</label>}
      {haBlocked && <Notice kind="warn">
        <p>{tr("Une règle d'affinité HA empêche de migrer vers {node}. Le mode maintenance la met de côté tout seul, migre, puis la remet quand tu fais revenir les machines.", { node: target })}</p>
        <Button className="mt-2 !px-3 !py-1.5" onClick={onMaintenance}>{tr("Vider le nœud avec le mode maintenance…")}</Button>
      </Notice>}
      {loading ? <p className="text-sm text-muted">{tr("Vérifications de Proxmox en cours…")}</p> : (
        <ul className="divide-y divide-line/60 text-sm">
          {rows.map(({ g, reason, data }) => (
            <li key={g.vmid} className="py-1.5">
              <span className="font-medium">{label(g)}</span>{" "}<span className="text-muted">#{g.vmid} · {kind(g)}</span>
              {reason
                ? <p className="text-danger">{tr("Non migrée : {reason}", { reason })}</p>
                : <p className={g.status === "running" && g.type === "lxc" ? "text-warn" : "text-muted"}>{mode(g)}{(data?.devices?.length ?? 0) > 0 ? ` · ${tr("périphériques à retrouver sur la destination : {p}", { p: data!.devices!.join(", ") })}` : ""}</p>}
            </li>))}
          {kept.map((g) => <li key={g.vmid} className="py-1.5"><span className="font-medium">{label(g)}</span>{" "}<span className="text-muted">#{g.vmid} · {kind(g)}</span>
            <p className="text-warn">{tr("Protégée (Kaji par exemple) : à migrer à part, en dernier, avec son bouton « Migrer ».")}</p></li>)}
        </ul>)}
      {live.length > 0 && <label className="flex items-start gap-2 rounded-xl border border-warn/40 bg-warn/10 p-3 text-sm"><input type="checkbox" className="mt-0.5 size-4 accent-[var(--accent)]" checked={accept} onChange={(e) => setAccept(e.target.checked)} />
        <span>{tr("Je confirme : les VM en marche migrent à chaud, les conteneurs en marche sont arrêtés puis redémarrés (coupure de service).")}</span></label>}
      <label className="block text-xs text-muted">{tr("Retape")}{" "}<code>{node}</code>{" "}{tr("pour confirmer")}<input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" autoCapitalize="none" spellCheck={false} className="field mt-1" /></label>
    </Modal>
  );
}
