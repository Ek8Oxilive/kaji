/** Mise à jour de Kaji : version, nouveautés, bouton, suivi et réglage des notifications (page « Mises à jour ») ; avis sur le tableau de bord. Administrateurs seulement. */
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import { updating, useKajiUpdate } from "../lib/kajiUpdate";
import type { KajiRun, KajiUpdate } from "../lib/types/kaji-update";
import { ConfirmDialog } from "./ConfirmDialog";
import { when } from "./TaskDrawer";
import { Button, Notice } from "./ui";

const STEPS: Record<KajiRun["step"], () => string> = {
  preparation: () => tr("préparation"), sauvegarde: () => tr("sauvegarde de la base"), telechargement: () => tr("téléchargement"),
  construction: () => tr("construction"), demarrage: () => tr("démarrage"), controle: () => tr("contrôle de santé"), retour: () => tr("retour arrière"),
};
const ERRORS: Record<NonNullable<KajiUpdate["error"]>, () => string> = {
  network: () => tr("GitHub est injoignable."), rate_limit: () => tr("GitHub limite les demandes pour le moment."),
  unknown_version: () => tr("La version installée n'existe pas sur GitHub (commit local ?)."), reply: () => tr("Réponse de GitHub inattendue."),
};
const INSTALL = "cd ~/kaji && git pull && sh tools/update.sh --install && kaji-maj";

function Run({ run }: { run: KajiRun }) {
  const step = STEPS[run.step]();
  const date = run.finished_at ? when(run.finished_at) : "";
  if (run.state === "en_cours") return <Notice kind="warn">{tr("Mise à jour en cours : {step}. Kaji redémarre à la fin ; cette page se rétablit seule.", { step })}</Notice>;
  if (run.state === "reussie") return <Notice kind="ok"><div className="flex flex-wrap items-center justify-between gap-2">
    <span>{tr("Dernière mise à jour réussie le {date}.", { date })}</span>
    <Button variant="ghost" className="!px-3 !py-1.5" onClick={() => location.reload()}>{tr("Recharger la page")}</Button></div></Notice>;
  if (run.state === "a_jour") return <Notice kind="ok">{tr("Kaji était déjà à jour ({date}).", { date })}</Notice>;
  if (run.state === "echec") return <Notice kind="error">{tr("La mise à jour a échoué à l'étape « {step} ». L'ancien Kaji n'a pas été redémarré. Détail : commande kaji-maj --log.", { step })}</Notice>;
  if (run.state === "annulee") return <Notice kind="error">{tr("La nouvelle version ne répondait pas : retour à l'ancienne, qui fonctionne. Détail : commande kaji-maj --log.")}</Notice>;
  if (run.state === "casse") return <Notice kind="error">{tr("La mise à jour et le retour arrière ont échoué. Dans la console de la machine de Kaji : kaji-maj --log.")}</Notice>;
  return <Notice kind="error">{tr("La mise à jour s'est interrompue à l'étape « {step} » sans résultat. Vérifiez avec la commande kaji-maj --log.", { step })}</Notice>;
}

