/** Invitation native si disponible, instructions du navigateur sinon. */
import { useEffect, useState } from "react";
import { tr } from "../lib/i18n";
import { Button } from "./ui";

type Invitation = Event & { prompt(): Promise<void> };
export function useInstallation() {
  const [invite, setInvite] = useState<Invitation | null>(null);
  const [help, setHelp] = useState(false);
  const [installed, setInstalled] = useState(() => matchMedia("(display-mode: standalone)").matches ||
    !!(navigator as Navigator & { standalone?: boolean }).standalone);
  useEffect(() => {
    const ready = (event: Event) => { event.preventDefault(); setInvite(event as Invitation); };
    const done = () => setInstalled(true);
    window.addEventListener("beforeinstallprompt", ready);
    window.addEventListener("appinstalled", done);
    return () => {
      window.removeEventListener("beforeinstallprompt", ready);
      window.removeEventListener("appinstalled", done);
    };
  }, []);
  if (installed) return null;
  // Bouton réservé au petit écran (< 768 px, seuil `md` de Layout) : à largeur PC il est masqué, l'événement d'installation du navigateur reste écouté plus haut.
  return <div className="md:hidden">
    <Button variant="ghost" className="w-full" onClick={() => {
      if (!invite) return setHelp(!help);
      void invite.prompt().catch(() => setHelp(true));
      setInvite(null);
    }}>{tr("Installer Kaji")}</Button>
    {help && <p className="mt-2 text-sm text-muted" role="status">{window.isSecureContext
      ? tr("Sur iPhone, utilisez Partager puis Sur l’écran d’accueil. Sur Android, ouvrez le menu du navigateur puis Installer ou Ajouter à l’écran d’accueil.")
      : tr("L’installation nécessite une connexion HTTPS de confiance.")}</p>}
  </div>;
}
