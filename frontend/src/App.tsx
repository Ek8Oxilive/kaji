import { HaSuspendedBanner } from "./components/HaSuspendedBanner";
import { ToastProvider } from "./components/Toast";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { Layout, NAV, NAV_BOTTOM, type Page } from "./components/Layout";
import { api, type AuthStatus } from "./lib/api";
import { guestHash, nodeHash, pageHash, useRoute } from "./lib/route";
import { AuthScreen } from "./pages/AuthScreen";
import { Dashboard } from "./pages/Dashboard";

import { tr } from "./lib/i18n";
// Garder l’accueil utilisable même si une page chargée à la demande ne peut plus être téléchargée.
function unavailable() {
  return { default: () => <div className="panel space-y-3 p-5" role="alert">
    <p>{tr("Impossible de charger cette page. Vérifiez la connexion puis rechargez Kaji.")}</p>
    <button className="action-button underline" onClick={() => location.reload()}>{tr("Réessayer")}</button>
  </div> };
}
const Compte = lazy(() => import("./pages/Compte").then(m => ({ default: m.Compte }), unavailable));
const Acces = lazy(() => import("./pages/Acces").then(m => ({ default: m.Acces }), unavailable));
const CephPage = lazy(() => import("./pages/Ceph").then(m => ({ default: m.CephPage }), unavailable));
const Connections = lazy(() => import("./pages/Connections").then(m => ({ default: m.Connections }), unavailable));
const Machine = lazy(() => import("./pages/Machine").then(m => ({ default: m.Machine }), unavailable));
const NodePage = lazy(() => import("./pages/Node").then(m => ({ default: m.NodePage }), unavailable));
const Sauvegardes = lazy(() => import("./pages/Sauvegardes").then(m => ({ default: m.Sauvegardes }), unavailable));
const Cluster = lazy(() => import("./pages/Cluster").then(m => ({ default: m.Cluster }), unavailable));
const Datacenter = lazy(() => import("./pages/Datacenter").then(m => ({ default: m.Datacenter }), unavailable));
const HA = lazy(() => import("./pages/HA").then(m => ({ default: m.HA }), unavailable));
const Reseau = lazy(() => import("./pages/Reseau").then(m => ({ default: m.Reseau }), unavailable));
const Stockage = lazy(() => import("./pages/Stockage").then(m => ({ default: m.Stockage }), unavailable));
const MisesAJour = lazy(() => import("./pages/MisesAJour").then(m => ({ default: m.MisesAJour }), unavailable));
const Taches = lazy(() => import("./pages/Taches").then(m => ({ default: m.Taches }), unavailable));

type Identity = { username: string; role: string; restricted?: boolean };
const PAGES = [...NAV, ...NAV_BOTTOM].map((n) => n.id) as string[];

