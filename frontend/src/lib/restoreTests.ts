/** Tests de restauration (#637) : requête partagée (page Sauvegardes, page d'une machine, tableau de bord) et phrases de résultat, sans jamais promettre plus que ce qui est prouvé. */
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import { locale, tr } from "./i18n";
import type { RestoreTest, RestoreTestState } from "./types/essais";

export const testsKey = (connId: number | null) => ["restore-tests", connId];

export function useRestoreTests(connId: number | null) {
  // Un compte à périmètre restreint n'a pas droit à cette lecture : il ne la demande pas.
  const me = useQuery({ queryKey: ["me"], staleTime: 60_000, queryFn: () => api<{ role: string; restricted?: boolean }>("/api/auth/me") });
  const query = useQuery({
    queryKey: testsKey(connId), enabled: connId !== null && !!me.data && !me.data.restricted, retry: false, staleTime: 10_000,
    queryFn: () => api<RestoreTestState>(`/api/connections/${connId}/restore-tests`), refetchInterval: (q) => (q.state.data?.running ? 3_000 : 60_000),
  });
  return { query, admin: me.data?.role === "admin" };
}

export const STEPS = ["restore", "isolate", "start", "verify", "stop", "delete"] as const;
const STEP: Record<string, () => string> = {
  check: () => tr("contrôles préalables"), restore: () => tr("restauration"), isolate: () => tr("isolement"), start: () => tr("démarrage"), verify: () => tr("vérification"),
  stop: () => tr("arrêt"), delete: () => tr("suppression"), done: () => tr("terminé"),
};
export const stepLabel = (s: string | null) => (s && STEP[s] ? STEP[s]() : s ?? "");
/** Le détail peut lui-même être une suite de raisons du serveur (« raison (clés) ; raison ») : chacune est traduite. */
const detail = (what: string) => what.split(" ; ").map((s) => { const m = /^(.*?) \((.*)\)$/.exec(s); return m ? `${tr(m[1])} (${m[2]})` : tr(s); }).join(" ; ");
export const withWhat = (reason: string | null, what?: string | null) => `${tr(reason ?? "")}${what ? (what.includes("(") ? `${locale() === "fr-FR" ? " :" : ":"} ${detail(what)}` : ` (${detail(what)})`) : ""}`;

export function verdict(t: RestoreTest): { tone: "ok" | "warn" | "error" | "muted"; short: string; long: string } {
  if (t.status === "running") return { tone: "muted", short: tr("En cours"), long: tr("En cours : {step}", { step: stepLabel(t.step) }) };
  if (t.status === "ok" && t.proof === "responds") return { tone: "ok", short: tr("Le système répond"), long: tr("Restaurée et démarrée : le système répond (agent invité).") };
  if (t.status === "ok") {
    const held = tr("Restaurée et démarrée : restée en marche {s} s. Rien ne prouve que le système s'est lancé.", { s: t.hold_seconds });
    return t.agent === "silent" ? { tone: "warn", short: tr("Démarrée, agent muet"), long: `${held} ${tr("L'agent invité est activé mais n'a pas répondu : à vérifier.")}` }
      : { tone: "ok", short: tr("Démarrée"), long: held };
  }
  const why = withWhat(t.error, t.error_what);
  if (t.status === "stopped") return { tone: "muted", short: tr("Arrêté"), long: tr("Essai arrêté à la demande : aucune conclusion.") };
  if (t.status === "interrupted") return { tone: "warn", short: tr("Interrompu"), long: `${why}. ${tr("Aucune conclusion.")}` };
  if (t.status === "refused") return { tone: "warn", short: tr("Non lancé"), long: why };
  return { tone: "error", short: tr("Échec"), long: tr("Échec à l'étape « {step} » : {why}", { step: stepLabel(t.error_step), why }) };
}
export const toneClass = { ok: "text-ok", warn: "text-warn", error: "text-danger", muted: "text-muted" } as const;

/** Date courte : « 24/12/2026 14:50 ». */
export const shortDate = (iso: string) => new Date(iso).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" });

/** Une durée lisible : « 45 s », « 12 min », « 1 h 05 ». */
export function duration(s: number | null): string {
  if (s === null) return "–";
  if (s < 90) return `${s} s`;
  const m = Math.round(s / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}`;
}

/** Le dernier essai terminé (non refusé) d'une sauvegarde précise, ou d'une machine. */
export const lastTest = (items: RestoreTest[] | undefined, match: { volid?: string; vmid?: number }) =>
  items?.find((t) => t.status !== "running" && t.status !== "refused" && (match.volid === undefined || t.volid === match.volid) && (match.vmid === undefined || t.source_vmid === match.vmid)) ?? null;

export const isVmBackup = (b: { type: string | null; volid: string }) => b.type === "qemu" || b.volid.includes(":backup/vm/");
