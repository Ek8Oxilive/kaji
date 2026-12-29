# Journal des changements

Tous les changements notables de Kaji. Format inspiré de [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/), versions étiquetées `vMAJEUR.MINEUR.CORRECTIF` (`-rcN` pour une version candidate). Les numéros `#N` sont ceux des pull requests du dépôt.

**Statut de la 1.0.0** : `v1.0.0-rc2` est une **version candidate pour un lab interne non exposé**, pas une version de production. Ce qui est « validé en réel » et ce qui reste « expérimental » est dans `docs/statut-fonctions.md` ; ce qui sépare ce lab d'une production en entreprise est dans `docs/cadrage-prod-entreprise.md` (jalons J1 à J4).

## [Non publié]

### Ajouté
- **Adresses de secours d'une connexion** (#668) : Kaji bascule sur un autre nœud quand l'adresse principale ne répond plus, puis revient (`docs/api/adresses-de-secours.md`).

### Sécurité
- **Corrections de la relecture de sécurité #449** (un commit et un test de non-régression par constat) :
  - **Limiteur de connexions** : un succès ne remet plus à zéro les échecs de l'adresse (avant, 20 mots de passe faux sur `admin` passaient sans blocage avec une connexion valide intercalée) ; les échecs sont aussi comptés **par compte** (nom haché, jamais écrit en clair), pour le mot de passe local et l'annuaire. Même changement pour le SSO et le TOTP.
  - **SSO** : un compte administrateur n'est **jamais relié par son nom seul** (`preferred_username`) : il faut un lien `(émetteur, sub)` déjà posé ou le groupe administrateur. `KAJI_OIDC_ALLOW_ADMIN` reste à **`true` par défaut** (choix du propriétaire ; `false` réserve les administrateurs au mot de passe local).
  - **Connexions Proxmox** : changer l'hôte ou le port exige de ressaisir le secret du jeton (422 sinon) ; l'ancien jeton ne peut plus partir vers un autre serveur.
  - **Notifications** : le détail d'une cible (adresse d'un webhook) est réservé aux administrateurs ; la liste ne montre aux autres que le serveur.
  - **TOTP** : défi à usage unique (une seule tentative, même fausse) et verrous croissants par compte (5 faux codes : 5 min ; 10 dans l'heure : 1 h ; 25 dans la journée : 1 jour).
  - **Webhooks d'alerte** : adresses privées, CGNAT (100.64/10) et ULA refusées ; nom DNS résolu avant l'envoi, connexion à l'adresse validée. Nouveau réglage `KAJI_WEBHOOK_ALLOW_PRIVATE` (`false` par défaut ; **un webhook vers le réseau local cesse de partir tant qu'il n'est pas mis à `true`**).
  - **Test d'intrusion local #450** : le secret du jeton est aussi exigé si le compte ou l'identifiant du jeton change ; `PATCH` invalide en 422 et réponse Proxmox inattendue en 502 (plus de 500) ; plus de redirection de barre finale (`redirect_slashes=False`) ; nom de connexion sans caractère de contrôle ni bidi, et journal d'audit qui neutralise ces caractères ; refus d'accès dédupliqués (1 ligne par minute et par cible, 30 par compte et par minute) ; mots de passe : répétitions, suites et mots courants refusés ; un compte non administrateur ne voit que `id` et `name` des connexions ; écritures venues d'un autre site refusées (`Origin` / `Sec-Fetch-Site`) ; adresses 6to4 et NAT64 refusées pour les webhooks ; limites mémoire et processus des conteneurs.
  - **Déploiement** : en-tête HSTS dans Caddy ; `cap_drop`, `no-new-privileges` et (backend) système de fichiers en lecture seule. Essayé avec Docker en local et en CI (`docker-essai`), pas par un tiers.
- **Une connexion Proxmox déplacée (hôte ou port) perd ses jetons personnels et son jeton de service** (#451) : il suffisait à un administrateur de saisir un secret quelconque pour que les jetons des autres utilisateurs partent vers son serveur. **Chaque utilisateur doit ressaisir son jeton** après un changement d'adresse.
- **Changement de mot de passe et activation TOTP** (#451) : les mots de passe actuels faux sont comptés par compte, plus par adresse ; le succès d'un autre compte ne remet rien à zéro.
- **Relecture (#449) et test d'intrusion (#450)** : déclarés validés par le propriétaire le 2026-12-23 ; les rapports disponibles viennent d'agents IA, aucun compte rendu d'un tiers humain n'est joint.

### Ajouté
- **Mise à jour de Kaji** : script `tools/update.sh` (commande `kaji-maj` : sauvegarde, construction, contrôle de santé, retour arrière), bouton dans la page « Mises à jour » (administrateurs ; le backend dépose une demande, sans socket Docker ni accès à l'hôte), et avis de nouvelle version (GitHub, sans jeton, désactivable ; e-mail / Teams en option) (`docs/api/mise-a-jour-kaji.md`). Jamais essayé avec un vrai Docker.
- **Tickets GLPI** (#640) : une alerte dont la règle a la case « Ticket GLPI » cochée ouvre un ticket toute seule (GLPI 9.4 à 11, désactivé par défaut, `docs/api/tickets-glpi.md`). Jamais essayé avec un vrai GLPI. Migration 6.
- **L'audit dit quel compte ou jeton Proxmox a servi** (`pve_identity`, `pve_identity_kind` : personnel, partagé, de service, session administrateur, saisi), dans la base, le fichier JSON, syslog et `/api/audit` ; vide quand l'action n'a rien envoyé à Proxmox, jamais un secret (`docs/api/audit-export.md`). **Migration de la base n° 4** : sauvegarde avant la mise à jour, on ne redescend de version qu'en restaurant.

## [1.0.0-rc2] - 2026-12-01

Deuxième version candidate, **toujours pour un lab interne non exposé**. **Tout n'a pas été validé en réel** (voir « Limites connues » ci-dessous et `docs/statut-fonctions.md`) et **aucune relecture de sécurité ni test d'intrusion par un tiers** n'a eu lieu.

### Sécurité
- **Le journal d'audit (`/api/audit`) est réservé aux administrateurs de Kaji** (décision du propriétaire du 2026-11-17, #451). Avant, tout compte sans périmètre (lecteur, opérateur) pouvait le lire : qui a fait quoi, adresses, noms de machines. Un lecteur ou un opérateur reçoit maintenant 403. Test de non-régression `test_audit_log_is_admin_only` (échoue sans le correctif).
- **HTTPS (Caddy) : l'amont est une adresse IP fixe, plus un nom.** Constaté le 2026-11-15, deux fois, pendant une reconstruction : le conteneur `web` étant absent, Docker ne résolvait plus `web`, le DNS du réseau le résolvait en `web.lan` (un AUTRE serveur) et Caddy lui relayait, **en HTTP clair, les mots de passe et les cookies de session** de toute connexion faite pendant ces quelques minutes (`https://kaji.home` affichait un autre site). Corrigé : `web` porte l'adresse fixe `172.29.77.10` (`docker-compose.tls.yml`) et `deploy/Caddyfile` s'y adresse directement ; un `web` absent donne désormais une erreur 502. **Pour appliquer le correctif sur une installation existante : redéployer avec les deux fichiers Compose** (fait sur l'installation d'Enzo le 2026-11-15 : 502 pendant la reconstruction, jamais un autre site).
- **Adresses locales numériques refusées** pour les webhooks et téléchargements (`127.1`, `2130706433`, `0x7f.0.0.1`… passaient) ; un nom DNS qui pointe vers une adresse locale n'est toujours pas détecté (#495).
- **Double authentification (TOTP) pour se connecter à Kaji**, facultative, avec codes de secours (#444, `docs/api/totp-kaji.md`).
- **Un compte lecteur ou opérateur peut être restreint à un groupe de machines** (#447, `docs/api/roles-perimetre.md`).
- **Expiration obligatoire** à la création d'un jeton Proxmox (#442).
- **Connexions à Kaji auditées** (mot de passe, second facteur, SSO, annuaire) sans recopier un nom inconnu.
- **Politique de support en vigueur** (`docs/support.md`, `SECURITY.md`, #460) : critique 7 jours, élevée 14 jours, moyenne 30 jours, faible à la prochaine version, à partir de la première évaluation ; dernière version seule suivie ; mainteneur seul, sans astreinte ni SLA.

### Ajouté
- **Export de l'audit** vers un fichier JSON et/ou un serveur syslog (#445, `docs/api/audit-export.md`), désactivé par défaut.
- **SSO par OpenID Connect** (#443, `docs/api/sso.md`).
- **Sauvegarde, vérification et restauration** de la base (#429, `docs/deploiement.md`).
- Menu « Apparence » (thème, langue, couleur d'accentuation).
- Rafales de disque, drapeaux du processeur, options des volumes d'un conteneur (#557, `docs/api/options-materiel.md`).
- **Installation express** : `install.sh` (une commande : Docker, `.env` aux secrets tirés au hasard, HTTPS, démarrage, certificat, jeton de première configuration), `tools/proxmox-setup.sh` (compte et jeton en lecture seule dans Proxmox, en une commande) et **images publiées sur `ghcr.io`** à chaque étiquette (`docker-compose.image.yml`, `KAJI_VERSION`) pour ne plus compiler (#538, #539, #540).
- **Annuaire par adresse IP : `KAJI_LDAP_TLS_SERVER_NAME`** (nom que le certificat doit porter ; jamais de joker) et **« Tester la connexion » sur les valeurs saisies**, avant tout enregistrement. Pour un contrôleur de domaine Active Directory sans DNS joignable depuis Kaji : `ldaps://192.168.1.37:636` + nom du certificat + autorité privée (`KAJI_LDAP_CA_FILE`).
- **Les administrateurs se connectent aussi par le SSO et l'annuaire, et les groupes donnent les rôles** (`docs/api/ldap.md`, `docs/api/sso.md`) : « le groupe `informatique` est administrateur de Kaji » (`ADMIN_GROUP`, `OPERATOR_GROUP`, correspondance exacte, rôle recalculé à chaque connexion, dernier administrateur jamais rétrogradé, changements audités `role-sync`) ; case « Autoriser les administrateurs » (`ALLOW_ADMIN`, vrai par défaut) ; un compte créé automatiquement n'est administrateur que par groupe. Essais : voir « Limites connues ».
- **Menu « Authentification » (Compte → Authentification…)** : régler le SSO et l'annuaire depuis l'interface, sans toucher au `.env` (`docs/api/auth-settings.md`). Secrets chiffrés en écriture seule (suivent `rotate-secret-key` et `verify`), base prioritaire sur le `.env`, lecture et écriture réservées aux administrateurs, test de connexion sans le mot de passe de personne.
- **Connexion par annuaire LDAP / Active Directory** (#443, `docs/api/ldap.md`) : recherche puis liaison, chiffrement et certificat obligatoires, mot de passe jamais gardé, un administrateur garde son mot de passe local. Nouvelle dépendance `ldap3` 2.9.1.
- Guide « Installer Kaji en lab » (`docs/installation-lab.md`) et test qui le garde aligné sur les droits Proxmox, `.env.example` et les fichiers Docker Compose (#430).
- `SECURITY.md` (signalement d'une vulnérabilité, versions suivies) et ce `CHANGELOG.md` (#426).
- **Jetons Proxmox personnels** (option A du cadrage, #440) : chaque utilisateur de Kaji enregistre son propre jeton par connexion (« Compte » → « Mon jeton Proxmox ») ; Proxmox applique ses droits et nomme la personne dans son journal. Privilèges séparés et expiration exigés (relus chez Proxmox quand c'est possible), jamais `root@pam` ni le jeton partagé, chiffrés par une **clé séparée** `KAJI_TOKEN_KEY` (ou fichier), rotation `rotate-token-key`, contrôle par `verify` et `restore`, option `KAJI_REQUIRE_USER_TOKEN`, flux temps réel cloisonné par utilisateur. Journal de Proxmox nominatif vu en réel le 2026-11-20.
- **Versions signées** (#458) : à chaque étiquette, l'archive des sources, sa somme SHA-256 et sa signature **sans clé** (Sigstore, identité = le workflow du dépôt) sont produites, vérifiées tout de suite et jointes à la release si elle existe ; `tools/verify_release.sh` pour un tiers ; `docs/signature.md`. L'étiquette Git n'est pas signée (clé du propriétaire) ; les images publiées ne sont pas signées.
- **Liste des composants (SBOM CycloneDX)** (#459) : workflow « SBOM et audit » (dépendances Python **transitives comprises**, JavaScript de production, images de base épinglées) à chaque étiquette et sur les PR qui touchent une dépendance ; `tools/check_sbom.py` refuse un SBOM vide ou **périmé** (il doit refléter le verrou) ; `pip-audit` et `npm audit` chaque lundi, exceptions dans `tools/audit-exceptions.txt` (aucune aujourd'hui). `docs/sbom.md`.
- **Runbook d'exploitation** (`docs/runbook.md`, #461) et commande **`rotate-secret-key`** : ré-chiffre les jetons des connexions et les webhooks d'alerte lors d'un changement de `KAJI_SECRET_KEY` (tout ou rien, rejouable), au lieu de tout ressaisir. Rotations, restauration, clé et mot de passe perdus rejoués en CI avec le vrai Docker ; **jamais par un tiers**.
- **Jeton de service** du planificateur et des alertes (#441) : un jeton par connexion, limité à six privilèges (jamais Administrator, vérifié chez Proxmox avec le jeton lui-même, refusé sinon), chiffré par la clé séparée ; `KAJI_REQUIRE_SERVICE_TOKEN` ; page Connexions → « Jeton de service… ». **Pas encore essayé en réel.**

### Modifié
- **Limiteur de connexions persistant** (#446) : les échecs de connexion (et de jeton de première configuration) sont gardés en base (`login_failures`, clé et heure seulement) ; un redémarrage ne remet plus le compteur à zéro. Même comportement : 5 échecs par 5 minutes et par adresse.
- Images de base Docker (`python`, `node`, `nginx`, `caddy`) **épinglées par empreinte** ; script `tools/image_digests.sh` pour les vérifier ou les mettre à jour, Dependabot pour les écosystèmes `docker` et `docker-compose`, et étape de CI qui tire l'image Caddy ; procédure de publication d'une version dans `docs/images-et-versions.md` (#427).
- Test de mise à jour entre versions : bases d'exemple produites par le code réel de `v1.0.0-rc1` et de deux anciens états du schéma, migrées vers le code courant en CI sans perte de valeur ; une base d'exemple par étiquette Git exigée, produite par `tools/snapshot_db.py` (#456).
- Images de base : `python:3.15-slim`, `node:26-alpine`, `nginx:1.31-alpine`, `caddy:2.11-alpine` ; dépendances mises à jour (dont `ldap3`, nouvelle).
- **Images publiées sur ghcr.io** à partir de cette version (`kaji-backend`, `kaji-web`), **non signées**.

### Corrigé
- **Machine en marche : une écriture ne détruit plus les changements en attente** (#557). Kaji construisait ses écritures sur la configuration en cours : ajouter un second disque ou une seconde carte remplaçait le premier (disque orphelin), et une seconde modification d'options effaçait la première. Constaté en réel sur une VM jetable.
- Changer le type de CPU garde les drapeaux ; les plages de VLAN (`20-30`) sont refusées proprement sur un conteneur.
- **Robustesse** (#457) : une réponse de Proxmox qui n'est pas du JSON Proxmox (proxy, portail captif, mauvaise adresse) donne un **502 clair** au lieu d'une erreur 500 brute ; le **pool de connexions à la base** (15, saturé par une quinzaine de requêtes lentes vers Proxmox, avec blocage de 30 s) passe à 150 ; une **limite de requêtes simultanées** (`KAJI_MAX_CONCURRENT_REQUESTS`, 100) refuse proprement par un 503 au lieu de tout bloquer. Chiffres mesurés et limites : `docs/robustesse.md` (`tools/fake_proxmox.py`, `tools/load_test.py`).
- `docs/deploiement.md` : le HTTPS fourni par Caddy écoute sur le port 443, pas 8443 (#430).
- STARTTLS vers un annuaire était toujours refusé ; coupure d'un serveur syslog TCP non détectée (#563).

### Validé en réel
- 2026-11-18 à 2026-11-20, bac à sable : protection et élagage des sauvegardes, utilisateurs et rôles de Kaji, actions planifiées, alertes avec webhook, journal du cluster, options du nœud, matériel avancé et démarrage UEFI, pare-feu (datacenter, VM, conteneur), images OCI, snippets cloud-init, TOTP sur le déploiement, jeton Proxmox personnel, installation express (script de jeton, conteneur créé depuis un nœud).
- 2026-11-30, CT jetable 118 : SPICE sur un conteneur (`.vv` + client minimal : TLS, ticket, `MAIN_INIT`) ; options d'un LXC en marche (appliquées ou « en attente » selon l'option), volumes `rootfs` / `mpN` (ajout, options, retrait, agrandissement) et options de la carte réseau LXC. Aucun défaut trouvé.
- 2026-11-30, VM jetable 117 : options de disque `aio`, `ro`, `replicate`, `detect_zeroes` ; `cpuunits` sur VM en marche ; migration groupée à chaud ; arrêt groupé sans `force-stop` (la VM sans système reste en marche, tâche OK) ; retrait de `upgrade` du cloud-init.

### Limites connues
- Jeton de service du planificateur, vue d'un compte restreint : **pas vus en réel**.
- SSO : vu seulement avec un Keycloak jetable en `http://localhost` (ni navigateur, ni HTTPS, ni groupes, ni Entra / Okta). Annuaire : OpenLDAP jetable seulement, **jamais d'Active Directory**.
- Export de l'audit : rsyslog jetable en CI et fichier sur une installation locale ; **jamais un collecteur d'entreprise ni le déploiement du propriétaire**.
- Installation et mise à jour jamais rejouées par un tiers ; images ghcr jamais tirées ni démarrées avant cette publication.
- Un seul cluster de 2 nœuds, sans ZFS, Ceph ni PBS. Signature des sources : jamais vérifiée par un tiers. Étiquette Git non signée.

## [1.0.0-rc1] - 2026-11-14

Première version étiquetée. Tout ce qui existe est listé ci-dessous, par thème ; chaque fonction est décrite dans `docs/api/<fonction>.md`, et son niveau de validation dans `docs/statut-fonctions.md`. Entre le 2026-11-06 (première PR) et le 2026-11-13, 289 pull requests ont été fusionnées.

### Ajouté

**Socle et accès à Kaji** (M0 à M3)
- Backend FastAPI et base SQLite, jetons Proxmox chiffrés (#1) ; compte administrateur à la première configuration, connexion et sessions (#3) ; gestion des connexions Proxmox : créer, modifier, supprimer, tester (#4) ; lecture du cluster : statut, nœuds, machines, stockages (#5) ; actions d'alimentation, suivi des tâches et audit (#8).
- Frontend React avec thèmes commutables (#10), tableau de bord avec filtres et actions (#11), flux temps réel SSE avec repli en polling et palette de commandes `Ctrl+K` (#16, #17).
- Migrations de schéma versionnées, sauvegardées et atomiques (#48) ; sessions révocables, changement de mot de passe, déconnexion de toutes les sessions (#30, #45) ; chargement automatique des routeurs (#31) ; manifeste des routes de l'API, une route perdue par accident fait échouer la CI (#219).
- Thèmes Clair et Auto en plus de Sombre et Glass (#322) ; interface adaptée aux petits écrans (#305) ; bascule français / anglais de l'interface (#309, #311) ; barre de tâches permanente (#281) ; regroupement des machines par stockage, pool, étiquette, nœud ou type (#126, #253).
- Utilisateurs de Kaji avec trois rôles : administrateur, opérateur, lecture seule, appliqués par le serveur à chaque requête (#410).
- Actions planifiées (démarrer, éteindre, redémarrer, snapshot à heure fixe) (#412) et alertes CPU, RAM, stockage, nœud hors ligne, tâche en échec, avec webhook (#414) ; le planificateur suit la tâche Proxmox lancée (#418).

**Machines virtuelles et conteneurs** (M4, M14)
- Création de VM par un assistant en 4 étapes (#19, #20) et de conteneurs LXC (#28) ; cloud-init (#29) ; cloner, migrer, supprimer avec garde-fous (#23, #24, #26) ; snapshots (#18) ; matériel : disques, cartes réseau, mémoire, cœurs (#13, #14, #21, #22).
- Options d'une VM et d'un conteneur (#157, #160, #316) ; reset, suspendre, hiberner, reprendre, convertir en modèle (#191) ; modèles de conteneur du catalogue officiel (#195) ; images OCI (#406) ; snippets `cicustom` (#240).
- Périphériques : affichage, port série, audio, générateur aléatoire, watchdog (#265) ; BIOS, disque EFI, TPM (#269) ; passthrough PCI, USB et répertoires par correspondance (#263) ; correspondances de ressources du datacenter (#251).
- Options fines des disques, cartes réseau et processeur (#382) ; migration distante vers un autre cluster (#391) ; moniteur QEMU en lecture seule avec la commande à copier (#278, #344).
- Consoles : noVNC, xterm.js, shell des nœuds (#71, #73, #78) ; terminal série d'une VM (#299) ; SPICE par fichier `.vv` (#326).

**Stockage et sauvegardes** (M5)
- Stockages en lecture, ajout, modification, retrait (#46, #133) ; sauvegardes `vzdump` : lister, lancer, supprimer, restaurer vers une nouvelle machine (#47, #51) ; jobs de sauvegarde planifiés (#53) ; téléversement et téléchargement d'ISO et de modèles (#135) ; Proxmox Backup Server (#137) ; supprimer un fichier, protéger une sauvegarde, élaguer avec aperçu (#139).

**Utilisateurs, droits et authentification Proxmox** (M6)
- Page « Accès » en lecture, « droits de Kaji » par fonction et commandes `pveum` de correction à copier (#63, #64, #69) ; session administrateur temporaire (jeton collé, jeton de Kaji en option, mot de passe) (#153, #394, #408) ; écriture des ACL, utilisateurs, groupes, jetons d'API (#156, #159, #162) ; pools de ressources (#302) ; realms LDAP, AD et OpenID (#380) ; double authentification : lire, ajouter, débloquer (#388, #400).

**Réseau et pare-feu** (M7)
- Réseau d'un nœud en lecture et en écriture, jamais appliqué sans verrou (#166, #178) ; pare-feu : alias, IPSets, groupes, options, règles, sur le datacenter, les nœuds et les machines (#168, #172, #175, #275, #289) ; SDN : zones, VNets, sous-réseaux, contrôleurs, IPAM, DNS, fabrics (#181, #183).

**Haute disponibilité, réplication, cluster** (M8, M10)
- HA et réplication en lecture et en écriture (#185, #189, #192) ; signalement d'une migration ignorée par une règle stricte (#229) ; page « Cluster » (#196) ; créer, joindre, retirer un nœud avec verrous (#340).

**Système des nœuds, Ceph** (M11, M12)
- Système d'un nœud : disques et SMART, journal, services, dépôts apt, DNS, hosts, fuseau, certificats, ACME, mises à jour, redémarrage et arrêt, serveurs NTP en commandes à copier, options du nœud (#88, #91, #94, #96, #98, #100, #102, #106, #108, #114, #116, #337, #346, #404).
- Ceph : lecture, pools, moniteurs, gestionnaires, MDS, OSD, initialisation, destruction avec barrières (#79, #86, #104, #110, #347).

**Supervision et datacenter** (M13, M15)
- Journal des tâches, historique des mesures, étiquettes, notes, vues (#83, #85, #120, #124) ; serveurs de métriques InfluxDB, Graphite, OpenTelemetry (#208) ; notifications : cibles, règles, test d'envoi (#218, #222) ; arrêt d'une tâche en cours (#312) ; journal du cluster (#402).
- Options du datacenter : clavier, langue, console, plage d'identifiants, style des étiquettes, étiquettes réservées, consentement, HA, fencing, CRS, débits, réplication, WebAuthn (#199, #239, #245, #369, #383) ; actions groupées d'un nœud et Wake-on-LAN (#234).

**Déploiement**
- Docker Compose (backend, nginx) (#49) ; HTTPS facultatif par Caddy avec autorité interne, sur le port 443 avec redirection depuis 80, et un nom DNS local en plus de l'adresse (#354, #420, #421, #422).

### Sécurité
- Revue de sécurité de la V1 : `docs/securite.md` ; test qui vérifie que **toute route** de l'API répond 401 sans session (#351).
- `KAJI_SECRET_KEY` vide ou d'exemple refusée au démarrage (#351).
- Épinglage de l'empreinte SHA-256 du certificat de Proxmox par connexion (#354) ; jeton de première configuration `KAJI_SETUP_TOKEN` (#354).
- Mots de passe Argon2, cookie `HttpOnly` / `SameSite=Strict` / `Secure`, limiteur de connexions, en-têtes de sécurité et CSP, base en `600`, backend sans privilèges (#30, #49).
- Validation partout par `fullmatch` (le `$` d'une expression régulière accepte un saut de ligne final) (#52).
- Aucun secret dans l'audit, les journaux, les erreurs ni les réponses d'API (règle vérifiée par des tests dans chaque lot).

### Corrigé
- Défauts trouvés en essai réel sur un vrai cluster, entre autres : alias d'IPSet supprimable alors qu'il est cité (#170) ; position finale d'une règle de pare-feu (#176) ; commentaires HA altérés par Proxmox (#212) ; sous-réseau SDN envoyé en CIDR (#374) ; en-têtes de webhook au format de Proxmox (#375) ; redémarrage de `pvedaemon` annoncé en échec (#360, #362) ; certificat HTTPS absent pour une adresse IP ou un nom (#420, #422) ; démarrage d'une machine déjà en marche refusé tout de suite (#297).

### Retiré
- Copie d'un fichier vers un autre stockage ou nœud : l'API de Proxmox la refuse au jeton de Kaji, la route est retirée (#214, #215).

### Limites connues
- **Un seul jeton Proxmox partagé** par tous les utilisateurs de Kaji : les actions apparaissent sous le même nom dans le journal de Proxmox.
- Pas de SSO ni de double authentification pour se connecter à Kaji ; limiteur de connexions en mémoire ; aucune relecture de sécurité ni test d'intrusion par un tiers.
- Essayé sur un seul cluster de 2 nœuds, sans ZFS, Ceph ni PBS : ces fonctions sont codées et testées sur un faux Proxmox strict, pas validées en réel.
- Images de base Docker désignées par étiquette, pas par empreinte (ticket #427).
- Fonctions réservées à `root@pam` par Proxmox : moniteur QEMU, `affinity`, `hugepages`, `keyctl` / `fuse` / `mount`, création et jonction de cluster.

[Non publié]: https://github.com/Ek8Oxilive/kaji/compare/v1.0.0-rc2...main
[1.0.0-rc2]: https://github.com/Ek8Oxilive/kaji/compare/v1.0.0-rc1...v1.0.0-rc2
[1.0.0-rc1]: https://github.com/Ek8Oxilive/kaji/releases/tag/v1.0.0-rc1
