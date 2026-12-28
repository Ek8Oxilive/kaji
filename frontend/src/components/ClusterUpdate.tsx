/** Page « Mises à jour » : mise à jour du cluster nœud par nœud. Vérifications préalables, lancement, suivi, arrêt immédiat et reprise. Le serveur décide de tout. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { maintenanceReason } from "../lib/migration";
import { tr } from "../lib/i18n";
import type { ClusterCheck, ClusterPlan, ClusterRun } from "../lib/types/cluster-update";
import { NodeUpgrade } from "./NodeUpgrade";
import { Button, Notice } from "./ui";

/** Texte d'une vérification ou d'une raison d'arrêt, d'après son code. */
function reason(code: string, detail: string): string {
  switch (code) {
    case "quorum": return tr("Quorum du cluster");
    case "node_offline": return tr("Nœuds en ligne {detail}", { detail });
    case "ceph": return tr("Santé de Ceph : {detail}", { detail });
    case "ha_error": return tr("Services HA sans erreur {detail}", { detail });
    case "single_node": return tr("Un seul nœud : utilise la mise à jour du nœud.");
    case "quorum_loss": return tr("Redémarrer un nœud fera perdre le quorum aux autres le temps du redémarrage (sauf avec un QDevice).");
    case "quorum_loss_ha": return tr("Redémarrer un nœud ferait perdre le quorum alors que la HA est utilisée : les autres nœuds pourraient redémarrer. Refusé.");
    case "busy": return tr("Aucune sauvegarde ni migration en cours {detail}", { detail });
    case "backups": return detail ? tr("Machines sans sauvegarde récente : {detail}", { detail }) : tr("Toutes les machines ont une sauvegarde récente.");
    case "backups_unknown": return tr("Sauvegardes impossibles à vérifier {detail}", { detail: tr(detail) });
    case "maintenance_open": case "maintenance": return tr("Mode maintenance : {detail}", { detail: tr(detail) });
    case "maintenance_blocked": case "drain_blocked": return tr("Le nœud ne peut pas être vidé : {detail}", { detail: tr(detail) });
    case "kaji_unknown": return tr("Kaji ne sait pas s'il tourne dans ce cluster : ajoute son conteneur à KAJI_PROTECTED_VMIDS, ou confirme qu'il tourne ailleurs.");
    case "connection_node": return tr("Kaji se connecte au cluster par ce nœud : il sera injoignable pendant son redémarrage.");
    case "packages_unreadable": return tr("Liste des mises à jour illisible {detail}", { detail });
    case "rights": return tr("Droits manquants sur le nœud : {detail}", { detail });
    case "ha_rules_off": return tr("Règles HA désactivées le temps de vider le nœud, puis réactivées (pendant ce temps, la HA peut placer leurs machines sur n'importe quel nœud en cas de panne) : {detail}", { detail });
    case "ha_rules_restrict": return tr("Règles HA limitées aux nœuds hors témoin le temps de vider le nœud, puis remises telles quelles : {detail}", { detail });
    case "witness_busy": return tr("Des machines tournent sur le nœud témoin : arrête-les d'abord.");
    case "unmovable": return tr("Machines en marche impossibles à déplacer : {detail}", { detail });
    case "nothing": return tr("Aucun paquet à installer selon la dernière actualisation : elle sera refaite nœud par nœud.");
    case "manual_upgrade": return tr("Proxmox n'installe rien par son API : pour chaque nœud, tu lances la mise à jour dans un terminal root@pam, puis Kaji reprend.");
    case "unreadable": return tr("Lecture impossible chez Proxmox : {detail}", { detail: tr(detail) });
    case "apt_failed": return tr("L'actualisation des paquets a échoué : {detail}", { detail });
    case "not_empty": return tr("Des machines ne sont pas arrêtées sur le nœud : {detail}", { detail });
    case "packages_left": return tr("Il reste {detail} paquet(s) à installer : termine la mise à jour.", { detail });
    case "write_failed": return tr("Proxmox a refusé la demande : {detail}", { detail });
    case "reboot_timeout": return tr("Le nœud {detail} n'est pas revenu dans le délai. Vérifie-le (redémarre-le toi-même s'il ne l'a pas fait), puis reprends.", { detail });
    default: return tr("Erreur inattendue (voir les journaux de Kaji).");
  }
}

const stepLabel = (step: string): string => ({
  todo: tr("En attente"), kaji: tr("Kaji à déplacer"), drain: tr("Machines en cours de déplacement"), upgrade: tr("Mise à jour à lancer"),
  verify: tr("Vérification des paquets"), reboot: tr("Redémarrage"), check: tr("Contrôle du quorum et de Ceph"), restore: tr("Retour des machines"),
  done: tr("Terminé"), skipped: tr("Déjà à jour"),
}[step] ?? step);

const levelClass = (c: ClusterCheck) => c.level === "ok" ? "text-ok" : c.level === "warn" ? "text-warn" : "text-danger";

