import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import { witnessKey } from "../lib/useWitness";
import { ConfirmDialog } from "./ConfirmDialog";
import { Button, Notice } from "./ui";

/** Désigner ou retirer un nœud témoin (administrateurs) : bouton d'une ligne de la page Cluster. Une confirmation est demandée s'il porte déjà des machines. */
export function WitnessButton({ connId, node, witness }: { connId: number; node: string; witness: boolean }) {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], staleTime: 60_000, queryFn: () => api<{ role: string }>("/api/auth/me") });
  const guests = useQuery({ queryKey: ["guests", connId], staleTime: 10_000, queryFn: () => api<{ node: string }[]>(`/api/connections/${connId}/guests`) });
  const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const here = (guests.data ?? []).filter((g) => g.node === node).length;
  if (me.data?.role !== "admin") return null;
  const send = async (confirm: boolean) => {
    setAsk(false); setBusy(true); setError("");
    const url = `/api/connections/${connId}/witness-nodes/${encodeURIComponent(node)}`;
    try {
      await api(url, witness ? { method: "DELETE" } : { method: "PUT", body: { confirm } });
      await qc.invalidateQueries({ queryKey: witnessKey(connId) });
      await qc.invalidateQueries({ queryKey: ["migrate", connId] });
    } catch (e) { setError((e as Error).message); }
    setBusy(false);
  };
  return (
    <div className="space-y-2">
      <Button variant="ghost" className="whitespace-nowrap !px-3 !py-1.5" disabled={busy || guests.isLoading} onClick={() => (!witness && here > 0 ? setAsk(true) : void send(false))}>
        {witness ? tr("Retirer le témoin") : tr("Désigner témoin")}
      </Button>
      {error && <Notice kind="error">{error}</Notice>}
      {ask && <ConfirmDialog title={tr("Désigner « {node} » témoin ?", { node })} confirmLabel={tr("Désigner témoin")} onConfirm={() => void send(true)} onCancel={() => setAsk(false)}>
        {tr("Ce nœud porte déjà {count} machine(s). Elles y restent et continuent de tourner : Kaji ne les déplace pas, il n'en ajoute plus.", { count: here })}
      </ConfirmDialog>}
    </div>
  );
}

/** Ce que le réglage fait, et surtout ce qu'il ne fait pas. */
export function WitnessHelp() {
  return (
    <Notice kind="ok">
      {tr("Un nœud témoin sert seulement au vote : Kaji n'y migre, n'y crée, n'y clone et n'y restaure aucune machine. Ce réglage ne concerne que Kaji : Proxmox et la HA peuvent encore y placer des machines. Pour l'empêcher côté Proxmox, limite chaque règle HA d'affinité de nœud aux autres nœuds et coche « Stricte » (page HA). Kaji ne le fait pas à ta place.")}
    </Notice>
  );
}
