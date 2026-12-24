import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { CapacityStorage } from "../components/CapacityStorage";
import { Gauge } from "../components/Gauge";
import { OciPullDialog } from "../components/OciPullDialog";
import { TemplateCatalogDialog } from "../components/TemplateCatalogDialog";
import { UploadDialog, UrlDownloadDialog } from "../components/FileTransferDialogs";
import { BACKUP_FILE, DeleteFileDialog, PruneDialog, isFileKind } from "../components/VolumeDialogs";
import { AddStorageDialog, DeleteStorageDialog, EditStorageDialog } from "../components/StorageConfigDialogs";
import { Button, Notice } from "../components/ui";
import { api, type Connection } from "../lib/api";
import { bytes, pct } from "../lib/format";
import type { StorageRow, StorageVolume } from "../lib/types/stockage";
import type { StorageConfig } from "../lib/types/stockage-config";

import { tr, locale } from "../lib/i18n";
const CONN_KEY = "kaji-connection";   // même clé que le tableau de bord : le cluster choisi est partagé
const readConn = () => { try { return Number(localStorage.getItem(CONN_KEY)) || null; } catch { return null; } };

const CONTENT_LABEL: Record<string, string> = {
  get images() { return tr("Disques de VM"); }, get rootdir() { return tr("Disques de conteneur"); }, iso: "ISO", get vztmpl() { return tr("Modèles"); }, get backup() { return tr("Sauvegardes"); }, get snippets() { return tr("Snippets"); },
};
const label = (c: string | null) => (c ? CONTENT_LABEL[c] ?? c : "–");
const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" }) : "–");

/** Une carte par stockage. Un stockage partagé n'en fait qu'une ; deux stockages locaux de même nom sur deux nœuds en font deux. */
type Card = { key: string; row: StorageRow; where: string };

function toCards(rows: StorageRow[]): Card[] {
  const out = new Map<string, Card>();
  for (const r of rows) {
    const key = r.shared ? r.storage : `${r.storage}@${r.node ?? ""}`;
    const seen = out.get(key);
    if (!seen) out.set(key, { key, row: r, where: r.shared ? r.nodes.join(", ") : r.node ?? "–" });
    else if (!seen.row.active && r.active) seen.row = r;     // partagé : on lit le contenu depuis une entrée active
  }
  return [...out.values()];
}

const Skeleton = ({ n, h }: { n: number; h: string }) => <>{Array.from({ length: n }, (_, i) => <div key={i} className={`panel animate-pulse ${h}`} />)}</>;

function Space({ row }: { row: StorageRow }) {
  const known = row.used != null && row.total != null && row.total > 0;
  return known
    ? <>
        <Gauge label={tr("Espace utilisé")} value={pct(row.used, row.total)} detail={`${bytes(row.used)} / ${bytes(row.total)}`} />
        <p className="text-xs text-muted">{tr("Libre : {p}", { p: bytes(row.free) })}</p>
      </>
    : <p className="text-xs text-muted">{tr("Espace : information indisponible")}</p>;
}

function StorageCard({ card, onOpen }: { card: Card; onOpen: () => void }) {
  const r = card.row;
  return (
    <button type="button" onClick={onOpen} disabled={!r.active} aria-haspopup="dialog"
      title={r.active ? tr("Ouvrir le contenu") : tr("Stockage inactif : contenu indisponible")}
      className="panel card-hover block w-full space-y-4 p-5 text-left disabled:cursor-not-allowed disabled:opacity-60">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="truncate font-semibold">{r.storage}</h3>
          <p className="truncate text-xs text-muted">{r.type ?? "type inconnu"} · {r.shared ? tr("partagé") : "local"} · {card.where}</p>
        </div>
        <span className={`flex shrink-0 items-center gap-1.5 text-xs ${r.active ? "text-ok" : "text-danger"}`}>
          <span className={`size-2 rounded-full ${r.active ? "bg-ok" : "bg-danger"}`} />{r.active ? tr("Actif") : tr("Inactif")}
        </span>
      </div>
      <Space row={r} />
      <div className="flex flex-wrap gap-1.5">
        {r.contents.length === 0 && <span className="text-xs text-muted">{tr("Aucun contenu déclaré")}</span>}
        {r.contents.map((c) => <span key={c} className="rounded-full border border-line bg-surface2 px-2 py-0.5 text-xs text-muted">{label(c)}</span>)}
      </div>
    </button>
  );
}