function Setup({ connId, onStarted }: { connId: number; onStarted: () => void }) {
  const [open, setOpen] = useState(false);
  const [excluded, setExcluded] = useState<string[]>([]);
  const [accept, setAccept] = useState<string[]>([]);
  const [typed, setTyped] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const q = useQuery({ queryKey: ["cluster-checks", connId], enabled: open, gcTime: 0, retry: false, queryFn: () => api<ClusterPlan>(`/api/connections/${connId}/cluster-update/checks`) });
  const plan = q.data;
  const nodes = (plan?.nodes ?? []).filter((n) => n.online && !excluded.includes(n.node)).map((n) => n.node);
  const blocked = (plan?.checks ?? []).some((c) => c.level === "block" && !(c.accept && accept.includes(c.accept)));
  const start = async () => {
    setBusy(true); setError("");
    try {
      await api(`/api/connections/${connId}/cluster-update`, { method: "POST", body: { nodes, accept, confirm: true, type_name: typed } });
      onStarted();
    } catch (e) { setError((e as Error).message); void q.refetch(); }
    setBusy(false);
  };
  if (!open) return <Button className="!px-3 !py-1.5" onClick={() => setOpen(true)}>{tr("Mettre à jour le cluster…")}</Button>;
  return (
    <div className="space-y-3 text-sm">
      {q.isLoading && <p className="text-muted">{tr("Vérifications préalables en cours…")}</p>}
      {q.error && <Notice kind="error">{(q.error as Error).message}</Notice>}
      {plan && <>
        <ul className="space-y-1.5">
          {plan.checks.map((c) => (
            <li key={`${c.code}/${c.node}`} className="flex gap-2">
              <span aria-hidden className={levelClass(c)}>{c.level === "ok" ? "✓" : c.level === "warn" ? "!" : "✕"}</span>
              <div className="min-w-0 break-words">
                <span className={levelClass(c)}>{c.node ? `${c.node} : ` : ""}{reason(c.code, c.detail)}</span>
                {c.level === "block" && c.accept && <label className="mt-1 flex items-center gap-2 text-muted">
                  <input type="checkbox" checked={accept.includes(c.accept)} onChange={(e) => setAccept(e.target.checked ? [...accept, c.accept!] : accept.filter((a) => a !== c.accept))} />
                  {tr("Je l'accepte et je continue")}</label>}
              </div>
            </li>
          ))}
        </ul>
        <fieldset className="space-y-2">
          <legend className="font-medium">{tr("Nœuds, un par un")}</legend>
          {plan.nodes.map((n) => (
            <div key={n.node} className="rounded-xl border border-line bg-surface2 p-2">
              <label className="flex flex-wrap items-center gap-2">
                <input type="checkbox" disabled={!n.online} checked={nodes.includes(n.node)}
                  onChange={(e) => setExcluded(e.target.checked ? excluded.filter((x) => x !== n.node) : [...excluded, n.node])} />
                <span className="font-medium">{n.node}</span>
                <span className="text-muted">
                  {n.witness ? tr("témoin, sans machine") : tr("{length} machine(s) à déplacer", { length: n.machines.filter((m) => !m.reason).length })}
                  {n.packages !== null ? ` · ${tr("{length} paquet(s)", { length: n.packages })}` : ""}
                  {n.kaji ? ` · ${tr("porte Kaji : en dernier")}` : ""}
                </span>
              </label>
              {n.machines.some((m) => m.running && m.mode === "restart") && <p className="text-xs text-warn">{tr("Conteneurs redémarrés pendant leur déplacement : {list}", { list: n.machines.filter((m) => m.running && m.mode === "restart").map((m) => m.vmid).join(", ") })}</p>}
              {n.machines.some((m) => m.reason) && <p className="text-xs text-muted">{tr("Restent sur le nœud : {list}", { list: n.machines.filter((m) => m.reason).map((m) => `${m.vmid} (${maintenanceReason(m.reason!)})`).join(", ") })}</p>}
            </div>
          ))}
        </fieldset>
        <label className="block text-xs text-muted">{tr("Retape le nom de la connexion « {name} » pour confirmer", { name: plan.name })}
          <input className="field mt-1" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" autoCapitalize="none" spellCheck={false} /></label>
        <p className="text-xs text-warn">{tr("Jamais essayée sur un vrai cluster : fonction expérimentale.")}</p>
      </>}
      {error && <Notice kind="error">{error}</Notice>}
      <div className="flex flex-wrap gap-2">
        <Button variant="danger" className="!px-3 !py-1.5" disabled={busy || blocked || !plan || nodes.length === 0 || typed !== plan.name} onClick={start}>{tr("Lancer la mise à jour du cluster")}</Button>
        <Button variant="ghost" className="!px-3 !py-1.5" disabled={q.isFetching} onClick={() => void q.refetch()}>{tr("Revérifier")}</Button>
        <Button variant="ghost" className="!px-3 !py-1.5" onClick={() => setOpen(false)}>{tr("Fermer")}</Button>
      </div>
    </div>
  );
}