export function KajiUpdatePanel() {
  const qc = useQueryClient();
  const { admin, query } = useKajiUpdate();
  const [busy, setBusy] = useState(false), [err, setErr] = useState<string | null>(null), [ask, setAsk] = useState(false);
  if (!admin) return null;
  const d = query.data;
  const send = async (path: string, method: "POST" | "PUT", body?: unknown) => {
    setBusy(true); setErr(null);
    try { qc.setQueryData(["kaji-update"], await api<KajiUpdate>(path, { method, body })); } catch (e) { setErr((e as Error).message); }
    setBusy(false);
  };
  const running = updating(d);
  return (
    <section className="panel space-y-3 p-4" aria-label={tr("Mise à jour de Kaji")}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-lg font-semibold">{tr("Mise à jour de Kaji")}</h2>
          {d && <p className="text-sm text-muted">
            {d.version ? tr("Version installée : {version}", { version: d.version.slice(0, 7) }) : tr("Version installée inconnue.")}
            {d.checked_at && <>{" · "}{tr("Vérifié le {date}", { date: when(d.checked_at) })}</>}
          </p>}
          {d && d.available !== null && !d.error && <p className={`text-sm ${d.available ? "text-warn" : "text-ok"}`}>
            {d.available ? tr("Nouvelle version disponible : {count} changement(s).", { count: d.available }) : tr("Kaji est à jour.")}
          </p>}
        </div>
        {d && <div className="flex flex-wrap gap-2">
          <Button variant="ghost" className="!px-3 !py-1.5" disabled={busy || running || !d.version || !d.check_allowed} onClick={() => send("/api/kaji-update/check", "POST")}>{tr("Vérifier maintenant")}</Button>
          <Button className="!px-3 !py-1.5" disabled={busy || running || !d.installed} onClick={() => setAsk(true)}>{tr("Mettre à jour Kaji…")}</Button>
        </div>}
      </div>
      {!d && query.error && <Notice kind="error">{(query.error as Error).message}</Notice>}
      {d && query.error && running && <Notice kind="warn">{tr("Kaji redémarre…")}</Notice>}
      {err && <Notice kind="error">{err}</Notice>}
      {d?.error && <Notice kind="warn">{ERRORS[d.error]()}</Notice>}
      {d?.request === "pending" && d.run?.state !== "en_cours" && <Notice kind="warn">{tr("Mise à jour demandée : elle démarre dans quelques secondes.")}</Notice>}
      {d?.request === "ignored" && <Notice kind="error">{tr("La demande n'a pas été prise en charge. Sur la machine de Kaji : systemctl status kaji-maj.path")}</Notice>}
      {d?.run && d.request !== "pending" && <Run run={d.run} />}
      {d && !d.installed && <div className="space-y-1 text-sm text-muted">
        <p>{tr("Pour activer ce bouton, une seule fois, dans la console de la machine de Kaji :")}</p>
        <code className="block overflow-x-auto rounded-lg bg-surface2 px-3 py-2">{INSTALL}</code>
      </div>}
      {d && d.changes.length > 0 && <ul className="max-h-60 list-disc overflow-y-auto pl-5 text-sm text-muted">{d.changes.map((c, i) => <li key={i}>{c}</li>)}</ul>}
      {d && <div className="space-y-1.5 text-sm">
        <label className="flex items-center gap-2"><input type="checkbox" checked={d.check_enabled && d.check_allowed} disabled={busy || !d.check_allowed}
          onChange={(e) => send("/api/kaji-update/settings", "PUT", { check_enabled: e.target.checked, notify: d.notify })} />{tr("Chercher les nouvelles versions (GitHub, toutes les 6 heures)")}</label>
        <label className="flex items-center gap-2"><input type="checkbox" checked={d.notify} disabled={busy}
          onChange={(e) => send("/api/kaji-update/settings", "PUT", { check_enabled: d.check_enabled, notify: e.target.checked })} />{tr("Me prévenir par e-mail / Teams")}</label>
        <p className="text-xs text-muted">{tr("Les messages partent par les canaux réglés dans le rapport de santé (page Tâches), au plus une fois par jour.")}</p>
      </div>}
      {ask && <ConfirmDialog title={tr("Mettre à jour Kaji ?")} confirmLabel={tr("Mettre à jour")} onCancel={() => setAsk(false)}
        onConfirm={() => { setAsk(false); void send("/api/kaji-update", "POST", { confirm: true }); }}>
        <p>{tr("La base est sauvegardée, puis Kaji est reconstruit et redémarré : interface et consoles coupées un court instant. Si la nouvelle version ne répond pas, l'ancienne est remise.")}</p>
      </ConfirmDialog>}
    </section>
  );
}

export function KajiUpdateNotice({ onOpen }: { onOpen: () => void }) {
  const d = useKajiUpdate().query.data;
  if (!d?.available) return null;
  return (
    <Notice kind="warn">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="font-medium">{tr("Nouvelle version de Kaji disponible")}</p>
        <Button variant="ghost" className="!px-3 !py-1.5" onClick={onOpen}>{tr("Voir la mise à jour")}</Button>
      </div>
    </Notice>
  );
}