/** Tiroir latéral (comme le panneau « Matériel ») : le contenu du stockage s'ouvre par-dessus la page, qui ne bouge pas. */
function StorageDrawer({ connId, card, config, onClose, onEdit, onDelete }: { connId: number; card: Card; config: StorageConfig | null; onClose: () => void; onEdit: () => void; onDelete: () => void }) {
  const { node, storage } = card.row;
  const fileKinds = card.row.contents.filter((c): c is "iso" | "vztmpl" => c === "iso" || c === "vztmpl");
  const [transfer, setTransfer] = useState<"upload" | "url" | "prune" | "catalog" | "oci" | null>(null);
  const [toDelete, setToDelete] = useState<StorageVolume | null>(null);
  const [actionErr, setActionErr] = useState<string | null>(null);
  const qc = useQueryClient();
  const hasBackups = card.row.contents.includes("backup") && card.row.type !== "pbs";      // l'élagage d'un PBS se règle sur le PBS
  const toggleProtect = async (v: StorageVolume) => {
    if (!node) return;
    setActionErr(null);
    try {
      await api(`/api/connections/${connId}/nodes/${encodeURIComponent(node)}/storage/${encodeURIComponent(storage)}/backups/${encodeURIComponent(v.name)}/protect`, { method: "PUT", body: { protected: !v.protected } });
      qc.invalidateQueries({ queryKey: ["storage-content", connId, node, storage] });
    } catch (e) { setActionErr((e as Error).message); }
  };
  const vols = useQuery({
    queryKey: ["storage-content", connId, node, storage],
    queryFn: () => api<StorageVolume[]>(`/api/connections/${connId}/nodes/${encodeURIComponent(node ?? "")}/storage/${encodeURIComponent(storage)}/content`),
    enabled: !!node, staleTime: 15_000,
  });
  const [kind, setKind] = useState("all"), [q, setQ] = useState("");
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const data = vols.data ?? [];
  const kinds = useMemo(() => {
    const n = new Map<string, number>();
    for (const v of data) n.set(v.content ?? "", (n.get(v.content ?? "") ?? 0) + 1);
    return [...n.entries()];
  }, [data]);
  const shown = data.filter((v) => (kind === "all" || (v.content ?? "") === kind)
    && (!q || `${v.name} ${v.vmid ?? ""} ${v.notes ?? ""}`.toLowerCase().includes(q.toLowerCase())));
  const chip = (active: boolean) => `rounded-full border px-3 py-1 text-xs transition ${active ? "border-accent bg-accent text-accentfg" : "border-line bg-surface2 text-muted hover:text-fg"}`;

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/50" onClick={onClose}>
      <aside role="dialog" aria-modal="true" aria-label={tr("Contenu de {storage}", { storage })} onClick={(e) => e.stopPropagation()}
        className="panel rise h-full w-[min(56rem,100vw)] space-y-5 overflow-y-auto !rounded-none !rounded-l-2xl p-6">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 className="truncate text-lg font-semibold">{storage}</h2>
            <p className="truncate text-sm text-muted">{card.row.type ?? "type inconnu"} · {card.row.shared ? tr("partagé") : "local"} · {card.where}</p>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {config?.managed && <Button variant="ghost" onClick={onEdit} className="!px-3 !py-1">{tr("Modifier")}</Button>}
            {config && <Button variant="danger" onClick={onDelete} className="!px-3 !py-1">{tr("Retirer")}</Button>}
            <Button variant="ghost" onClick={onClose} aria-label={tr("Fermer")} className="!px-3 !py-1" autoFocus>✕</Button>
          </div>
        </div>
        {config && !config.managed && <p className="text-xs text-muted">{tr("Type « {type} » : Kaji ne le modifie pas encore, il peut seulement le retirer.", { type: config.type })}</p>}

        <div className="max-w-sm space-y-2"><Space row={card.row} /></div>

        {(fileKinds.length > 0 || hasBackups) && node && (
          <div className="flex flex-wrap gap-2">
            {fileKinds.length > 0 && <Button variant="ghost" onClick={() => setTransfer("upload")} className="!px-3 !py-1.5">{tr("Téléverser un fichier")}</Button>}
            {fileKinds.length > 0 && <Button variant="ghost" onClick={() => setTransfer("url")} className="!px-3 !py-1.5">{tr("Télécharger depuis une URL")}</Button>}
            {fileKinds.includes("vztmpl") && <Button variant="ghost" onClick={() => setTransfer("catalog")} className="!px-3 !py-1.5">{tr("Télécharger un modèle de conteneur")}</Button>}
            {fileKinds.includes("vztmpl") && <Button variant="ghost" onClick={() => setTransfer("oci")} className="!px-3 !py-1.5">{tr("Télécharger une image OCI…")}</Button>}
            {hasBackups && <Button variant="danger" onClick={() => setTransfer("prune")} className="!px-3 !py-1.5">{tr("Élaguer les sauvegardes…")}</Button>}
          </div>
        )}
        {transfer === "upload" && node && <UploadDialog connId={connId} node={node} storage={storage} kinds={fileKinds} onClose={() => setTransfer(null)} />}
        {transfer === "catalog" && node && <TemplateCatalogDialog connId={connId} node={node} storage={storage} onClose={() => setTransfer(null)} />}
        {transfer === "oci" && node && <OciPullDialog connId={connId} node={node} storage={storage} onClose={() => setTransfer(null)} />}
        {transfer === "prune" && node && <PruneDialog connId={connId} node={node} storage={storage} onClose={() => setTransfer(null)} />}
        {toDelete && node && isFileKind(toDelete.content) && <DeleteFileDialog connId={connId} node={node} storage={storage} kind={toDelete.content} name={toDelete.name} onClose={() => setToDelete(null)} />}
        {actionErr && <Notice kind="error">{actionErr}</Notice>}
        {transfer === "url" && node && <UrlDownloadDialog connId={connId} node={node} storage={storage} kinds={fileKinds} onClose={() => setTransfer(null)} />}

        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 className="font-semibold">{tr("Contenu")}{" "}<span className="text-sm font-normal text-muted">({shown.length})</span></h3>
          <input className="field !w-auto min-w-52 !py-1.5 text-sm" placeholder={tr("Rechercher…")} aria-label={tr("Rechercher un volume")} value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        {kinds.length > 1 && (
          <div className="flex flex-wrap gap-2" role="group" aria-label={tr("Filtrer par type")}>
            <button type="button" className={chip(kind === "all")} aria-pressed={kind === "all"} onClick={() => setKind("all")}>{tr("Tous ({length})", { length: data.length })}</button>
            {kinds.map(([k, n]) => (
              <button key={k} type="button" className={chip(kind === k)} aria-pressed={kind === k} onClick={() => setKind(k)}>{label(k || null)} ({n})</button>
            ))}
          </div>
        )}
        {vols.isLoading ? <div className="space-y-2"><Skeleton n={4} h="h-10" /></div>
          : vols.error ? <Notice kind="error">{(vols.error as Error).message} — <button className="underline" onClick={() => vols.refetch()}>{tr("réessayer")}</button></Notice>
          : shown.length === 0 ? <div className="rounded-xl border border-line bg-surface2 p-6 text-muted">{data.length === 0 ? tr("Ce stockage ne contient aucun volume.") : tr("Aucun volume ne correspond aux filtres.")}</div>
          : (
            <div className="overflow-x-auto rounded-xl border border-line">
              <table className="w-full min-w-[44rem] text-sm">
                <thead>
                  <tr className="border-b border-line text-left text-xs text-muted">
                    <th scope="col" className="px-4 py-2 font-normal">{tr("Nom")}</th><th scope="col" className="px-4 py-2 font-normal">{tr("Type")}</th>
                    <th scope="col" className="px-4 py-2 font-normal">{tr("Format")}</th><th scope="col" className="px-4 py-2 text-right font-normal">{tr("Taille")}</th>
                    <th scope="col" className="px-4 py-2 font-normal">{tr("Date")}</th><th scope="col" className="px-4 py-2 font-normal">{tr("Machine")}</th><th scope="col" className="px-4 py-2 font-normal"><span className="sr-only">{tr("Actions")}</span></th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((v) => (
                    <tr key={v.volid} className="border-b border-line/60 last:border-0">
                      <td className="max-w-xs px-4 py-2">
                        <span className="block truncate" title={v.volid}>{v.name}</span>
                        {(v.notes || v.protected || v.verification || v.encrypted) && (
                          <span className="block truncate text-xs text-muted">
                            {[v.protected ? tr("Protégé") : null, v.encrypted ? tr("Chiffrée") : null,
                              v.verification === "ok" ? tr("Vérifiée") : v.verification === "failed" ? tr("Vérification échouée") : v.verification === "none" ? tr("Non vérifiée") : null,
                              v.notes].filter(Boolean).join(" · ")}
                          </span>)}
                      </td>
                      <td className="whitespace-nowrap px-4 py-2 text-muted">{label(v.content)}</td>
                      <td className="whitespace-nowrap px-4 py-2 text-muted">{v.format ?? "–"}</td>
                      <td className="whitespace-nowrap px-4 py-2 text-right tabular-nums">{bytes(v.size)}</td>
                      <td className="whitespace-nowrap px-4 py-2 text-muted">{when(v.date)}</td>
                      <td className="px-4 py-2 tabular-nums text-muted">{v.vmid ?? "–"}</td>
                      <td className="whitespace-nowrap px-4 py-2 text-right">
                        {v.content === "backup" && BACKUP_FILE.test(v.name) && node && (
                          <button type="button" className="text-xs text-muted underline hover:text-fg" onClick={() => toggleProtect(v)}>{v.protected ? tr("Retirer la protection") : tr("Protéger")}</button>)}
                        {isFileKind(v.content) && node && (
                          <button type="button" className="text-xs text-danger underline" onClick={() => setToDelete(v)}>{tr("Supprimer")}</button>)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
      </aside>
    </div>
  );
}

export function Stockage({ onGoConnections }: { onGoConnections: () => void }) {
  const conns = useQuery({ queryKey: ["connections"], queryFn: () => api<Connection[]>("/api/connections") });
  const [connId, setConnId] = useState<number | null>(readConn);
  const list = conns.data;
  const active = list?.find((c) => c.id === connId) ?? list?.[0] ?? null;
  const id = active?.id ?? null;
  useEffect(() => { try { if (id) localStorage.setItem(CONN_KEY, String(id)); } catch { /* ignoré */ } }, [id]);

  const rows = useQuery({
    queryKey: ["storages", id], queryFn: () => api<StorageRow[]>(`/api/connections/${id}/storages`),
    enabled: id !== null, staleTime: 15_000,
  });
  const cards = useMemo(() => toCards(rows.data ?? []), [rows.data]);
  const [opened, setOpened] = useState<string | null>(null);
  useEffect(() => { setOpened(null); }, [id]);
  const current = cards.find((c) => c.key === opened) ?? null;
  const configs = useQuery({
    queryKey: ["storage-config", id], queryFn: () => api<StorageConfig[]>(`/api/connections/${id}/storage-config`),
    enabled: id !== null, staleTime: 15_000,
  });
  const [dialog, setDialog] = useState<"add" | "edit" | "delete" | null>(null);
  const currentConfig = configs.data?.find((c) => c.storage === current?.row.storage) ?? null;

  if (conns.isLoading) return <div className="mx-auto grid max-w-6xl gap-4 sm:grid-cols-2 lg:grid-cols-3"><Skeleton n={3} h="h-44" /></div>;
  if (!active) return (
    <div className="mx-auto grid max-w-3xl place-items-center py-24 text-center">
      <div className="panel space-y-4 p-10">
        <h1 className="text-2xl font-semibold tracking-tight">{tr("Aucun cluster connecté")}</h1>
        <p className="text-muted">{tr("Ajoute ton cluster Proxmox pour voir ses stockages.")}</p>
        <Button onClick={onGoConnections}>{tr("Ajouter un cluster")}</Button>
      </div>
    </div>
  );

  return (
    <div className="mx-auto max-w-6xl space-y-8">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">{tr("Stockage")}</h1>
          <p className="text-muted">{active.name} · {active.host}</p>
        </div>
        <div className="flex items-center gap-3">
          {(list?.length ?? 0) > 1 && (
            <select aria-label={tr("Cluster")} className="field !w-auto !py-1.5 text-sm" value={id ?? ""} onChange={(e) => setConnId(Number(e.target.value))}>
              {list!.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          )}
          <Button onClick={() => setDialog("add")} className="!px-3 !py-1.5">{tr("+ Ajouter un stockage")}</Button>
          <Button variant="ghost" onClick={() => rows.refetch()} disabled={rows.isFetching} className="!px-3 !py-1.5">
            <span className={rows.isFetching ? "inline-block animate-spin" : ""}>↻</span>{" "}{tr("Actualiser")}</Button>
        </div>
      </header>

      {rows.error && <Notice kind="error">{(rows.error as Error).message} — <button className="underline" onClick={() => rows.refetch()}>{tr("réessayer")}</button></Notice>}

      <section className="space-y-3" aria-label={tr("Stockages")}>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {rows.isLoading ? <Skeleton n={3} h="h-44" /> : cards.map((c) => <StorageCard key={c.key} card={c} onOpen={() => setOpened(c.key)} />)}
          {!rows.isLoading && !rows.error && cards.length === 0 && <div className="panel p-6 text-muted sm:col-span-2 lg:col-span-3">{tr("Aucun stockage trouvé sur ce cluster.")}</div>}
        </div>
        {cards.length > 0 && <p className="text-sm text-muted">{tr("Clique sur un stockage pour ouvrir son contenu.")}</p>}
      </section>

      {id && <CapacityStorage connId={id} />}

      {current && id && <StorageDrawer connId={id} card={current} config={currentConfig} onClose={() => setOpened(null)}
        onEdit={() => setDialog("edit")} onDelete={() => setDialog("delete")} />}
      {id && dialog === "add" && <AddStorageDialog connId={id} onClose={() => setDialog(null)} />}
      {id && dialog === "edit" && currentConfig && <EditStorageDialog connId={id} cfg={currentConfig} onClose={() => setDialog(null)} />}
      {id && dialog === "delete" && current && <DeleteStorageDialog connId={id} storage={current.row.storage}
        onClose={() => { setDialog(null); setOpened(null); }} />}
    </div>
  );
}
