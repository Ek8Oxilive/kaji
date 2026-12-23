import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";
import { useToast } from "../components/Toast";
import { api, type ClusterStatus, type Guest, type GuestAction, type NodeInfo } from "./api";
import { waitTask } from "./tasks";

import { tr } from "./i18n";
const POLL_MS = 10_000; // Proxmox rafraîchit ses statistiques environ toutes les 10 s

type Snapshot = { status: ClusterStatus; nodes: NodeInfo[]; guests: Guest[] };

/**
 * Données du cluster. Le flux temps réel (SSE) alimente le cache dès qu'il est connecté ; sinon (connexion
 * perdue, serveur sans SSE) on retombe automatiquement sur un rafraîchissement toutes les 10 s.
 */
/** `restricted` : compte à périmètre, à qui le serveur refuse l'état du cluster et les nœuds (le flux, filtré, les fournit). */
export function useCluster(connId: number | null, restricted = false) {
  const qc = useQueryClient();
  const [live, setLive] = useState(false);
  const [problem, setProblem] = useState<{ message: string; at: number } | null>(null);

  useEffect(() => {
    setLive(false); setProblem(null);
    if (connId === null || typeof EventSource === "undefined") return;
    const es = new EventSource(`/api/connections/${connId}/events`);
    let watchdog = 0;
    const stale = () => {
      setLive(false);
      void qc.invalidateQueries({ queryKey: ["cluster", connId] });
    };
    const resume = () => { if (!document.hidden) stale(); };
    document.addEventListener("visibilitychange", resume);
    es.addEventListener("snapshot", (e) => {
      const d = JSON.parse((e as MessageEvent).data) as Snapshot;
      qc.setQueryData(["cluster", connId, "status"], d.status);
      qc.setQueryData(["cluster", connId, "nodes"], d.nodes);
      qc.setQueryData(["cluster", connId, "guests"], d.guests);
      window.clearTimeout(watchdog);
      watchdog = window.setTimeout(stale, 30_000);
      setLive(true); setProblem(null);
    });
    // Erreur renvoyée par le serveur (Proxmox injoignable…) : les données affichées restent les dernières connues.
    es.addEventListener("problem", (e) => {
      setLive(false);
      setProblem({ message: JSON.parse((e as MessageEvent).data) as string, at: Date.now() });
    });
    // Perte de connexion : EventSource retente seul ; en attendant, le rafraîchissement périodique prend le relais.
    es.onerror = () => setLive(false);
    return () => { document.removeEventListener("visibilitychange", resume); window.clearTimeout(watchdog); es.close(); };
  }, [connId, qc]);

  const opts = { enabled: connId !== null, refetchInterval: live ? false : POLL_MS, refetchIntervalInBackground: false } as const;
  const base = `/api/connections/${connId}`;
  const status = useQuery({ queryKey: ["cluster", connId, "status"], queryFn: () => api<ClusterStatus>(`${base}/cluster/status`), ...opts, enabled: opts.enabled && !restricted });
  const nodes = useQuery({ queryKey: ["cluster", connId, "nodes"], queryFn: () => api<NodeInfo[]>(`${base}/nodes`), ...opts, enabled: opts.enabled && !restricted });
  const guests = useQuery({ queryKey: ["cluster", connId, "guests"], queryFn: () => api<Guest[]>(`${base}/guests`), ...opts });
  const lastComplete = restricted ? guests.dataUpdatedAt : Math.min(status.dataUpdatedAt, guests.dataUpdatedAt, nodes.dataUpdatedAt);
  return { status, nodes, guests, live, problem: problem && problem.at >= lastComplete ? problem.message : null };
}

export const LABELS: Record<GuestAction, { busy: string; done: string; expect: "running" | "stopped" }> = {
  start: { get busy() { return tr("Démarrage…"); }, get done() { return tr("démarrée"); }, expect: "running" },
  reboot: { get busy() { return tr("Redémarrage…"); }, get done() { return tr("redémarrée"); }, expect: "running" },
  shutdown: { get busy() { return tr("Extinction…"); }, get done() { return tr("éteinte"); }, expect: "stopped" },
  stop: { get busy() { return tr("Arrêt forcé…"); }, get done() { return tr("arrêtée"); }, expect: "stopped" },
};

export const guestKey = (g: Pick<Guest, "node" | "type" | "vmid">) => `${g.node}/${g.type}/${g.vmid}`;

/**
 * Lance une action, suit la tâche Proxmox jusqu'au bout, et affiche l'état attendu tout de suite
 * (mise à jour optimiste) : la liste Proxmox, elle, peut retarder de ~10 s.
 */
export function useGuestActions(connId: number | null, problem: string | null) {
  const qc = useQueryClient();
  const toast = useToast();
  const [busy, setBusy] = useState<Record<string, string>>({});
  const [overrides, setOverrides] = useState<Record<string, { status: string; until: number }>>({});

  const run = useCallback(async (g: Guest, action: GuestAction) => {
    const state = qc.getQueryState<Guest[]>(["cluster", connId, "guests"]);
    const target = state?.data?.find((item) => guestKey(item) === guestKey(g));
    if (problem || !state || state.error || Date.now() - state.dataUpdatedAt > 30_000 ||
        !target || target.name !== g.name || target.status !== g.status) {
      toast("error", tr("État à vérifier. Actualisez la machine puis relancez votre action."));
      void qc.invalidateQueries({ queryKey: ["cluster", connId] });
      return;
    }
    const key = guestKey(g), label = g.name ?? String(g.vmid);
    setBusy((b) => ({ ...b, [key]: LABELS[action].busy }));
    const refetch = () => qc.invalidateQueries({ queryKey: ["cluster", connId, "guests"] });
    try {
      const { upid } = await api<{ upid: string }>(`/api/connections/${connId}/guests/${g.node}/${g.type}/${g.vmid}/${action}`, {
        method: "POST",
        body: {
          confirm: action === "stop",
          // Une seule intention, même si le navigateur retransmet le POST sur une autre socket.
          request_id: Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) => n.toString(16).padStart(2, "0")).join(""),
        },
      });
      const task = await waitTask(connId!, g.node, upid);
      if (task?.ok) {
        toast("ok", `${label} ${LABELS[action].done}`);
        setOverrides((o) => ({ ...o, [key]: { status: LABELS[action].expect, until: Date.now() + 22_000 } }));
      } else {
        toast("error", task ? tr("{label} : la tâche a échoué ({p})", { label, p: task.exitstatus ?? tr("erreur") }) : tr("{label} : la tâche prend trop de temps", { label }));
      }
    } catch (e) {
      toast("error", `${label} : ${(e as Error).message}`);
    } finally {
      setBusy((b) => { const { [key]: _, ...rest } = b; return rest; });
      refetch();
      setTimeout(refetch, 11_000);
      setTimeout(refetch, 21_000);
    }
  }, [connId, qc, toast, problem]);

  // Une seule échéance pour les états optimistes, sans réveiller toute la page chaque seconde.
  useEffect(() => {
    const next = Math.min(...Object.values(overrides).map((o) => o.until));
    if (!Number.isFinite(next)) return;
    const timer = window.setTimeout(() => setOverrides((old) =>
      Object.fromEntries(Object.entries(old).filter(([, o]) => o.until > Date.now()))), Math.max(0, next - Date.now()));
    return () => clearTimeout(timer);
  }, [overrides]);
  const effectiveStatus = useCallback((g: Guest) => {
    const o = overrides[guestKey(g)];
    return o && o.until > Date.now() ? o.status : g.status;
  }, [overrides]);
  return { run, busy, effectiveStatus };
}
