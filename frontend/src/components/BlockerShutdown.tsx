/** Page « Mises à jour » : arrêt propre d'une machine qui bloque la mise à jour (confirmation, tâche Proxmox, puis attente de l'arrêt réel : avec la HA, la tâche finit avant). */
import { useState } from "react";
import { api } from "../lib/api";
import { CONFIRM } from "../lib/guestConfirm";
import { tr } from "../lib/i18n";
import { waitTask } from "../lib/tasks";
import type { Blocker, UpgradeCheck } from "../lib/types/mises-a-jour";
import { Modal } from "./Modal";
import { Notice } from "./ui";

const STOP_SECONDS = 180;      // HA : prise en compte, puis 60 s d'arrêt propre (et quelques secondes de plus si Proxmox force)
const POLL = 3;

export type Shutdown = { name: string; busy: boolean; error?: string };

export function useBlockerShutdown(connId: number, node: string, onChanged: () => void) {
  const [state, setState] = useState<Record<number, Shutdown>>({});
  const stop = async (g: Blocker) => {
    const name = g.name ?? `#${g.vmid}`;
    const set = (s: Shutdown) => setState((all) => ({ ...all, [g.vmid]: s }));
    set({ name, busy: true });
    try {
      const { upid } = await api<{ upid: string }>(`/api/connections/${connId}/guests/${encodeURIComponent(node)}/${g.type}/${g.vmid}/shutdown`, {
        method: "POST",
        body: { request_id: Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) => n.toString(16).padStart(2, "0")).join("") },
      });
      const task = await waitTask(connId, node, upid, 120);
      if (!task) throw new Error(tr("{what} : la tâche prend trop de temps", { what: tr("Arrêt") }));
      if (!task.ok) throw new Error(tr("{what} : la tâche a échoué ({p})", { what: tr("Arrêt"), p: task.exitstatus ?? tr("erreur") }));
      await waitGone(connId, node, g.vmid);
      set({ name, busy: false });
    } catch (e) { set({ name, busy: false, error: (e as Error).message }); }
    onChanged();
  };
  return { state, stop, busy: Object.values(state).some((s) => s.busy) };
}

/** La machine n'est arrêtée que lorsqu'elle quitte la liste du serveur (celle qui autorise la mise à jour). */
async function waitGone(connId: number, node: string, vmid: number) {
  for (let i = 0; i < STOP_SECONDS; i += POLL) {
    try {
      const c = await api<UpgradeCheck>(`/api/connections/${connId}/nodes/${encodeURIComponent(node)}/upgrade`);
      if (!c.blockers.some((b) => b.vmid === vmid)) return;
    } catch { /* lecture passagère en échec : on réessaie */ }
    await new Promise((r) => setTimeout(r, POLL * 1000));
  }
  throw new Error(tr("La machine ne s'est pas éteinte à temps. Regarde sa console ; si elle est gérée par la HA, vérifie aussi son état sur la page « HA »."));
}

export function ShutdownDialog({ guest, onClose, onConfirm }: { guest: Blocker; onClose: () => void; onConfirm: () => void }) {
  const [accept, setAccept] = useState(false);
  const ha = guest.ha !== false;                                        // inconnu : on prévient comme si elle y était
  const mayForce = ha && guest.type === "qemu";                          // la HA ajoute `forceStop=1` à l'arrêt d'une VM (pve-ha-manager, `PVEVM::shutdown`)
  const name = guest.name ?? `#${guest.vmid}`;
  return (
    <Modal title={tr("Éteindre « {name} » ?", { name })} subtitle={`#${guest.vmid} · ${guest.type === "qemu" ? "VM" : "LXC"}`} onClose={onClose}
      onSubmit={onConfirm} submitLabel={tr("Éteindre")} canSubmit={!mayForce || accept}>
      <p className="text-sm text-muted">{CONFIRM.shutdown.text}</p>
      {ha && <Notice kind="warn">
        <p>{guest.ha ? tr("Machine gérée par la HA.") : tr("Impossible de savoir si cette machine est gérée par la HA. Si elle l'est :")}{" "}
          {tr("L'arrêt passe par la HA, qui la garde ensuite à l'état « stopped » : elle ne redémarrera pas seule après la mise à jour.")}</p>
      </Notice>}
      {mayForce && <label className="flex items-start gap-2 rounded-xl border border-warn/40 bg-warn/10 p-3 text-sm">
        <input type="checkbox" className="mt-0.5 size-4 accent-[var(--accent)]" checked={accept} onChange={(e) => setAccept(e.target.checked)} />
        <span>{tr("J'accepte : avec la HA, la VM est forcée à s'arrêter (coupure) si elle ne s'éteint pas en 60 s.")}</span>
      </label>}
    </Modal>
  );
}
