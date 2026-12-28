/** Fenêtres du mode maintenance : mise en maintenance (aperçu, destination, cases, nom retapé), sortie (aperçu puis confirmation), reprise, clôture sans remise. */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type ClusterStatus } from "../lib/api";
import { tr } from "../lib/i18n";
import { maintenanceApi } from "../lib/maintenance";
import type { MaintenancePlan, MaintenanceRun } from "../lib/types/maintenance";
import { useWitness } from "../lib/useWitness";
import { MaintenancePlanView, movers, needsRemaining, needsRunning, stayers } from "./MaintenancePlanView";
import { Modal } from "./Modal";
import { Notice } from "./ui";

type Common = { connId: number; node: string; onClose: () => void; onDone: (run: MaintenanceRun) => void };
const check = "mt-0.5 size-4 accent-[var(--accent)]";

function Retype({ node, value, onChange }: { node: string; value: string; onChange: (v: string) => void }) {
  return <label className="block text-xs text-muted">{tr("Retape")}{" "}<code>{node}</code>{" "}{tr("pour confirmer")}
    <input value={value} onChange={(e) => onChange(e.target.value)} autoComplete="off" autoCapitalize="none" spellCheck={false} className="field mt-1" /></label>;
}
const AcceptRunning = ({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) => (
  <label className="flex items-start gap-2 rounded-xl border border-warn/40 bg-warn/10 p-3 text-sm"><input type="checkbox" className={check} checked={checked} onChange={(e) => onChange(e.target.checked)} />
    <span>{tr("Je confirme : les VM en marche migrent à chaud, les conteneurs en marche sont arrêtés puis redémarrés (coupure de service).")}</span></label>
);

const AcceptRemaining = ({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) => (
  <label className="flex items-start gap-2 rounded-xl border border-warn/40 bg-warn/10 p-3 text-sm"><input type="checkbox" className={check} checked={checked} onChange={(e) => onChange(e.target.checked)} />
    <span>{tr("Je confirme : les machines listées « ne bougent pas » restent sur ce nœud (elles seront coupées si le nœud s'arrête).")}</span></label>
);

const AcceptRules = ({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) => (
  <label className="flex items-start gap-2 rounded-xl border border-warn/40 bg-warn/10 p-3 text-sm"><input type="checkbox" className={check} checked={checked} onChange={(e) => onChange(e.target.checked)} />
    <span>{tr("Je confirme : Kaji met de côté les règles HA qui empêchent la migration, et les remet après le retour des machines.")}</span></label>
);

/** Appelle `run`, remonte l'erreur du serveur telle quelle. */
function useSubmit(run: () => Promise<MaintenanceRun>, onDone: (r: MaintenanceRun) => void) {
  const [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  const submit = async () => {
    setBusy(true); setError(null);
    try { onDone(await run()); } catch (e) { setError((e as Error).message); setBusy(false); }
  };
  return { busy, error, submit };
}

export function StartMaintenanceDialog({ connId, node, onClose, onDone }: Common) {
  const cluster = useQuery({ queryKey: ["cluster-status", connId], queryFn: () => api<ClusterStatus>(`/api/connections/${connId}/cluster/status`) });
  const witness = useWitness(connId);
  const nodes = (cluster.data?.nodes ?? []).filter((n) => n.online && n.name !== node && !witness.has(n.name)).map((n) => n.name);
  const [target, setTarget] = useState(""), [localDisks, setLocalDisks] = useState(true);
  const [acceptRunning, setAcceptRunning] = useState(false), [acceptRemaining, setAcceptRemaining] = useState(false), [typed, setTyped] = useState("");
  const [acceptRules, setAcceptRules] = useState(false);
  const plan = useQuery({ queryKey: ["maintenance-plan", connId, node, target, localDisks], retry: false, staleTime: 0, gcTime: 0,
    queryFn: () => maintenanceApi.planStart(connId, node, { with_local_disks: localDisks, target: target || null }) });
  const p = plan.data;
  const reset = () => { setAcceptRunning(false); setAcceptRemaining(false); setAcceptRules(false); };
  const hasRules = (p?.ha_rules?.length ?? 0) > 0;
  const { busy, error, submit } = useSubmit(() => maintenanceApi.start(connId, node, { with_local_disks: localDisks, target: target || null,
    accept_running: acceptRunning, accept_remaining: acceptRemaining, accept_rules: acceptRules, type_name: typed }), onDone);
  const ready = !!p && !p.blocked && movers(p).length + stayers(p).length > 0 && typed === node && (!needsRunning(p) || acceptRunning) && (!needsRemaining(p) || acceptRemaining) && (!hasRules || acceptRules);
  return (
    <Modal title={tr("Mettre « {node} » en maintenance", { node })} subtitle={tr("Les machines sont migrées vers les autres nœuds, une à la fois.")} onClose={busy ? () => {} : onClose} onSubmit={submit}
      submitLabel={tr("Lancer la maintenance")} danger busy={busy} error={error} canSubmit={ready} wide>
      <label className="block space-y-1 text-sm"><span className="text-muted">{tr("Nœud de destination")}</span>
        <select className="field" value={target} onChange={(e) => { setTarget(e.target.value); reset(); }}>
          <option value="">{tr("Automatique")}</option>{nodes.map((n) => <option key={n}>{n}</option>)}</select></label>
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" className="size-4 accent-[var(--accent)]" checked={localDisks} onChange={(e) => { setLocalDisks(e.target.checked); reset(); }} />{" "}{tr("Copier aussi les disques locaux")}</label>
      {plan.isFetching ? <p className="text-sm text-muted">{tr("Vérifications de Proxmox en cours…")}</p>
        : plan.error ? <Notice kind="error">{(plan.error as Error).message}</Notice>
        : p && <MaintenancePlanView plan={p} />}
      {p && !plan.isFetching && !p.blocked && <>
        {needsRunning(p) && <AcceptRunning checked={acceptRunning} onChange={setAcceptRunning} />}
        {needsRemaining(p) && <AcceptRemaining checked={acceptRemaining} onChange={setAcceptRemaining} />}
        {hasRules && <AcceptRules checked={acceptRules} onChange={setAcceptRules} />}
        <Retype node={node} value={typed} onChange={setTyped} />
      </>}
    </Modal>
  );
}

export function RestoreMaintenanceDialog({ connId, node, run, onClose, onDone }: Common & { run: MaintenanceRun }) {
  const plan = useQuery({ queryKey: ["maintenance-restore-plan", connId, run.id], retry: false, staleTime: 0, gcTime: 0, queryFn: () => maintenanceApi.planRestore(connId, run.id, node) });
  const [accept, setAccept] = useState(false), [acceptRemaining, setAcceptRemaining] = useState(false), [typed, setTyped] = useState("");
  const p: MaintenancePlan | undefined = plan.data;
  const { busy, error, submit } = useSubmit(() => maintenanceApi.restore(connId, run.id, node, accept, acceptRemaining), onDone);
  const ready = !!p && !p.blocked && typed === node && (!needsRunning(p) || accept) && (!needsRemaining(p) || acceptRemaining);
  return (
    <Modal title={tr("Sortir « {node} » de la maintenance", { node })} subtitle={tr("Chaque machine déplacée retourne sur son nœud d'origine.")} onClose={busy ? () => {} : onClose} onSubmit={submit}
      submitLabel={tr("Remettre les machines")} danger busy={busy} error={error} canSubmit={ready} wide>
      {plan.isFetching ? <p className="text-sm text-muted">{tr("Vérifications de Proxmox en cours…")}</p>
        : plan.error ? <Notice kind="error">{(plan.error as Error).message}</Notice>
        : p && <MaintenancePlanView plan={p} />}
      {p && !plan.isFetching && !p.blocked && <>
        {needsRunning(p) && <AcceptRunning checked={accept} onChange={setAccept} />}
        {needsRemaining(p) && <AcceptRemaining checked={acceptRemaining} onChange={setAcceptRemaining} />}
        <Retype node={node} value={typed} onChange={setTyped} />
      </>}
    </Modal>
  );
}

export function ResumeMaintenanceDialog({ connId, run, onClose, onDone }: Omit<Common, "node"> & { run: MaintenanceRun }) {
  const [accept, setAccept] = useState(false), [acceptRemaining, setAcceptRemaining] = useState(false), [acceptRules, setAcceptRules] = useState(false);
  const { busy, error, submit } = useSubmit(() => maintenanceApi.resume(connId, run.id, accept, acceptRemaining, acceptRules), onDone);
  const todo = run.items.filter((i) => i.status === "pending" || i.status === "migrating" || i.status === "failed");
  return (
    <Modal title={tr("Reprendre la maintenance")} subtitle={tr("La phase en cours reprend là où elle s'est arrêtée.")} onClose={busy ? () => {} : onClose} onSubmit={submit}
      submitLabel={tr("Reprendre")} busy={busy} error={error}>
      <p className="text-sm text-muted">{tr("Machines restant à traiter : {count}", { count: todo.length })}</p>
      <p className="text-xs text-muted">{tr("Pas d'aperçu à la reprise : coche ce qui s'applique, le serveur refuse si une case manque.")}</p>
      <AcceptRunning checked={accept} onChange={setAccept} />
      <AcceptRemaining checked={acceptRemaining} onChange={setAcceptRemaining} />
      {run.phase === "drain" && <AcceptRules checked={acceptRules} onChange={setAcceptRules} />}
    </Modal>
  );
}

export function CloseMaintenanceDialog({ connId, node, run, onClose, onDone }: Common & { run: MaintenanceRun }) {
  const [typed, setTyped] = useState("");
  const { busy, error, submit } = useSubmit(() => maintenanceApi.close(connId, run.id, node), onDone);
  return (
    <Modal title={tr("Quitter la maintenance sans remettre les machines")} onClose={busy ? () => {} : onClose} onSubmit={submit}
      submitLabel={tr("Quitter la maintenance")} danger busy={busy} error={error} canSubmit={typed === node}>
      <Notice kind="warn">{tr("Les machines déjà déplacées restent où elles sont : rien n'est remis sur « {node} ».", { node })}</Notice>
      <p className="text-sm text-muted">{tr("Les règles HA mises de côté ne sont réactivées que si cela ne déplace aucune machine ; sinon un bandeau le rappelle, avec un bouton « Réactiver ».")}</p>
      <Retype node={node} value={typed} onChange={setTyped} />
    </Modal>
  );
}
