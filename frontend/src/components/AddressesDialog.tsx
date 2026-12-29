import { useEffect, useState } from "react";
import { api, type ProbeResult } from "../lib/api";
import type { AddressCheck, AddressProblem, Addresses, AddressSuggestion, Spare } from "../lib/types/adresses";
import { Modal } from "./Modal";
import { Button, Field, Notice } from "./ui";

import { tr } from "../lib/i18n";
const at = (host: string, port: number) => (host.includes(":") ? `[${host}]:${port}` : `${host}:${port}`);

function Badges({ current, problem }: { current: boolean; problem: AddressProblem }) {
  return <span className="flex flex-wrap gap-1.5">
    {current && <span className="rounded-full border border-ok/40 bg-ok/10 px-2 py-0.5 text-xs text-ok">{tr("Utilisée en ce moment")}</span>}
    {problem === "unreachable" && <span className="rounded-full border border-warn/40 bg-warn/10 px-2 py-0.5 text-xs text-warn">{tr("Injoignable au dernier essai")}</span>}
    {problem === "certificate" && <span className="rounded-full border border-danger/40 bg-danger/10 px-2 py-0.5 text-xs text-danger">{tr("Certificat refusé")}</span>}
  </span>;
}

function Result({ r }: { r?: ProbeResult }) {
  if (!r) return null;
  return r.ok ? <Notice kind="ok">{tr("Connexion réussie : Proxmox VE {version}", { version: r.version })}</Notice> : <Notice kind="error">{r.error ?? tr("Échec")}</Notice>;
}

/**
 * Adresses de secours d'une connexion : les autres nœuds du cluster vers lesquels Kaji bascule seul quand l'adresse principale ne répond plus.
 * Une adresse s'ajoute en deux temps (vérifier, puis confirmer) et seulement si le serveur reconnaît son certificat comme celui d'un nœud (`docs/api/adresses-de-secours.md`).
 */
