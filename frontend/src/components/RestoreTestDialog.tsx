/** Lancer ou planifier un test de restauration (#637) : choix, contrôles faits par le serveur (`dry_run`), puis confirmation explicite. Rien n'est écrit avant. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Guest, type NodeInfo, type StorageInfo } from "../lib/api";
import { bytes } from "../lib/format";
import { locale, tr } from "../lib/i18n";
import { testsKey, withWhat } from "../lib/restoreTests";
import type { RestoreTestPlan, TestReason } from "../lib/types/essais";
import { useWitness } from "../lib/useWitness";
import { Modal } from "./Modal";
import { useToast } from "./Toast";
import { Field, Notice } from "./ui";

export const WEEK = [() => tr("lun"), () => tr("mar"), () => tr("mer"), () => tr("jeu"), () => tr("ven"), () => tr("sam"), () => tr("dim")];
const KIND: Record<string, () => string> = { personal: () => tr("ton jeton personnel"), shared: () => tr("jeton partagé de la connexion"), service: () => tr("jeton de service") };
const Lines = ({ items }: { items: TestReason[] }) => <ul className="list-disc space-y-0.5 pl-4">{items.map((r) => <li key={r.reason + r.what} className="break-words">{withWhat(r.reason, r.what)}</li>)}</ul>;

function Plan({ plan, schedule }: { plan: RestoreTestPlan; schedule: boolean }) {
  const size = (n: number | null) => (n === null ? "–" : bytes(n));
  return (
    <div className="space-y-3 text-sm">
      {plan.blocked
        ? <Notice kind={schedule && plan.can_schedule ? "warn" : "error"}><p className="font-medium">{schedule && plan.can_schedule ? tr("Aujourd'hui, l'essai ne partirait pas (tout sera revérifié à l'heure dite) :") : tr("Essai impossible :")}</p><Lines items={plan.reasons} /></Notice>
        : <Notice kind="ok">{tr("Contrôles réussis.")}</Notice>}
      {plan.missing.length > 0 && (
        <Notice kind="error"><p className="font-medium">{tr("Droits à donner dans Proxmox à {who} (Kaji n'en ajoute aucun) :", { who: plan.identity ?? "–" })}</p>
          <ul className="space-y-0.5">{plan.missing.map((m) => <li key={m.path} className="break-words"><code>{m.path}</code> : {m.privileges.join(", ")}</li>)}</ul>
          {plan.identity_kind === "service" && <p>{tr("Le jeton de service est limité exprès : Kaji refuse de lui donner ces droits. Avec lui, seuls les essais lancés à la main sont possibles.")}</p>}
        </Notice>)}
      {plan.warnings.length > 0 && <Notice kind="warn"><Lines items={plan.warnings} /></Notice>}
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs [&_dd]:min-w-0 [&_dd]:break-words [&_dt]:text-muted">
        {plan.backup && <><dt>{tr("Sauvegarde")}</dt><dd>{new Date(plan.backup.ctime * 1000).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" })} · {plan.backup.storage} · {size(plan.backup.size)}</dd></>}
        {plan.vmid !== null && <><dt>{tr("Copie temporaire")}</dt><dd>#{plan.vmid} · {plan.node}</dd></>}
        {plan.disk_bytes !== null && <><dt>{tr("Place")}</dt><dd>{tr("{need} nécessaires, {free} libres sur {storage}", { need: size(plan.disk_bytes), free: size(plan.free_bytes), storage: plan.storage })}</dd></>}
        {plan.memory_bytes !== null && <><dt>{tr("Mémoire")}</dt><dd>{tr("{need} nécessaires, {free} disponibles", { need: size(plan.memory_bytes), free: size(plan.free_memory) })}</dd></>}
        {plan.removed.length > 0 && <><dt>{tr("Retiré de la copie")}</dt><dd>{plan.removed.join(", ")}</dd></>}
        {plan.identity && <><dt>{tr("Identité Proxmox")}</dt><dd><code>{plan.identity}</code>{plan.identity_kind && KIND[plan.identity_kind] ? ` · ${KIND[plan.identity_kind]()}` : ""}</dd></>}
      </dl>
    </div>
  );
}

export function RestoreTestDialog({ connId, guests, nodes, schedule = false, preset, onClose }: {
  connId: number; guests: Guest[]; nodes: NodeInfo[]; schedule?: boolean; preset?: { vmid: number; node?: string; volid?: string; date?: string | null }; onClose: () => void;
}) {
  const qc = useQueryClient(), toast = useToast(), witness = useWitness(connId);
  const vms = guests.filter((g) => g.type === "qemu" && !g.template);
  const hosts = nodes.filter((n) => n.status === "online" && !witness.has(n.node));
  const [vmid, setVmid] = useState(preset ? String(preset.vmid) : ""), [node, setNode] = useState(preset?.node ?? ""), [storage, setStorage] = useState(""), [hold, setHold] = useState("120");
  const [days, setDays] = useState<number[]>([6]), [time, setTime] = useState("04:00"), [tz, setTz] = useState("Europe/Paris");
  const [plan, setPlan] = useState<RestoreTestPlan | null>(null), [agreed, setAgreed] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  const host = hosts.some((n) => n.node === node) ? node : hosts[0]?.node ?? "";
  const stores = useQuery({ queryKey: ["storages", connId, host, "images"], enabled: !!host, retry: false, staleTime: 30_000,
    queryFn: () => api<StorageInfo[]>(`/api/connections/${connId}/nodes/${encodeURIComponent(host)}/storages?content=images`) });
  const change = <T,>(set: (v: T) => void) => (v: T) => { set(v); setPlan(null); setAgreed(false); setError(null); };        // tout changement impose de revérifier
  const seconds = Number(hold);
  const filled = !!vmid && !!host && !!storage && Number.isInteger(seconds) && seconds >= 30 && seconds <= 1800 && (!schedule || (days.length > 0 && /^([01][0-9]|2[0-3]):[0-5][0-9]$/.test(time) && !!tz));
  const ready = !!plan && (schedule ? plan.can_schedule : !plan.blocked);
  const url = `/api/connections/${connId}/restore-tests${schedule ? "/schedules" : ""}`;
  const body = { vmid: Number(vmid), node: host, storage, hold_seconds: seconds, ...(schedule ? { days, time, timezone: tz } : preset?.volid ? { volid: preset.volid } : {}) };

  const submit = async () => {
    setBusy(true); setError(null);
    try {
      if (!ready) { setPlan(await api<RestoreTestPlan>(url, { method: "POST", body: { ...body, dry_run: true } })); return; }
      await api(url, { method: "POST", body: { ...body, confirm: true } });
      toast("ok", schedule ? tr("Test de restauration planifié") : tr("Test de restauration lancé"));
      await qc.invalidateQueries({ queryKey: testsKey(connId) });
      onClose();
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };

  return (
    <Modal title={schedule ? tr("Planifier un test de restauration") : tr("Tester une sauvegarde")} onClose={onClose} busy={busy} error={error} wide
      subtitle={tr("Kaji restaure la sauvegarde dans une copie temporaire sans réseau, la démarre, vérifie qu'elle tient, puis la supprime.")}
      canSubmit={filled && (!ready || agreed)} submitLabel={!ready ? tr("Vérifier") : schedule ? tr("Planifier") : tr("Lancer l'essai")} onSubmit={submit}>
      <div className="grid gap-4 sm:grid-cols-2">
        <label className="block space-y-1.5 sm:col-span-2"><span className="text-sm text-muted">{tr("Machine (VM seulement)")}</span>
          <select className="field" value={vmid} disabled={!!preset} onChange={(e) => change(setVmid)(e.target.value)}>
            <option value="">{tr("Choisir…")}</option>
            {preset && !vms.some((g) => g.vmid === preset.vmid) && <option value={preset.vmid}>#{preset.vmid} · {tr("Machine absente")}</option>}
            {vms.map((g) => <option key={g.vmid} value={g.vmid}>#{g.vmid} · {g.name ?? "VM"}</option>)}
          </select>
          <span className="block text-xs text-muted">{preset?.volid ? tr("Sauvegarde du {date}", { date: preset.date ? new Date(preset.date).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" }) : "–" }) : tr("Sa dernière sauvegarde sera utilisée.")}</span></label>
        <label className="block space-y-1.5"><span className="text-sm text-muted">{tr("Nœud")}</span>
          <select className="field" value={host} onChange={(e) => { change(setNode)(e.target.value); setStorage(""); }}>{hosts.map((n) => <option key={n.node} value={n.node}>{n.node}</option>)}</select></label>
        <label className="block space-y-1.5"><span className="text-sm text-muted">{tr("Stockage de destination des disques")}</span>
          <select className="field" value={storage} onChange={(e) => change(setStorage)(e.target.value)}>
            <option value="">{tr("Choisir un stockage…")}</option>
            {stores.data?.map((s) => <option key={s.storage} value={s.storage} disabled={!s.active}>{s.storage}{s.avail ? ` · ${bytes(s.avail)}` : ""}</option>)}
          </select></label>
        <Field label={tr("Durée en marche à tenir (secondes)")} type="number" min={30} max={1800} value={hold} onChange={(e) => change(setHold)(e.target.value)} hint={tr("De 30 à 1800.")} />
        {schedule && <>
          <Field label={tr("Heure (HH:MM)")} value={time} onChange={(e) => change(setTime)(e.target.value.trim())} autoComplete="off" hint={tr("Évite l'heure des sauvegardes.")} />
          <fieldset className="flex flex-wrap gap-x-3 gap-y-2 text-sm sm:col-span-2" aria-label={tr("Jours")}>
            {WEEK.map((d, i) => <label key={i} className="flex min-h-8 items-center gap-1.5"><input type="checkbox" className="size-4 accent-[var(--accent)]" checked={days.includes(i)} onChange={(e) => change(setDays)(e.target.checked ? [...days, i].sort() : days.filter((x) => x !== i))} />{d()}</label>)}
          </fieldset>
          <Field label={tr("Fuseau horaire")} value={tz} onChange={(e) => change(setTz)(e.target.value.trim())} autoComplete="off" />
        </>}
      </div>
      {plan && <Plan plan={plan} schedule={schedule} />}
      {ready && (
        <label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-0.5 size-4 accent-[var(--accent)]" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
          <span>{schedule
            ? tr("J'ai compris : à chaque passage, une copie de la machine sera créée, démarrée sans réseau puis supprimée. La machine d'origine n'est pas touchée.")
            : tr("J'ai compris : une copie de la machine va être créée, démarrée sans réseau puis supprimée. La machine d'origine n'est pas touchée.")}</span></label>)}
    </Modal>
  );
}
