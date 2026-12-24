/** Avis des tests de restauration (#637) : copie temporaire restée sur le cluster (toujours affichée) et dernier essai planifié en échec ; et le résultat court d'un essai. */
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import { lastTest, shortDate, testsKey, toneClass, useRestoreTests, verdict, withWhat } from "../lib/restoreTests";
import type { RestoreTest } from "../lib/types/essais";
import { when } from "./TaskDrawer";
import { Button, Notice } from "./ui";

/** Une copie laissée : pourquoi, et quoi faire. Kaji ne supprime que ce qu'il reconnaît. */
function Leftover({ connId, test, admin }: { connId: number; test: RestoreTest; admin: boolean }) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null), [asked, setAsked] = useState(false);
  const act = async (what: "cleanup" | "dismiss") => {
    setBusy(true); setError(null);
    try {
      await api(`/api/connections/${connId}/restore-tests/${test.id}/${what}`, { method: "POST", body: { confirm: true } });
      await qc.invalidateQueries({ queryKey: testsKey(connId) });
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); setAsked(false); }
  };
  return (
    <Notice kind="error">
      <p className="font-medium">{tr("Copie temporaire non supprimée : machine #{vmid} « {name} » sur {node}", { vmid: test.vmid, name: test.copy_name, node: test.node })}</p>
      <p className="break-words">{withWhat(test.cleanup_detail)}. {tr("Aucun nouvel essai ne partira tant qu'elle est signalée.")}</p>
      {admin && (
        <div className="mt-2 flex flex-wrap gap-2">
          <Button type="button" variant="danger" className="!px-3 !py-1.5" disabled={busy} onClick={() => act("cleanup")}>{tr("Retenter la suppression")}</Button>
          {asked
            ? <Button type="button" variant="ghost" className="!px-3 !py-1.5" disabled={busy} onClick={() => act("dismiss")}>{tr("Confirmer : je m'en occupe dans Proxmox")}</Button>
            : <Button type="button" variant="ghost" className="!px-3 !py-1.5" disabled={busy} onClick={() => setAsked(true)}>{tr("Ne plus signaler…")}</Button>}
        </div>)}
      {error && <p className="mt-1">{error}</p>}
    </Notice>
  );
}

/** Tableau de bord et page Sauvegardes. `failures` : signaler aussi un dernier essai planifié qui a échoué ou n'a pas pu partir. */
export function RestoreTestNotice({ connId, failures = false, onOpen }: { connId: number | null; failures?: boolean; onOpen?: () => void }) {
  const { query, admin } = useRestoreTests(connId);
  const d = query.data;
  if (!d || connId === null) return null;
  const bad = failures ? d.schedules.filter((s) => s.enabled).map((s) => d.items.find((t) => t.schedule_id === s.id && t.status !== "running")).filter((t) => !!t && t.status !== "ok" && t.status !== "stopped") as RestoreTest[] : [];
  return (
    <>
      {d.leftovers.map((t) => <Leftover key={t.id} connId={connId} test={t} admin={admin} />)}
      {bad.length > 0 && (
        <Notice kind="warn">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="min-w-0">
              <p className="font-medium">{tr("Test de restauration planifié : {count} sans preuve", { count: bad.length })}</p>
              {bad.map((t) => <p key={t.id} className="break-words text-xs">{t.source_name ?? "VM"} #{t.source_vmid} · {when(t.created_at)} : {verdict(t).long}</p>)}
            </div>
            {onOpen && <Button variant="ghost" className="!px-3 !py-1.5" onClick={() => { try { sessionStorage.setItem("kaji.backupsTab", "tests"); } catch { /* ignoré */ } onOpen(); }}>{tr("Voir les essais")}</Button>}
          </div>
        </Notice>)}
    </>
  );
}

/** « Essai du 24/12 : Le système répond », à côté d'une sauvegarde ou d'une machine. Rien si elle n'a jamais été essayée (ou `none`). */
export function LastTest({ connId, volid, vmid, none }: { connId: number; volid?: string; vmid?: number; none?: boolean }) {
  const { query } = useRestoreTests(connId);
  const t = lastTest(query.data?.items, { volid, vmid });
  if (!query.data) return null;
  if (!t) return none ? <span className="text-muted">{tr("Restauration jamais testée depuis Kaji.")}</span> : null;
  const v = verdict(t);
  return <span className={toneClass[v.tone]} title={v.long}>{tr("Essai du {date} : {result}", { date: shortDate(t.created_at), result: v.short })}</span>;
}