export function AddressesDialog({ connId, name, port: defaultPort, onClose }: { connId: number; name: string; port: number; onClose: () => void }) {
  const base = `/api/connections/${connId}/addresses`;
  const [data, setData] = useState<Addresses | null>(null);
  const [host, setHost] = useState(""), [port, setPort] = useState(defaultPort);
  const [seen, setSeen] = useState<(AddressCheck & { host: string; port: number }) | null>(null);
  const [suggested, setSuggested] = useState<AddressSuggestion[] | null>(null);
  const [probes, setProbes] = useState<Record<string, ProbeResult>>({});
  const [confirmDel, setConfirmDel] = useState<number | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);

  const run = async (f: () => Promise<void>) => {
    setBusy(true); setError(null);
    try { await f(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  const load = () => api<Addresses>(base).then(setData);
  useEffect(() => { load().catch((e) => setError((e as Error).message)); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  const check = (h: string, p: number) => run(async () => {
    setSeen(null); setHost(h); setPort(p);
    setSeen({ ...(await api<AddressCheck>(`${base}/check`, { method: "POST", body: { host: h, port: p } })), host: h, port: p });
  });
  const add = () => run(async () => {
    if (!seen?.node || !seen.fingerprint) return;
    setData(await api<Addresses>(base, { method: "POST", body: { host: seen.host, port: seen.port, fingerprint: seen.fingerprint, confirm: true } }));
    setSeen(null); setHost(""); setSuggested((s) => s?.filter((x) => x.host !== seen.host) ?? null);
  });
  const suggest = () => run(async () => setSuggested(await api<AddressSuggestion[]>(`${base}/suggestions`)));
  const test = (key: string, path: string) => run(async () => {
    const r = await api<ProbeResult>(path, { method: "POST" });
    setProbes((p) => ({ ...p, [key]: r }));
    await load();
  });
  const remove = (a: Spare) => run(async () => { setData(await api<Addresses>(`${base}/${a.id}?confirm=true`, { method: "DELETE" })); setConfirmDel(null); });

  return (
    <Modal title={tr("Adresses de secours de {name}", { name })} subtitle={tr("Si l'adresse principale ne répond plus, Kaji passe seul à une adresse de secours, puis revient quand elle répond.")}
      onClose={onClose} onSubmit={add} submitLabel={tr("Ajouter cette adresse")} busy={busy} error={error} canSubmit={!!seen?.node} wide>
      {!data && !error && <p className="text-sm text-muted">{tr("Chargement…")}</p>}
      {data && <ul className="space-y-2">
        <li className="space-y-2 rounded-xl border border-line bg-surface2 p-3 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2"><span className="min-w-0 break-all font-medium">{at(data.primary.host, data.primary.port)}</span><Badges {...data.primary} /></div>
          <div className="flex flex-wrap items-center justify-between gap-2"><span className="text-muted">{tr("Adresse principale")}</span>
            <Button type="button" variant="ghost" disabled={busy} onClick={() => test("main", `/api/connections/${connId}/test`)}>{tr("Tester")}</Button></div>
          <Result r={probes.main} />
        </li>
        {data.addresses.map((a) => (
          <li key={a.id} className="space-y-2 rounded-xl border border-line bg-surface2 p-3 text-sm">
            <div className="flex flex-wrap items-center justify-between gap-2"><span className="min-w-0 break-all font-medium">{at(a.host, a.port)}</span><Badges {...a} /></div>
            <p className="text-muted">{tr("Nœud {node}", { node: a.node })}{" · "}<span className="break-all font-mono text-xs">{a.fingerprint}</span></p>
            <div className="flex flex-wrap justify-end gap-2">
              <Button type="button" variant="ghost" disabled={busy} onClick={() => test(String(a.id), `${base}/${a.id}/test`)}>{tr("Tester")}</Button>
              {confirmDel === a.id
                ? <><Button type="button" variant="danger" disabled={busy} onClick={() => remove(a)}>{tr("Confirmer le retrait")}</Button><Button type="button" variant="ghost" onClick={() => setConfirmDel(null)}>{tr("Annuler")}</Button></>
                : <Button type="button" variant="danger" onClick={() => setConfirmDel(a.id)}>{tr("Retirer")}</Button>}
            </div>
            <Result r={probes[String(a.id)]} />
          </li>
        ))}
      </ul>}
      {data && data.addresses.length < data.max && <fieldset className="space-y-3">
        <legend className="mb-2 text-sm font-medium">{tr("Ajouter une adresse")}</legend>
        <div className="grid gap-3 sm:grid-cols-[1fr_7rem]">
          <Field label={tr("Hôte")} value={host} onChange={(e) => { setHost(e.target.value); setSeen(null); }} hint={tr("IP ou nom d'hôte, sans https://")} />
          <Field label={tr("Port")} type="number" min={1} max={65535} value={port} onChange={(e) => { setPort(Number(e.target.value)); setSeen(null); }} />
        </div>
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="ghost" disabled={busy || !host.trim()} onClick={() => check(host.trim(), port)}>{tr("Vérifier l'adresse")}</Button>
          <Button type="button" variant="ghost" disabled={busy} onClick={suggest}>{tr("Proposer les adresses des nœuds")}</Button>
        </div>
        {suggested?.length === 0 && <p className="text-sm text-muted">{tr("Aucune autre adresse de nœud à proposer.")}</p>}
        {!!suggested?.length && <ul className="flex flex-wrap gap-2">
          {suggested.map((s) => <li key={s.host}><Button type="button" variant="ghost" disabled={busy} onClick={() => check(s.host, s.port)}>{s.node}{" · "}{s.host}</Button></li>)}
        </ul>}
      </fieldset>}
      {seen && !seen.reachable && <Notice kind="error">{tr("Adresse injoignable : impossible de lire son certificat.")}</Notice>}
      {seen?.reachable && !seen.node && <Notice kind="error">{tr("Ce certificat n'est celui d'aucun nœud de ce cluster : adresse refusée.")}</Notice>}
      {seen?.node && <Notice kind="ok">
        {tr("{address} présente le certificat du nœud {node}. En l'ajoutant, tu autorises Kaji à lui envoyer le jeton de la connexion.", { address: at(seen.host, seen.port), node: seen.node })}
        <code className="mt-1 block break-all font-mono text-xs">{seen.fingerprint}</code>
      </Notice>}
    </Modal>
  );
}