export default function App() {
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const client = useQueryClient();
  const generation = useRef(0);
  const [failed, setFailed] = useState<"offline" | "uncertain" | "logout" | null>(null);
  const [route, go] = useRoute();

  const lock = useCallback((reason: typeof failed) => {
    generation.current++;
    setStatus(null);
    setFailed(reason);
    client.clear();
  }, [client]);
  const refresh = useCallback(async () => {
    const current = ++generation.current;
    try {
      const next = await api<AuthStatus>("/api/auth/status");
      if (current !== generation.current) return;
      if (!next.authenticated) client.clear();
      setStatus(next);
      setFailed(null);
    } catch {
      if (current === generation.current) lock("offline");
    }
  }, [client, lock]);
  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    const offline = () => { if (!failed) lock("offline"); };
    const uncertain = () => lock("uncertain");
    const expired = () => { lock(null); setStatus({ authenticated: false, setup_required: false, setup_token_required: false }); };
    const resume = () => { if (failed === "offline") void refresh(); };
    const restored = (e: PageTransitionEvent) => { if (e.persisted) { lock(null); void refresh(); } };
    window.addEventListener("offline", offline);
    window.addEventListener("online", resume);
    window.addEventListener("pageshow", restored);
    window.addEventListener("kaji:offline", offline);
    window.addEventListener("kaji:uncertain", uncertain);
    window.addEventListener("kaji:expired", expired);
    return () => {
      window.removeEventListener("offline", offline);
      window.removeEventListener("online", resume);
      window.removeEventListener("pageshow", restored);
      window.removeEventListener("kaji:offline", offline);
      window.removeEventListener("kaji:uncertain", uncertain);
      window.removeEventListener("kaji:expired", expired);
    };
  }, [failed, lock, refresh]);
  // Compte restreint à un groupe de machines (`docs/api/roles-perimetre.md`) : il n'a que le tableau de bord, son compte et les pages de SES machines ; le serveur refuse tout le reste.
  const me = useQuery({ queryKey: ["me"], staleTime: 60_000, enabled: !!status?.authenticated, queryFn: () => api<Identity>("/api/auth/me") });
  const restricted = me.data?.restricted === true;
  // Au retour, préserver les formulaires seulement si le compte et ses droits sont inchangés.
  useEffect(() => {
    if (!status?.authenticated) return;
    let check = 0;
    const root = document.documentElement;
    const visibility = async () => {
      const current = ++check;
      root.classList.add("checking-session");
      if (document.hidden) return;
      const previous = client.getQueryData<Identity>(["me"]);
      try {
        const next = await api<Identity>("/api/auth/me");
        if (current !== check) return;
        if (!previous || previous.username !== next.username || previous.role !== next.role || previous.restricted !== next.restricted) {
          lock(null);
          go("#/", { replace: true });
          await refresh();
        } else {
          client.setQueryData(["me"], next);
          void client.invalidateQueries({ queryKey: ["connections"] });
        }
      } catch {
        if (current === check) lock("offline");
      } finally {
        if (current === check) root.classList.remove("checking-session");
      }
    };
    document.addEventListener("visibilitychange", visibility);
    return () => {
      check++;
      root.classList.remove("checking-session");
      document.removeEventListener("visibilitychange", visibility);
    };
  }, [status?.authenticated, client, go, lock, refresh]);
  const logout = async () => {
    lock(null);
    go("#/", { replace: true });
    try { localStorage.removeItem("kaji-connection"); } catch { /* stockage indisponible */ }
    try {
      await api("/api/auth/logout", { method: "POST" });
      await refresh();
    } catch { lock("logout"); }
  };

  if (failed || (status?.authenticated && me.isError)) return <main className="grid min-h-full place-items-center p-6 text-center">
    <div className="panel max-w-md space-y-4 p-6">
      <h1 className="text-xl font-semibold">{tr("Kaji")}</h1>
      <p role="alert">{failed === "logout" ? tr("Déconnexion non confirmée. La session serveur peut rester ouverte.")
        : failed === "uncertain" ? tr("Résultat inconnu. Vérifiez les tâches avant de recommencer.")
        : tr("Impossible de joindre le serveur Kaji. Vérifie que le backend tourne.")}</p>
      <button className="action-button rounded-xl bg-accent px-4 py-2 text-accentfg"
        onClick={() => { if (failed === "logout") void logout(); else { lock(null); void refresh(); } }}>{tr("Réessayer")}</button>
    </div>
  </main>;
  if (!status || (status.authenticated && !me.data)) return <div className="grid min-h-full place-items-center text-muted">{tr("Chargement…")}</div>;
  if (!status.authenticated) return <AuthScreen setup={status.setup_required} tokenRequired={status.setup_token_required} onDone={refresh} />;

  // Les pages Machine et Nœud ne sont pas dans la barre latérale : elles gardent « Dashboard » allumé. Adresse inconnue : tableau de bord.
  const page = (PAGES.includes(route.page) && (!restricted || route.page === "account") ? route.page : "dashboard") as Page;
  const goConnections = () => go(pageHash("connections"));
  return (
    <ToastProvider>
      <Layout page={page} onNavigate={(p) => go(pageHash(p))} onLogout={logout} restricted={restricted}>
        {!restricted && <HaSuspendedBanner admin={me.data?.role === "admin"} />}
        <Suspense fallback={<p role="status">{tr("Chargement…")}</p>}>
          {route.page === "machine" ? <Machine params={route.params} go={go} onGoConnections={goConnections} />
            : route.page === "node" && !restricted ? <NodePage params={route.params} go={go} onGoConnections={goConnections} />
            : page === "account" ? <Compte onLoggedOut={logout} />
            : page === "connections" ? <Connections />
            : page === "storage" ? <Stockage onGoConnections={goConnections} />
            : page === "backups" ? <Sauvegardes onGoConnections={goConnections} />
            : page === "access" ? <Acces onGoConnections={goConnections} />
            : page === "ceph" ? <CephPage onGoConnections={goConnections} />
            : page === "tasks" ? <Taches onGoConnections={goConnections} />
            : page === "updates" ? <MisesAJour onGoConnections={goConnections} />
            : page === "network" ? <Reseau onGoConnections={goConnections} />
            : page === "ha" ? <HA onGoConnections={goConnections} />
            : page === "cluster" ? <Cluster onGoConnections={goConnections} />
            : page === "datacenter" ? <Datacenter onGoConnections={goConnections} />
            : <Dashboard restricted={restricted} onGoConnections={goConnections} onOpenGuest={(g) => go(guestHash(g))} onOpenNode={(n) => go(nodeHash(n))} onNavigatePage={(p) => go(pageHash(p))} />}
        </Suspense>
      </Layout>
    </ToastProvider>
  );
}
