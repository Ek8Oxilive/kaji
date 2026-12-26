# Interface sur petit écran (téléphone, petit PC)

Frontend seul, aucune route. Points de rupture Tailwind : `sm` 640 px, `md` 768 px, `lg` 1024 px.

| Largeur | Mise en page |
|---|---|
| < 768 px | Barre du haut collante (bouton menu ☰, logo) ; la navigation s'ouvre dans un **tiroir** (fermé par ✕, Échap, clic à l'extérieur ou le choix d'une page). Page en pleine largeur. |
| 768 – 1023 px | Barre latérale étroite (12 rem). |
| ≥ 1024 px | Barre latérale de 15 rem (mise en page d'origine). |

## Autres adaptations

- **Barre de tâches** : repliée par défaut sous 768 px (le choix de l'utilisateur est conservé) ; sous 640 px, le nœud et la durée sont cachés.
- **Fenêtres** (`Modal`) : marges réduites, hauteur `94dvh`, boutons qui passent à la ligne ; leurs grilles de champs s'empilent sous 640 px.
- **Écrans tactiles** (`pointer: coarse`) : champs de 2,75 rem de haut, texte de 16 px (pas de zoom automatique sur iOS).
- **Lignes de l'onglet Matériel** (`Row`) : sous 640 px, libellé, valeur (pleine largeur, retour à la ligne n'importe où) puis boutons s'empilent ; dès 640 px, une seule ligne.
- **Onglets d'une fiche machine** (`TabBar`) : **aucune barre de défilement**, ni sur PC ni sur téléphone. Les onglets qui tiennent dans la largeur disponible sont affichés ; les autres passent dans un menu « Plus ▾ » (l'onglet actif, s'il y est, donne son nom au bouton). Sous 560 px de large, un seul sélecteur « onglet actuel ▾ » ouvre la liste complète. Clavier : flèches, Début/Fin, Échap, clic extérieur ; cibles de 44 px au toucher. Même composant pour les VM et les LXC.
- **Barres flottantes** : `scroll-padding` haut et bas sous 768 px et marge de sécurité (`safe-area`) en bas, pour que le dernier contenu et un champ pris au clavier restent visibles.
- **Tableaux** : défilement horizontal dans leur cadre (déjà le cas) ; la page elle-même ne défile jamais horizontalement (`overflow-x: clip`).

Le navigateur et l’application installée utilisent les mêmes pages, les mêmes API et les mêmes droits. Le menu donne accès à toutes les destinations autorisées. Sur une fiche machine, les onglets qui ne tiennent pas sont dans le menu « Plus » ou dans le sélecteur d’onglet. Pour classer les widgets, utiliser les flèches de déplacement. Les tableaux larges défilent à l’intérieur de leur panneau.

## Installer

Ouvrir Kaji depuis son adresse HTTPS habituelle, reconnue sans avertissement par le téléphone. Il faut pouvoir joindre cette adresse sur le réseau privé ou le VPN autorisé. L’installation ne crée aucun accès réseau. En cas d’alerte sur le certificat, arrêter et consulter l’administrateur.

- Sur iPhone, dans Safari, utiliser Partager puis Sur l’écran d’accueil et choisir l’ouverture en app web si proposée.
- Si Kaji figure déjà sur l’écran d’accueil de l’iPhone, supprimer l’ancienne icône puis ajouter de nouveau Kaji depuis Safari. Le PNG du K-dragon doit s’ouvrir à l’adresse `/apple-touch-icon.png` du site.
- Sur Android, utiliser Installer Kaji dans le menu de Kaji (bouton visible seulement sous 768 px de large et hors mode installé ; à largeur PC, l’installation reste possible par le navigateur) ou l’action d’installation du navigateur. La disponibilité dépend du navigateur et de son profil.

Le manifeste suppose une publication à la racine du site. L’icône lance l’accueil. Les liens internes utilisent le routage existant par fragment. Vérifier le cluster actif et la cible avant une intervention.

## Taper dans la console d’une VM

1. Dans la fiche de la VM en marche, ouvrir Console puis Ouvrir la console.
2. Choisir Clavier. Le champ identifié par le symbole de clavier ouvre la saisie du téléphone. Le toucher à nouveau si le clavier système a été fermé.
3. Faire glisser la barre horizontalement pour atteindre les autres touches. Ctrl et Alt sont activés pour la touche suivante uniquement. Pour une combinaison, toucher les modificateurs puis la touche voulue.
4. Le mode AZERTY FR utilise les positions physiques du clavier français classique quand le serveur accepte les codes QEMU. Le bouton de disposition en fin de barre permet de passer aux symboles VNC. Le résultat dépend de la disposition configurée dans l’invité et du serveur VNC.
5. Fermer la barre avec la croix ou Maj + Échap pour rendre le focus à noVNC. Un clavier physique peut aussi servir directement sur l’écran de la VM.

Le zoom du navigateur reste disponible. La console graphique s’adapte à la zone visible sans modifier la résolution de l’invité. Le terminal série et les shells gardent xterm.js. SPICE exige un lecteur compatible sur le téléphone. Certains raccourcis sont réservés au système.

Kaji ne conserve aucun historique de frappe. Le champ de saisie est réinitialisé après chaque saisie validée. Le collage est désactivé dans ce champ. Le clavier système et ses réglages de confidentialité restent sous le contrôle du téléphone.

## Perte de connexion

Aucune commande hors ligne ne doit être rejouée. Une erreur de transport peut fermer l’interface en cours, y compris les formulaires non enregistrés et la console. Si une réponse manque après une écriture, consulter les tâches et vérifier la cible avant toute nouvelle tentative. Une déconnexion non confirmée peut laisser la session serveur active.

Le service worker ne prend en charge que la navigation GET vers la racine sans paramètres. Après une première visite en ligne et activation, il peut afficher une page de secours neutre sans enregistrer de réponse dans Cache Storage. Les API, les consoles et les retours SSO avec paramètres ne passent pas par ce secours. Le cache HTTP des ressources statiques reste géré par le navigateur.

## Vérification

Pour reproduire les seuils de mise en page, émuler le viewport et le pointeur tactile dans les outils du navigateur. Le zoom CSS seul ne restitue pas les mêmes requêtes média.

Depuis frontend, lancer npm run build, npm run check:accent et node --experimental-strip-types scripts/check-mobile.mjs. Les essais de saisie utilisent uniquement des caractères synthétiques. Sur appareil, contrôler Safari et Chrome en mode navigateur et installé, rotation clavier ouvert, composition française, accessibilité, retour de veille, expiration et perte du VPN. Toute validation sur cluster reste soumise à AGENTS.md.

### Perte de réponse pendant une action

Les quatre actions individuelles de marche et d’arrêt VM/LXC portent un identifiant aléatoire par clic. Le serveur refuse une retransmission pendant deux minutes dans le même processus, même après une erreur. Cette protection ne couvre ni les autres routes ni plusieurs processus ou un redémarrage. Vérifier les tâches avant toute nouvelle tentative.
