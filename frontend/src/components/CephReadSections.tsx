import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import type { Ceph, CephConfig, CephLog } from "../lib/types/ceph";
import { Button, Notice } from "./ui";

const LINES = 200;

/** Configuration et journal de Ceph, en lecture seule, lus seulement quand on les ouvre. Les secrets sont masqués par le serveur. */
export function CephReadSections({ connId }: { connId: number }) {
  return <>
    <Lazy<CephConfig> connId={connId} title={tr("Configuration")} path="config" view={(d) => <Config d={d} />} />
    <Lazy<CephLog> connId={connId} title={tr("Journal de Ceph")} path={`log?limit=${LINES}`} view={(d) => <Log d={d} />} />
  </>;
}

/** Ouvert sur la fin : les lignes récentes sont en bas. */
function Log({ d }: { d: CephLog }) {
  const box = useRef<HTMLPreElement>(null);
  useEffect(() => { if (box.current) box.current.scrollTop = box.current.scrollHeight; }, [d]);
  return <pre ref={box} className="max-h-96 overflow-auto whitespace-pre-wrap break-all rounded-xl border border-line bg-surface2 p-3 text-xs" tabIndex={0}>
    {d.lines.map((l) => l.text).join("\n") || tr("Journal vide.")}</pre>;
}

function Lazy<T>({ connId, title, path, view }: { connId: number; title: string; path: string; view: (d: T) => React.ReactNode }) {
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: ["ceph", connId, path], enabled: open, staleTime: 15_000, retry: false,
    queryFn: () => api<Ceph<T>>(`/api/connections/${connId}/ceph/${path}`) });
  return (
    <section className="space-y-3" aria-label={title}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-lg font-semibold">{title}</h2>
        <div className="flex gap-2">
          {open && <Button variant="ghost" className="!px-3 !py-1.5" disabled={q.isFetching} onClick={() => q.refetch()}>{tr("Actualiser")}</Button>}
          <Button variant="ghost" className="!px-3 !py-1.5" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? tr("Masquer") : tr("Afficher")}</Button>
        </div>
      </div>
      {open && (q.isLoading ? <div className="panel h-24 animate-pulse" />
        : q.error ? <Notice kind="error">{(q.error as Error).message}</Notice>
        : q.data?.installed ? view(q.data) : null)}
    </section>
  );
}

function Config({ d }: { d: CephConfig }) {
  return <>
    <pre className="max-h-96 overflow-auto rounded-xl border border-line bg-surface2 p-3 text-xs" tabIndex={0} aria-label={tr("Fichier ceph.conf")}>{d.conf.text || tr("(aucune sortie)")}</pre>
    {d.conf.truncated && <p className="text-xs text-muted">{tr("Fichier tronqué : trop volumineux.")}</p>}
    {d.unavailable.includes("db") ? <Notice kind="warn">{tr("La base de configuration n'est pas lisible.")}</Notice>
      : d.entries.length === 0 ? <div className="panel p-6 text-muted">{tr("La base de configuration est vide.")}</div>
      : <div className="panel max-h-96 overflow-auto">
          <table className="w-full min-w-[34rem] text-sm">
            <thead><tr className="border-b border-line text-left text-xs text-muted">{[tr("Section"), tr("Nom"), tr("Valeur"), tr("Niveau")].map((h) => <th key={h} scope="col" className="px-4 py-2 font-normal">{h}</th>)}</tr></thead>
            <tbody>{d.entries.map((e) => <tr key={`${e.section}/${e.name}`} className="border-b border-line/60 last:border-0">
              <td className="px-4 py-2 text-muted">{e.section}</td><td className="px-4 py-2 font-medium">{e.name}</td>
              <td className="break-all px-4 py-2">{e.value ?? "–"}</td><td className="px-4 py-2 text-muted">{e.level ?? "–"}</td></tr>)}</tbody>
          </table>
        </div>}
  </>;
}
