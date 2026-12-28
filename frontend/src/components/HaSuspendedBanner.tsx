/** Bandeau de toutes les pages : les règles HA que Kaji a mises de côté et n'a pas encore remises, avec « Réactiver » quand plus rien ne s'en charge. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import type { HaSuspension } from "../lib/types/maintenance";
import { Modal } from "./Modal";
import { Button, Notice } from "./ui";

export function HaSuspendedBanner({ admin }: { admin: boolean }) {
  const qc = useQueryClient();
  const [ask, setAsk] = useState<HaSuspension | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  const q = useQuery({ queryKey: ["ha-suspensions"], retry: false, refetchInterval: 10_000, queryFn: () => api<{ items: HaSuspension[] }>("/api/ha-suspensions") });
  const items = q.data?.items ?? [];
  const restore = async () => {
    if (!ask) return;
    setBusy(true); setError(null);
    try {
      await api(`/api/connections/${ask.connection_id}/ha-suspensions/${ask.id}/restore`, { method: "POST", body: { confirm: true } });
      setAsk(null);
    } catch (e) { setError((e as Error).message); }
    setBusy(false);
    void qc.invalidateQueries({ queryKey: ["ha-suspensions"] });
  };
  if (items.length === 0) return null;
  return (
    <div className="mx-auto mb-4 max-w-4xl space-y-2">
      {items.map((s) => (
        <Notice key={s.id} kind={s.expected ? "warn" : "error"}>
          <div className="flex flex-wrap items-center gap-2">
            <div className="min-w-0 flex-1 basis-56 break-words">
              <p className="font-medium">{s.expected
                ? tr("Règle HA « {rule} » mise de côté le temps de la maintenance de {node} ({connection}).", { rule: s.rule, node: s.node, connection: s.connection ?? "" })
                : tr("Règle HA « {rule} » toujours pas remise ({connection}, maintenance de {node}).", { rule: s.rule, node: s.node, connection: s.connection ?? "" })}</p>
              <p className="text-xs">{s.mode === "disable" ? tr("Désactivée") : tr("Limitée à {nodes}, sans priorité", { nodes: s.nodes.join(", ") })} · {s.resources.join(", ")}
                {s.expected ? ` · ${tr("Elle sera remise au retour des machines.")}` : s.error ? ` · ${tr(s.error)}` : ""}</p>
            </div>
            {admin && !s.expected && !s.busy && <Button className="!px-3 !py-1.5" onClick={() => { setError(null); setAsk(s); }}>{tr("Réactiver")}</Button>}
          </div>
        </Notice>))}
      {ask && <Modal title={tr("Réactiver la règle « {rule} »", { rule: ask.rule })} onClose={busy ? () => {} : () => setAsk(null)} onSubmit={restore} submitLabel={tr("Réactiver")} busy={busy} error={error && tr(error)}>
        <Notice kind="warn">{tr("La règle reprend effet tout de suite : la HA peut aussitôt ramener ses machines sur le nœud prioritaire.")}</Notice>
      </Modal>}
    </div>
  );
}