function Progress({ connId, run, onChanged }: { connId: number; run: ClusterRun; onChanged: () => void }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const node = run.nodes[run.current]?.node;
  const send = async (action: "continue" | "stop" | "close") => {
    setBusy(true); setError("");
    try {
      await api(`/api/connections/${connId}/cluster-update/${run.id}/${action}`, { method: "POST", ...(action === "stop" ? {} : { body: { confirm: true } }) });
    } catch (e) { setError((e as Error).message); }
    setBusy(false);
    onChanged();
  };
  const live = run.status === "running" || run.status === "waiting";
  return (
    <div className="space-y-3 text-sm">
      {/* Toujours en tête tant que la mise à jour n'est pas finie : un seul clic, sans confirmation. */}
      {live && <div className="space-y-1">
        <Button variant="danger" className="w-full !py-3 !text-base font-semibold sm:w-auto" onClick={() => void send("stop")}>{tr("Arrêter maintenant")}</Button>
        <p className="text-xs text-muted">{tr("Kaji n'envoie plus rien au cluster. Une migration ou un redémarrage déjà lancé se termine seul ; les machines déplacées ne sont pas remises.")}</p>
      </div>}
      <ol className="space-y-1">
        {run.nodes.map((n, i) => (
          <li key={n.node} className={`flex flex-wrap justify-between gap-2 rounded-lg px-2 py-1 ${i === run.current && run.status !== "ok" ? "bg-surface2" : ""}`}>
            <span className="font-medium">{n.node}{n.witness ? ` (${tr("témoin")})` : ""}</span>
            <span className={n.step === "done" || n.step === "skipped" ? "text-ok" : "text-muted"}>{stepLabel(n.step)}</span>
          </li>
        ))}
      </ol>
      {run.status === "ok" && <Notice kind="ok">{tr("Mise à jour du cluster terminée.")}</Notice>}
      {run.status === "stopped" && <Notice kind="warn">{tr("Arrêtée. Kaji ne touche plus au cluster.")}</Notice>}
      {run.status === "interrupted" && <Notice kind="warn">{tr("Interrompue par un redémarrage de Kaji. Rien ne repart sans toi.")}</Notice>}
      {run.status === "failed" && <Notice kind="error">{reason(run.error_code ?? "", run.error_detail ?? "")}</Notice>}
      {run.status === "waiting" && run.wait === "kaji" && node && <Notice kind="warn">{tr("Kaji (ou une machine protégée) tourne sur {node} : migre-le à la main vers un nœud déjà mis à jour, attends que Kaji revienne, puis continue.", { node })}</Notice>}
      {run.status === "waiting" && run.wait === "upgrade" && node && <>
        <Notice kind="warn">{tr("{node} est vide. Lance sa mise à jour ci-dessous, tape exit à la fin, puis continue : Kaji vérifiera, redémarrera le nœud et remettra les machines.", { node })}</Notice>
        <NodeUpgrade key={node} connId={connId} node={node} inCluster />
      </>}
      {error && <Notice kind="error">{error}</Notice>}
      <div className="flex flex-wrap gap-2">
        {run.status === "waiting" && <Button className="!px-3 !py-1.5" disabled={busy} onClick={() => void send("continue")}>{run.wait === "upgrade" ? tr("Mise à jour terminée : continuer") : tr("Continuer")}</Button>}
        {["stopped", "failed", "interrupted"].includes(run.status) && <Button className="!px-3 !py-1.5" disabled={busy} onClick={() => void send("continue")}>{tr("Reprendre")}</Button>}
        {run.status !== "running" && <Button variant="ghost" className="!px-3 !py-1.5" disabled={busy} onClick={() => void send("close")}>{run.status === "ok" ? tr("Fermer") : tr("Abandonner")}</Button>}
      </div>
    </div>
  );
}

export function ClusterUpdate({ connId }: { connId: number }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["cluster-update", connId], retry: false, refetchInterval: (s) => s.state.data?.run?.status === "running" ? 3000 : 15000,
    queryFn: () => api<{ run: ClusterRun | null }>(`/api/connections/${connId}/cluster-update`) });
  const changed = () => void qc.invalidateQueries({ queryKey: ["cluster-update", connId] });
  return (
    <section className="panel space-y-3 p-4" aria-label={tr("Mise à jour du cluster")}>
      <div>
        <h2 className="text-lg font-semibold">{tr("Mise à jour du cluster")}</h2>
        <p className="text-sm text-muted">{tr("Nœud par nœud : déplacer les machines, mettre à jour, redémarrer, vérifier, remettre. Arrêt au moindre problème.")}</p>
      </div>
      {q.error && <Notice kind="error">{(q.error as Error).message}</Notice>}
      {q.data && (q.data.run ? <Progress connId={connId} run={q.data.run} onChanged={changed} /> : <Setup connId={connId} onStarted={changed} />)}
    </section>
  );
}
