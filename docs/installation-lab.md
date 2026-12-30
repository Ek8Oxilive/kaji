# Installer Kaji en lab

Pour un cluster Proxmox VE **de test ou de lab** : réseau local ou VPN, **jamais exposé sur Internet**. Deux parties : la [version rapide](#version-rapide) (les commandes) et la [version détaillée](#version-détaillée).

> **Pas la production.** Kaji est une « V1 candidate » (`docs/cadrage-prod-entreprise.md`) : jeton Proxmox partagé tant que chacun n'a pas enregistré le sien, SSO et double authentification peu ou pas éprouvés, **aucune relecture de sécurité par un tiers** (`docs/statut-fonctions.md`).

> Guide écrit à partir du code et de l'installation du propriétaire. #428 et #462 (installation par une autre personne) sont déclarés validés par le propriétaire le 2026-12-23, sans compte rendu joint. Une étape ne marche pas ? Ouvre un ticket avec la commande et le message (jamais un secret).

## Version rapide
Sur un nœud Proxmox, en root (télécharge, **relis**, lance) :
```bash
curl -fsSL https://raw.githubusercontent.com/Ek8Oxilive/kaji/main/tools/proxmox-create-ct.sh -o proxmox-create-ct.sh
curl -fsSL https://raw.githubusercontent.com/Ek8Oxilive/kaji/main/tools/proxmox-setup.sh -o proxmox-setup.sh
less proxmox-create-ct.sh proxmox-setup.sh
sh proxmox-create-ct.sh    # 1. crée un conteneur avec Kaji : note l'adresse et le jeton de première configuration
sh proxmox-setup.sh        # 2. crée le jeton Proxmox (lecture seule) : son secret ne s'affiche qu'UNE fois
```
Tu préfères une machine Linux à toi au conteneur ? Remplace l'étape 1, sur cette machine, par :
```bash
curl -fsSL https://raw.githubusercontent.com/Ek8Oxilive/kaji/main/install.sh -o install.sh
less install.sh && sh install.sh    # demande l'adresse d'accès (« local » : sans HTTPS)
```
3. **Première connexion** : installe le certificat `caddy-root.crt` ([§ 5](#5-https)), ouvre `https://<adresse>`, crée le compte administrateur avec le jeton de l'étape 1, puis page **« Connexions »** : secret de l'étape 2, « Tester », « Enregistrer », « Épingler le certificat ».

Les scripts installent la branche **`main`**, pas la dernière version publiée ([figer une version](#figer-une-version)). `--dry-run` montre ce qu'ils feraient. Ensuite : [sauvegarde](#7-sauvegarde--la-base-et-la-clé-ensemble) et [mise à jour](#8-mettre-à-jour).

## Version détaillée
[0. Résultat](#0-ce-que-tu-obtiens) · [1. Prérequis](#1-prérequis) · [2. Jeton et droits](#2-préparer-proxmox--un-utilisateur-et-un-jeton) · [3. Installer](#3-installer-kaji) · [4. Connecter](#4-connecter-kaji-à-proxmox) · [5. HTTPS](#5-https) · [6. Vérifier](#6-vérifier) · [7. Sauvegarde](#7-sauvegarde--la-base-et-la-clé-ensemble) · [8. Mise à jour](#8-mettre-à-jour) · [9. Dépannage](#9-dépannage-rapide)

## 0. Ce que tu obtiens
Deux ou trois conteneurs Docker sur une machine : `backend` (FastAPI, SQLite), `web` (nginx) et, avec HTTPS, `tls` (Caddy). Kaji parle à Proxmox avec un **jeton API**. Restent dans l'interface de Proxmox les fonctions réservées à `root@pam` (moniteur QEMU, `affinity`, `hugepages`, `keyctl` / `fuse` / `mount`, création et jonction de cluster).

## 1. Prérequis
| Quoi | Détail |
|---|---|
| Un cluster Proxmox VE | Port **8006** joignable depuis la machine de Kaji (`curl -k https://<nœud>:8006/api2/json/version`). Voir `docs/statut-fonctions.md`. |
| Un accès `root` à un nœud | Pour les scripts `proxmox-create-ct.sh` et `proxmox-setup.sh`. |
| Une machine pour Kaji | Créée par `proxmox-create-ct.sh` (2 cœurs, 2 Go, 16 Go par défaut), ou un Linux à toi (1 Go de RAM libre au moins). **Pas sur le seul nœud dont dépend ton cluster.** |
| Pour `install.sh` | Docker Engine et Compose v2 (installés par le script sur Debian / Ubuntu), `git` (installé avec Docker, sinon `apt-get install -y git`). |

### 1.1 Créer une VM pour Kaji (si le conteneur ne convient pas)
Docker dans un conteneur non privilégié peut échouer selon le noyau ou AppArmor : une VM Debian est alors le plus simple.

<details>
<summary>Pas à pas : une VM Debian 12</summary>

Le plus simple : **une VM Debian 12** sur ton Proxmox. Préfère une VM à un conteneur LXC : Docker dans un LXC demande des options spéciales (`nesting`, `keyctl`) et casse plus facilement.
1. Télécharge l'ISO « netinst » de Debian 12 (`debian.org`) et envoie-la dans un stockage de Proxmox (Stockage → ISO Images → Upload).
2. « Create VM » : 2 vCPU, **2 Go de RAM**, disque de **20 Go**, réseau `vmbr0` (le même que ton cluster).
3. Démarre la VM, ouvre sa console et installe Debian : choisis « SSH server » et « standard system utilities », laisse le reste par défaut. Retiens le nom d'utilisateur et le mot de passe que tu crées.
4. Au premier démarrage, connecte-toi et note l'adresse IP : `ip -4 addr` (cherche une ligne `inet 192.168.x.y`).
5. À partir de là, **tu peux travailler depuis ton poste** : `ssh <utilisateur>@<adresse IP>`. Toutes les commandes de ce guide se tapent dans ce terminal, **sur la machine de Kaji**, sauf celles de l'étape 2 (shell du nœud Proxmox).

Note : `sudo` n'est pas toujours installé sur Debian. S'il manque : `su -` (mot de passe `root`), puis `apt-get install -y sudo` et `usermod -aG sudo <utilisateur>`, déconnecte-toi et reconnecte-toi.

</details>

### 1.2 Installer Docker à la main (si le script ne le fait pas)
<details>
<summary>Commandes pour Debian / Ubuntu et autres</summary>

Docker fait tourner Kaji dans des « conteneurs » : des boîtes isolées, sans rien installer d'autre sur la machine. **Docker Compose** lit le fichier `docker-compose.yml` du dépôt et lance les trois boîtes d'un coup. On installe la version officielle, depuis le dépôt de Docker (celle de Debian est trop ancienne).
```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl git python3
sudo install -m 0755 -d /etc/apt/keyrings
# Debian. Sous Ubuntu, remplace « debian » par « ubuntu » dans les DEUX lignes qui suivent.
sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```
Vérifie que ça marche :
```bash
sudo docker run --rm hello-world       # affiche « Hello from Docker! »
docker compose version                 # affiche « Docker Compose version v2.… »
```
Pour ne pas taper `sudo` devant chaque commande `docker` : `sudo usermod -aG docker $USER`, puis **déconnecte-toi et reconnecte-toi** (ou `newgrp docker`). Attention : faire partie du groupe `docker` revient à être `root` sur la machine ; fais-le seulement sur la machine dédiée à Kaji. Sans cela, ajoute `sudo` devant chaque `docker …` du guide.

Autre distribution : suis la page officielle `docs.docker.com/engine/install/` pour la tienne (Arch : `sudo pacman -S docker docker-compose`, puis `sudo systemctl enable --now docker`).

</details>

<details>
<summary>Se repérer dans le terminal</summary>

- **Où taper** : chaque bloc de commandes se copie-colle dans le terminal SSH, une ligne à la fois ou le bloc entier.
- **Éditer le fichier `.env`** : `nano .env`. Déplace-toi avec les flèches, **Ctrl+O** puis **Entrée** pour enregistrer, **Ctrl+X** pour quitter. Une valeur par ligne, **sans guillemets**, sans espace autour du `=`.
- **Où suis-je ?** `pwd` affiche le dossier courant ; `cd ~/kaji` revient dans celui de Kaji. Les commandes `docker compose …` se tapent **toujours dans ce dossier**.
- **Un message d'erreur** : copie-le tel quel dans un ticket du dépôt (jamais un secret).

</details>

## 2. Préparer Proxmox : un utilisateur et un jeton
`tools/proxmox-setup.sh` (version rapide, étape 2) crée `kaji@pve` et le jeton `kaji` à **privilèges séparés** (expiration 365 jours : `--days N` ; autres noms : `--user`, `--token`), donne `PVEAuditor` (lecture seule) sur `/` à l'utilisateur **et** au jeton, et affiche le secret **une seule fois** avec l'empreinte du certificat du nœud. Jamais `Administrator`, `root@pam` refusé, **un jeton existant n'est jamais écrasé** ; si une étape échoue, il retire ce qu'il vient de créer. `--dry-run` affiche les commandes sans rien faire. Il ne fait **que** cela : rien n'est installé.

Range le secret dans ton gestionnaire de mots de passe : ni chat, ni dépôt, ni ticket.

### 2.1 Les mêmes commandes à la main
<details>
<summary>Trois commandes, sur le shell d'un nœud en root</summary>

```bash
pveum user add kaji@pve --comment "Kaji (interface web)"
pveum user token add kaji@pve kaji --privsep 1 --comment "jeton de Kaji"    # affiche le secret une seule fois
pveum acl modify / --roles PVEAuditor --users 'kaji@pve' --tokens 'kaji@pve!kaji'
```
Avec `--privsep 1`, les droits du jeton sont **l'intersection** de ceux de l'utilisateur et de ceux du jeton : donne chaque rôle aux deux (`--users` et `--tokens`).

</details>

### 2.2 Ajouter des droits, fonction par fonction
Branche Kaji en lecture seule, puis accorde ce qu'il te manque, **sur le chemin indiqué**. La page **« Accès »** de Kaji affiche les commandes à copier. Exemple (démarrer, éteindre) :
```bash
pveum role add Kaji-power -privs "VM.PowerMgmt"
pveum acl modify /vms --roles Kaji-power --users 'kaji@pve' --tokens 'kaji@pve!kaji'
```

<details>
<summary>Tableau des droits par fonction</summary>

Celui de Kaji (`backend/app/accessspec.py`) ; un test vérifie que ce guide le reproduit sans écart.

| Identifiant | Fonction de Kaji | Droits Proxmox nécessaires (chemin : privilèges) |
|---|---|---|
| `view` | Voir le cluster, les nœuds et les machines | `/` : `Sys.Audit`, `VM.Audit` |
| `storage-view` | Voir les stockages et leur contenu | `/storage` : `Datastore.Audit` |
| `pools` | Voir les pools | `/pool` : `Pool.Audit` |
| `power` | Démarrer, éteindre, redémarrer une machine | `/vms` : `VM.PowerMgmt` |
| `create` | Créer ou supprimer une machine | `/vms` : `VM.Allocate` |
| `hardware` | Modifier le matériel d'une machine | `/vms` : `VM.Config.CPU`, `VM.Config.Memory`, `VM.Config.Disk`, `VM.Config.Network`, `VM.Config.Options` |
| `snapshot` | Créer, restaurer ou supprimer un snapshot | `/vms` : `VM.Snapshot`, `VM.Snapshot.Rollback` |
| `clone` | Cloner une machine | `/vms` : `VM.Clone` |
| `migrate` | Migrer une machine | `/vms` : `VM.Migrate` |
| `backup` | Lancer une sauvegarde | `/vms` : `VM.Backup` ; `/storage` : `Datastore.AllocateSpace` |
| `restore` | Restaurer une sauvegarde vers une nouvelle machine | `/vms` : `VM.Allocate` ; `/storage` : `Datastore.AllocateSpace` |
| `backup-jobs` | Gérer les sauvegardes planifiées | `/` : `Sys.Modify` |
| `console` | Ouvrir la console d'une machine (noVNC, terminal, SPICE) | `/vms` : `VM.Console` |
| `node-console` | Ouvrir la console (shell) d'un nœud | `/nodes` : `Sys.Console` |
| `ha-write` | Gérer la haute disponibilité (ressources, règles, migrer, relocaliser) | `/` : `Sys.Console` |
| `replication-write` | Gérer les jobs de réplication (créer, modifier, supprimer, lancer) | `/vms` : `VM.Replicate` |
| `notifications-write` | Gérer les cibles et les règles de notification, tester une cible | `/mapping/notifications` : `Mapping.Modify` |
| `notifications-read` | Voir les cibles et les règles de notification | `/mapping/notifications` : `Mapping.Audit` |
| `passthrough-write` | Ajouter ou retirer un périphérique PCI, USB ou un répertoire (par correspondance) d'une VM | `/vms` : `VM.Config.HWType` ; `/mapping/pci` : `Mapping.Use` ; `/mapping/usb` : `Mapping.Use` ; `/mapping/dir` : `Mapping.Use` |
| `mappings-write` | Gérer les correspondances de ressources PCI, USB et répertoires | `/mapping/pci` : `Mapping.Modify` ; `/mapping/usb` : `Mapping.Modify` ; `/mapping/dir` : `Mapping.Modify` |
| `mappings-read` | Voir les correspondances de ressources et le matériel PCI / USB des nœuds | `/mapping/pci` : `Mapping.Audit` ; `/mapping/usb` : `Mapping.Audit` ; `/mapping/dir` : `Mapping.Audit` ; `/nodes` : `Sys.Audit` |
| `datacenter-write` | Modifier les options, les notes et les serveurs de métriques du datacenter | `/` : `Sys.Modify` |
| `node-syslog` | Lire le journal système d'un nœud | `/nodes` : `Sys.Syslog` |
| `node-updates` | Voir et rafraîchir les mises à jour disponibles d'un nœud | `/nodes` : `Sys.Modify` |
| `node-services` | Démarrer, arrêter ou redémarrer un service d'un nœud | `/nodes` : `Sys.Modify` |
| `node-power` | Redémarrer ou éteindre un nœud | `/nodes` : `Sys.PowerMgmt` |
| `node-disks-write` | Initialiser, effacer un disque et créer un volume (LVM, LVM-thin, répertoire, ZFS) | `/nodes` : `Sys.Modify` ; `/storage` : `Datastore.Allocate` |
| `node-config` | Modifier le DNS, le fichier hosts et le fuseau horaire d'un nœud | `/nodes` : `Sys.Modify` |
| `node-certs` | Installer ou retirer un certificat personnalisé sur un nœud | `/nodes` : `Sys.Modify` |
| `node-repos` | Activer, désactiver ou ajouter un dépôt de paquets d'un nœud | `/nodes` : `Sys.Modify` |
| `acme` | Gérer les certificats ACME (comptes, domaines, commande) | `/nodes` : `Sys.Modify` ; `/` : `Sys.Modify` |
| `network` | Ajouter une carte réseau sur un bridge ou un VNet | `/sdn/zones` : `SDN.Use` |

</details>

Précisions :
- La page **« Accès »** de Kaji (une fois connecté) fait cette comparaison pour toi : pour chaque fonction, `ok`, `missing` ou `unknown`, et **les commandes `pveum` à copier** pour ce qui manque. Kaji n'exécute jamais ces commandes lui-même. Cette page ne couvre que les fonctions du tableau : **le pare-feu, le SDN, Ceph, les utilisateurs et les realms** demandent d'autres droits (voir les fichiers `docs/api/` de chaque fonction). Dans le doute, essaie : un droit manquant donne « Droits insuffisants pour cette opération », sans rien casser.
- Une entrée posée sur un chemin précis **remplace** celle héritée du parent pour le même utilisateur, elle ne s'y ajoute pas.
- **Ne donne jamais `Administrator` ni `Permissions.Modify`** au jeton de Kaji dans un lab partagé : qui compromet Kaji compromet alors l'administration de Proxmox (`docs/securite.md`, ligne « Moyenne »).
- Les opérations de gestion des droits (utilisateurs, jetons, ACL, realms, double authentification) passent par une **session administrateur ponctuelle** ouverte depuis Kaji avec un jeton d'administration collé pour l'occasion, ou le mot de passe d'un compte Proxmox (jamais conservé). L'option `KAJI_ADMIN_USE_KAJI_TOKEN=true`, qui ouvre cette session avec le jeton de Kaji, **reste à `false`** (valeur par défaut) tant que ce jeton n'est pas administrateur et que tu ne l'as pas décidé.

## 3. Installer Kaji

### Avec `proxmox-create-ct.sh` (sur un nœud)
- Prend le **prochain identifiant libre**, refuse un identifiant déjà pris (`--vmid N`) et ne touche à aucune VM ni aucun conteneur existant.
- Options : `--name`, `--storage`, `--template-storage`, `--bridge` (`vmbr0`), `--ip 192.168.1.50/24 --gw 192.168.1.1` (défaut : DHCP), `--cores`, `--memory`, `--disk`, `--pool`, `--address`, `--local`, `--ref`, `--image`, `--yes`, `--dry-run`, `--help`.
- Conteneur **non privilégié** (`nesting`, `keyctl`), **sans mot de passe** : on y entre avec `pct enter <identifiant>`. Kaji est dans `/root/kaji`.
- Échec avant l'installation de Kaji : le conteneur qu'il vient de créer est supprimé. Échec pendant : le conteneur est **gardé** pour lire les journaux.
- HTTPS sur l'adresse du conteneur par défaut : donne-lui une adresse fixe (`--ip` ou bail DHCP réservé), sinon elle peut changer.

### Avec `install.sh` (sur la machine de Kaji)
Vérifie ou installe Docker, clone Kaji dans `~/kaji`, crée `.env` avec des secrets au hasard (droits 600), active HTTPS si tu donnes une adresse, construit, démarre, copie le certificat et affiche adresse et jeton. Options : `--dir`, `--address`, `--local`, `--yes`, `--dry-run`, `--ref`, `--repo`, `--no-docker-install`, `--image`, `--help`. Un `.env` existant n'est **jamais modifié** : `--address` et `--local` ne servent qu'à la première installation.

### Figer une version
Sans option, les scripts installent `main`. Pour une version publiée (liste : page « Releases » du dépôt) :
```bash
sh proxmox-create-ct.sh --ref v1.0.0-rc2      # sur un nœud
sh install.sh --ref v1.0.0-rc2                # sur la machine de Kaji
```
`--ref` fige le **code installé** ; les scripts téléchargés, eux, viennent toujours de `main`. Une installation figée ne bouge pas quand on relance sans `--ref` : donne la nouvelle étiquette (ou `--ref main`).

### 3.1 Les réglages (`.env`)
Le script les remplit. **Sans script**, un seul copier-coller (seules `KAJI_SECRET_KEY`, obligatoire, et `KAJI_SETUP_TOKEN`, recommandé, sont à générer) :
```bash
git clone https://github.com/Ek8Oxilive/kaji.git && cd kaji
# git checkout v1.0.0-rc2      # facultatif : version figée (sinon main)
cp .env.example .env && chmod 600 .env
sed -i "s|^KAJI_SECRET_KEY=.*|KAJI_SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')|" .env
sed -i "s|^KAJI_SETUP_TOKEN=.*|KAJI_SETUP_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')|" .env
grep -E '^KAJI_(SECRET_KEY|SETUP_TOKEN)=' .env     # copie-les dans ton gestionnaire de mots de passe
```
Une valeur par ligne, sans guillemets. Après modification : `docker compose up -d --force-recreate backend` (HTTPS : avec les deux fichiers).

<details>
<summary>Toutes les variables</summary>

| Variable | À mettre | Pourquoi |
|---|---|---|
| `KAJI_SECRET_KEY` | **obligatoire** : le premier secret (au moins 32 caractères) | Signe les sessions **et chiffre les jetons Proxmox** et les webhooks. Kaji refuse de démarrer avec la valeur d'exemple `changeme`. **La perdre = ressaisir les connexions Proxmox** ; la changer invalide sessions et jetons enregistrés. |
| `KAJI_SETUP_TOKEN` | **recommandé** : le second secret | Sans lui, le premier qui atteint la page crée le compte administrateur. Il ne sert qu'une fois (création du premier compte). |
| `KAJI_COOKIE_SECURE` | `true` (défaut) | Le cookie de session n'est accepté qu'en **HTTPS** ou sur `localhost`. |
| `KAJI_PROTECTED_VMIDS` | par exemple `100,101` | Machines que Kaji refuse de supprimer et sur lesquelles il refuse toute action planifiée. Mets celles qui comptent. |
| `KAJI_ADMIN_USE_KAJI_TOKEN` | **laisse commenté** (donc `false`) | Voir l'étape 2.2. |
| `KAJI_TOKEN_KEY` / `KAJI_TOKEN_KEY_FILE` | facultatif : une **seconde** clé, différente de `KAJI_SECRET_KEY` | Active les **jetons Proxmox personnels** (chacun enregistre le sien : ses droits, son nom dans le journal de Proxmox). Mieux vaut un fichier (`KAJI_TOKEN_KEY_FILE`) hors de `.env` et hors de la sauvegarde. Voir `docs/api/jetons-utilisateur.md`. |
| `KAJI_TOKEN_KEY_PREVIOUS` | seulement pendant une rotation | Voir `docs/deploiement.md`. |
| `KAJI_REQUIRE_USER_TOKEN` | `false` (défaut) | `true` : sans jeton personnel, pas d'accès à Proxmox. |
| `KAJI_USER_TOKEN_MAX_DAYS` | `90` (défaut) | Durée maximale acceptée pour un jeton personnel. |
| `KAJI_SECRET_KEY_PREVIOUS` | seulement pendant une rotation | L'ancienne clé, pour `rotate-secret-key` : `docs/runbook.md`. |
| `KAJI_REQUIRE_SERVICE_TOKEN` | `false` (défaut) | `true` : le planificateur et les alertes ne font rien pour une connexion sans **jeton de service** limité (`docs/api/jeton-service.md`) au lieu d'utiliser le jeton partagé. |
| `KAJI_SERVICE_TOKEN_MAX_DAYS` | `365` (défaut) | Échéance maximale acceptée pour un jeton de service. |
| `KAJI_OIDC_ISSUER` | vide (défaut) | Adresse https du fournisseur OpenID Connect (Keycloak, Entra ID, Authentik…) : active le SSO. Vide : pas de SSO. Voir `docs/api/sso.md`. |
| `KAJI_OIDC_CLIENT_ID` | vide | Identifiant du client déclaré chez le fournisseur (obligatoire si le SSO est actif). |
| `KAJI_OIDC_CLIENT_SECRET` | vide | Secret du client (clients « confidentiels ») ; reste dans `.env`, jamais renvoyé ni journalisé. |
| `KAJI_OIDC_REDIRECT_URI` | vide | Adresse de retour EXACTE, en https, qui se termine par `/api/auth/oidc/callback` ; la même chez le fournisseur. |
| `KAJI_OIDC_SCOPES` | `openid profile` | Périmètres demandés (`openid` est toujours ajouté). |
| `KAJI_OIDC_USERNAME_CLAIM` | `preferred_username` | Champ du jeton qui désigne le compte de Kaji (lettres, chiffres, `.`, `_`, `-`, 3 à 64 caractères). |
| `KAJI_OIDC_USERNAME_DOMAIN` | vide (défaut) | Domaine à retirer du nom : avec `exemple.fr`, `prenom.nom@exemple.fr` désigne le compte `prenom.nom` ; tout autre domaine est refusé. Utile avec Entra ID (`docs/sso-entra-id.md`). |
| `KAJI_OIDC_AUTO_CREATE` | `false` | `true` : crée un compte neuf à la première connexion SSO ; sinon la personne doit déjà avoir un compte de Kaji. |
| `KAJI_OIDC_DEFAULT_ROLE` | `viewer` | Rôle d'un compte créé par le SSO : `viewer` ou `operator`, **jamais** administrateur. |
| `KAJI_OIDC_ALLOW_ADMIN` | `true` | Les administrateurs déjà reliés (ou donnés par le groupe administrateur) peuvent se connecter par le SSO ; un administrateur n'est jamais relié par son nom seul. `false` : mot de passe local seulement. |
| `KAJI_OIDC_GROUPS_CLAIM` | `groups` | Champ de l'ID token qui liste les groupes (ajouter le périmètre `groups` chez le fournisseur). |
| `KAJI_OIDC_ADMIN_GROUP` | vide | Nom **exact** du groupe dont les membres sont administrateurs de Kaji (donc de Proxmox) ; vide : aucun rôle n'est modifié. |
| `KAJI_OIDC_OPERATOR_GROUP` | vide | Nom exact du groupe dont les membres sont opérateurs. |
| `KAJI_OIDC_LABEL` | `SSO` | Texte du bouton de l'écran de connexion. |
| `KAJI_LDAP_URL` | vide (défaut) | Adresse de l'annuaire LDAP / Active Directory (`ldaps://hôte:636`) : active la connexion par annuaire. Vide : pas d'annuaire. Voir `docs/api/ldap.md`. |
| `KAJI_LDAP_START_TLS` | `false` | `true` avec une adresse `ldap://` : STARTTLS est négocié avant toute liaison. Sans `ldaps://` ni STARTTLS, la connexion est refusée (pas de mot de passe en clair). |
| `KAJI_LDAP_CA_FILE` | vide | Chemin d'une autorité privée de l'annuaire ; le certificat est toujours vérifié. |
| `KAJI_LDAP_TLS_SERVER_NAME` | vide | Nom que le certificat de l'annuaire doit porter quand l'adresse est une IP (sans DNS joignable) ; un nom DNS, jamais de joker. Vide : le nom de l'adresse. |
| `KAJI_LDAP_BASE_DN` | vide | Où chercher les personnes (obligatoire si l'annuaire est actif). |
| `KAJI_LDAP_BIND_DN` | vide | Compte de **lecture seule** qui retrouve l'entrée de la personne (obligatoire si l'annuaire est actif). |
| `KAJI_LDAP_BIND_PASSWORD` | vide | Mot de passe de ce compte de lecture ; reste dans `.env`, jamais renvoyé ni journalisé. |
| `KAJI_LDAP_USER_FILTER` | `(&(objectClass=person)(uid={username}))` | Filtre de recherche, qui contient `{username}` (Active Directory : `(&(objectClass=user)(sAMAccountName={username}))`). |
| `KAJI_LDAP_USERNAME_ATTR` | `uid` | Attribut qui porte l'identifiant (`sAMAccountName` pour Active Directory). |
| `KAJI_LDAP_AUTO_CREATE` | `false` | `true` : crée un compte neuf à la première connexion par l'annuaire ; sinon la personne doit déjà avoir un compte de Kaji. |
| `KAJI_LDAP_DEFAULT_ROLE` | `viewer` | Rôle d'un compte créé par l'annuaire : `viewer` ou `operator`, jamais administrateur (seulement par un groupe). |
| `KAJI_LDAP_ALLOW_ADMIN` | `true` | `false` : les administrateurs ne se connectent pas par l'annuaire (mot de passe local seulement). |
| `KAJI_LDAP_GROUPS_ATTR` | `memberOf` | Attribut de l'entrée qui liste les groupes de la personne (groupes directs seulement). |
| `KAJI_LDAP_ADMIN_GROUP` | vide | DN **exact** du groupe dont les membres sont administrateurs de Kaji (donc de Proxmox) ; vide : aucun rôle n'est modifié. |
| `KAJI_LDAP_OPERATOR_GROUP` | vide | DN exact du groupe dont les membres sont opérateurs. |
| `KAJI_LDAP_LABEL` | `Annuaire` | Texte de la case de l'écran de connexion. |
| `KAJI_WEBHOOK_ALLOW_PRIVATE` | `false` | Webhooks d'alerte, relais SMTP et GLPI contactés par Kaji : `false` = adresses publiques seulement (privées, CGNAT, ULA, boucle locale refusées ; nom DNS résolu avant l'envoi) ; `true` = réseau local permis (boucle locale toujours refusée). |
| `KAJI_TOKEN_CREATE_MAX_DAYS` | `365` (défaut) | Jetons Proxmox créés par l'administrateur depuis Kaji (page « Accès ») : **l'expiration est obligatoire** et au plus ce nombre de jours (`0` = facultative, déconseillé). |
| `KAJI_MAX_CONCURRENT_REQUESTS` | `100` (défaut) | Requêtes simultanées au plus ; au-delà, **503** immédiat au lieu d'un blocage (`docs/robustesse.md`). |
| `KAJI_SCHEDULER` | `true` (défaut) | Planificateur d'actions et alertes. **Une seule instance de Kaji** doit tourner, sinon actions et alertes sont doublées. |
| `KAJI_TRUST_PROXY` | laisse `false` | Le `docker-compose.yml` le règle déjà pour le conteneur. |
| `KAJI_AUDIT_RETENTION_DAYS` | `365` (défaut) | Conservation du journal d'audit de Kaji, en jours (`0` = indéfiniment). |
| `KAJI_AUDIT_FILE` | vide (défaut) | Copie de l'audit dans un fichier JSON (une ligne par événement, droits `600`) : chemin **absolu**, dans le volume `/data` si tu es dans Docker (`/data/audit.jsonl`). Voir `docs/api/audit-export.md`. |
| `KAJI_AUDIT_FILE_MAX_MB` | `10` (défaut) | Taille à partir de laquelle le fichier d'audit tourne (1 à 1024). |
| `KAJI_AUDIT_FILE_BACKUPS` | `10` (défaut) | Nombre d'anciens fichiers d'audit gardés (`0` = pas de rotation : le fichier grossit sans limite). |
| `KAJI_AUDIT_SYSLOG` | vide (défaut) | Envoi de l'audit à un serveur syslog : `udp://hôte:port` ou `tcp://hôte:port` (en clair : réseau de confiance seulement). Une valeur mal formée empêche Kaji de démarrer. |
| `KAJI_VERSION` | `latest` (défaut) | Version des **images publiées** (`install.sh --image`, § 3.2 bis) : `latest` ou une étiquette précise comme `v1.0.0-rc2` (recommandé). Sans effet si tu construis Kaji sur place. |
| `KAJI_UPDATE_CHECK` | `true` (défaut) | Recherche des nouvelles versions de Kaji sur GitHub (page « Mises à jour ») ; `false` coupe toute requête. Voir `docs/api/mise-a-jour-kaji.md`. |
| `KAJI_BIND` | `127.0.0.1` (défaut) | Interface d'écoute de nginx. `0.0.0.0` ouvre tout le réseau : seulement derrière le HTTPS de l'étape 5. |
| `KAJI_PORT` | `8080` (défaut) | Port de nginx. |

Les variables `KAJI_TLS_*` et `KAJI_HTTP_PORT` ne servent qu'à l'étape 5.

</details>

Toutes les options, commentées avec leur valeur par défaut, sont dans `.env.example` : une option s'active en retirant le `#`.

### 3.2 Démarrer (installation à la main)
<details>
<summary>Commandes Docker et lecture du résultat</summary>

```bash
docker compose up -d --build
docker compose ps                                # backend et web : « healthy » / « running »
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/api/health     # 200
```
Le premier démarrage construit les images (quelques minutes). Si `backend` redémarre en boucle : `docker compose logs backend` (cause la plus fréquente : `KAJI_SECRET_KEY` vide ou d'exemple).

**Ce que font ces commandes, et comment lire le résultat**
- `docker compose up -d --build` : **construit** les images (`--build`, quelques minutes la première fois) et **lance** les conteneurs en arrière-plan (`-d`). Elle ne bloque pas le terminal.
- `docker compose ps` : la liste des conteneurs. `backend` doit afficher `healthy` (ou `Up`) et `web` `Up` ; **`Restarting` veut dire un problème** : `docker compose logs backend` donne la raison dans ses dernières lignes (le plus souvent `KAJI_SECRET_KEY` vide).
- `docker compose logs -f backend` : suit le journal en direct (Ctrl+C pour arrêter de suivre, ça n'arrête pas Kaji).
- `docker compose stop` / `docker compose start` : arrête / relance Kaji **sans rien perdre**. `docker compose down` supprime les conteneurs **mais garde les données** (volume `kaji-data`) ; **`docker compose down -v` EFFACE la base** (comptes, connexions, audit) : ne le tape jamais sans sauvegarde (§ 7).
- Si tu as activé le HTTPS (§ 5), **ajoute `-f docker-compose.yml -f docker-compose.tls.yml` à chaque commande `docker compose`** (sinon Caddy s'arrête).
- Après un redémarrage de la machine, Kaji repart tout seul (Docker relance les conteneurs).

</details>

### 3.2 bis Sans compiler : les images publiées (`--image`)
`ghcr.io/ek8oxilive/kaji-backend` et `kaji-web` : publiques (sans compte), amd64 et arm64, **non signées** (`docs/signature.md`).
- ⚠️ **`--ref` ne choisit pas l'image** : sans réglage, `--image` tire `latest`, même avec `--ref`. Pour figer, ajoute à `.env` puis relance :
```bash
# conteneur créé par le script : d'abord pct enter <identifiant> (le script y est /root/install.sh)
echo 'KAJI_VERSION=v1.0.0-rc2' >> ~/kaji/.env
echo 'COMPOSE_FILE=docker-compose.yml:docker-compose.image.yml' >> ~/kaji/.env   # avec HTTPS : ajoute :docker-compose.tls.yml
sh install.sh --image --ref v1.0.0-rc2
```
- Installation à la main, sans script : mêmes lignes dans `.env`, puis `docker compose -f docker-compose.yml -f docker-compose.image.yml pull` et `docker compose -f docker-compose.yml -f docker-compose.image.yml up -d` (HTTPS : ajoute `-f docker-compose.tls.yml`). « not found » ou « denied » : pas d'image pour cette version.
- **Répète `--image` à chaque relance**, sinon Kaji est reconstruit depuis les sources. La ligne `COMPOSE_FILE` évite la même chose avec `docker compose` et les scripts de sauvegarde.
- Avec images **et** HTTPS, `tools/backup.sh` et `tools/restore.sh` écartent le fichier des images : lance-les précédés de `COMPOSE_FILE=docker-compose.yml:docker-compose.image.yml:docker-compose.tls.yml` (d'après le script, pas essayé).

### Ce qui a été essayé
- 2026-11-20 : `proxmox-create-ct.sh` (`--vmid`, `--pool`) sur Proxmox VE 9.1 ; `install.sh` dans ce conteneur Debian 12 (Docker installé par le script, HTTPS) et sur Arch Linux avec Docker.
- 2026-12-01, un poste Arch, sans HTTPS : `install.sh --local --image --ref v1.0.0-rc2` (a bien tiré `latest`), figeage ci-dessus, relance, sauvegarde et restauration avec les images gardées.
- **Pas essayés** : Ubuntu, Proxmox VE 8, `--ip`, `--ref` et `--image` par `proxmox-create-ct.sh`, images avec HTTPS.

### 3.3 Créer le compte administrateur
Ouvre l'adresse affichée (sans HTTPS : **http://127.0.0.1:8080** sur la machine de Kaji, ou depuis ton poste par `ssh -L 8080:127.0.0.1:8080 <utilisateur>@<machine>`). Nom, mot de passe (**12 caractères au moins**) et jeton `KAJI_SETUP_TOKEN`, qui ne sert qu'une fois. 5 essais ratés en 5 minutes bloquent la page un moment.

## 4. Connecter Kaji à Proxmox
Page **« Connexions »** : un guide en 3 étapes s'ouvre tant qu'aucun cluster n'est enregistré (commandes à copier, bouton qui pré-remplit `kaji@pve`, `kaji`, 8006).

| Champ | Valeur |
|---|---|
| Nom | libre |
| Hôte | adresse ou nom d'un nœud (sans `https://` ni chemin) |
| Port | `8006` |
| Utilisateur | `kaji@pve` |
| ID du token | `kaji` (la partie après le `!`) |
| Secret du token | celui de l'étape 2 (Kaji ne le renvoie jamais) |
| Vérifier le certificat SSL | laisse décoché (certificat auto-signé de Proxmox), puis **épingle** le certificat (ci-dessous) |

**Épingler le certificat de Proxmox** (recommandé) : le certificat par défaut de Proxmox n'est signé par aucune autorité publique. Sur la connexion, « Épingler le certificat… » affiche l'empreinte SHA-256 vue par Kaji. **Compare-la** à celle du nœud (`openssl x509 -fingerprint -sha256 -noout -in /etc/pve/local/pve-ssl.pem` sur le nœud), coche la case et confirme. Kaji n'accepte alors **que ce certificat** (voir `docs/api/connexions-tls.md`). Clique ensuite « Tester » (ou « Tester la connexion » dans le formulaire) : la connexion doit répondre.

Ouvre la page **« Accès »** : elle liste les droits du jeton par fonction (étape 2.2). Un `missing` n'est pas une erreur : c'est une fonction que tu n'as pas (encore) autorisée.

## 5. HTTPS
Nécessaire dès qu'on ouvre Kaji depuis un autre poste. Caddy, avec sa propre autorité de certification. **Les scripts l'activent** quand ils ont une adresse ; il reste à installer le certificat sur ton poste.
- Conteneur créé par le script : sur le nœud, `pct pull <identifiant> /root/kaji/caddy-root.crt caddy-root.crt`, puis copie le fichier sur ton poste (le conteneur n'a pas de mot de passe : pas de `scp` direct).
- Autre machine : `scp <utilisateur>@<adresse de Kaji>:~/kaji/caddy-root.crt .`
- Pour tes propres commandes `docker compose`, ajoute à `.env` : `COMPOSE_FILE=docker-compose.yml:docker-compose.tls.yml`. **Sans les deux fichiers, une mise à jour à la main coupe le HTTPS** (502).

<details>
<summary>L'activer à la main (installation locale ou manuelle)</summary>

```bash
# Dans .env :
#   KAJI_COOKIE_SECURE=true
#   KAJI_TLS_SITE=192.168.1.10      ← l'adresse par laquelle tu ouvres Kaji, SANS port
#   KAJI_TLS_NAME=kaji.home         ← facultatif : un nom DNS local en plus ; doit différer de KAJI_TLS_SITE
#   KAJI_BIND=127.0.0.1
#   COMPOSE_FILE=docker-compose.yml:docker-compose.tls.yml
docker compose down                  # le réseau Docker change de sous-réseau : il doit être recréé
docker compose -f docker-compose.yml -f docker-compose.tls.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.tls.yml cp tls:/data/caddy/pki/authorities/local/root.crt ./caddy-root.crt
```
Facultatif : `KAJI_TLS_PORT` (443), `KAJI_HTTP_PORT` (80, redirection vers HTTPS), `KAJI_TLS_BIND` (`0.0.0.0`). Garde l'accès local tant que le HTTPS n'est pas vérifié. Avec Tailscale, `tailscale serve` remplace Caddy.

</details>

<details>
<summary>Installer caddy-root.crt (Windows, macOS, Linux, Firefox)</summary>

**Installer `caddy-root.crt` sur ton poste** (la machine qui ouvre Kaji, pas la machine de Kaji). Récupère d'abord le fichier : `scp <utilisateur>@<adresse de Kaji>:~/kaji/caddy-root.crt .` (ou copie son contenu dans un fichier du même nom). C'est un certificat **public** (pas un secret) ; **n'installe jamais** un certificat d'autorité reçu d'une source que tu ne connais pas.
- **Windows** : double-clique le fichier → « Installer le certificat… » → « Ordinateur local » → « Placer tous les certificats dans le magasin suivant » → **« Autorités de certification racines de confiance »** → Terminer. Ou, dans un PowerShell **administrateur** : `certutil -addstore -f Root caddy-root.crt`. Redémarre le navigateur.
- **macOS** : `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain caddy-root.crt`, puis redémarre le navigateur.
- **Linux** (Debian / Ubuntu) : `sudo cp caddy-root.crt /usr/local/share/ca-certificates/caddy-root.crt && sudo update-ca-certificates`. Chrome et Chromium lisent leur propre magasin : Paramètres → Confidentialité et sécurité → Sécurité → Gérer les certificats → **Autorités** → Importer.
- **Firefox** (tous systèmes, il a son propre magasin) : Paramètres → Vie privée et sécurité → Certificats → « Afficher les certificats… » → **Autorités** → Importer → coche « Confirmer cette AC pour identifier des sites web ».

</details>

Vérifie : `https://<adresse>` s'ouvre sans avertissement ; sinon le certificat n'est pas dans le bon magasin, ou l'adresse n'est ni `KAJI_TLS_SITE` ni `KAJI_TLS_NAME`. Sauvegarde aussi le volume `caddy-data` (le perdre oblige à réinstaller le certificat partout). Formulaire de connexion qui revient **sans message** : cookie `Secure` refusé en HTTP ; passe en HTTPS (en dernier recours, réseau de confiance seulement : `KAJI_COOKIE_SECURE=false`).

## 6. Vérifier
- Le tableau de bord liste les nœuds et les machines ; « Tester » répond et le certificat est épinglé.
- Page « Accès » : les fonctions voulues sont à `ok`.
- Une écriture **réversible** sur une machine jetable (démarrer puis arrêter, droit `VM.PowerMgmt`), puis `https://<adresse>/api/audit` : l'action y figure avec l'identité Proxmox utilisée (`pve_identity`), sans secret.

## 7. Sauvegarde : la base ET la clé, ensemble
La base (volume Docker `kaji-data`) contient les **jetons Proxmox et les adresses de webhook chiffrés** avec `KAJI_SECRET_KEY`, les comptes de Kaji et leurs rôles, les actions planifiées, les règles d'alerte et l'audit. **L'une sans l'autre est inutilisable.** La clé est dans `.env`, pas dans la base : sauvegarde les deux, **séparément et en lieu sûr** (gestionnaire de mots de passe pour `.env`).
```bash
tools/backup.sh /chemin/sûr/sauvegardes      # base cohérente, Kaji reste en marche ; la copie est relue avec la clé (jetons et webhooks déchiffrés)
cp .env /chemin/sûr/kaji.env                 # la clé, à part ; note aussi l'empreinte de la clé affichée par le script
```
Dans un conteneur créé par le script : `pct enter <identifiant>`, puis `cd /root/kaji`. Avant la création du premier compte, le contrôle répond « ÉCHEC » (aucun administrateur) : normal.

**Restauration**, sur une machine installée comme à l'étape 3 : remets le **même** `.env`, puis :
```bash
tools/restore.sh /chemin/sûr/sauvegardes/kaji-AAAAMMJJ-HHMMSS.db      # demande de taper RESTAURER, refuse une sauvegarde illisible avec cette clé
```
Le script contrôle ensuite la base (`verify`) ; termine par un essai à la main : connexion à Kaji, page « Connexions » → « Tester », webhooks d'alerte présents. Détails, contrôle d'une sauvegarde et méthode de secours (copie du volume) : `docs/deploiement.md`.

> **Rejeu par un tiers** déclaré validé par le propriétaire (#461, 2026-12-23), sans compte rendu joint (#429, sauvegarde et restauration, fermé le 2026-12-01). La sauvegarde, la restauration et le refus avec la mauvaise clé ont été **essayés avec le vrai Docker** (`tools/essai_docker.sh`). Si une étape échoue chez toi, ouvre un ticket avec le message obtenu.

## 8. Mettre à jour
**Sauvegarde d'abord** (§ 7), puis relance le script ; `.env` et données sont gardés :
```bash
sh /root/install.sh                 # conteneur créé par le script (après pct enter <identifiant>)
sh install.sh                       # autre machine (même --dir qu'à l'installation)
```
Installation figée : ajoute `--ref <nouvelle étiquette>`. Images publiées : ajoute `--image` et change `KAJI_VERSION` (§ 3.2 bis).

<details>
<summary>Installation à la main</summary>

```bash
git pull                     # ou : git fetch --tags && git checkout <nouvelle étiquette>
docker compose up -d --build  # HTTPS sans COMPOSE_FILE dans .env : -f docker-compose.yml -f docker-compose.tls.yml
docker compose exec backend python -m app.migrations status
```

</details>

Les migrations s'exécutent au démarrage, **après une copie de la base** (`kaji.db.bak-vN-…`, 5 gardées). Elles ne se défont pas : pour redescendre de version, restaure la sauvegarde d'avant la mise à jour.

## 9. Dépannage rapide
| Symptôme | Cause probable |
|---|---|
| `backend` redémarre en boucle | `KAJI_SECRET_KEY` vide ou valant `changeme` : `docker compose logs backend` |
| Le formulaire de connexion revient sans message | cookie `Secure` refusé en HTTP : étape 5 |
| « Droits insuffisants pour cette opération » | droit absent du jeton : page « Accès », étape 2.2 (et le rôle doit aller à l'utilisateur **et** au jeton) |
| « Tester » échoue sur une connexion | adresse ou port injoignables depuis la machine de Kaji, certificat épinglé qui a changé (réépingler), ou mauvais secret de jeton |
| `ERR_SSL_PROTOCOL_ERROR` en ouvrant par un nom | le nom doit être dans `KAJI_TLS_NAME` (ou être l'adresse de `KAJI_TLS_SITE`) |
| Console web refusée | ouverte par un autre nom que celui du certificat, ou rôle autre qu'administrateur de Kaji |
| Mot de passe perdu | sur le serveur : `docker compose exec backend python -m app.admin_cli reset-password --user <nom>` (les sessions du compte sont révoquées) |
| Actions ou alertes en double | deux instances de Kaji tournent : n'en garde qu'une (ou `KAJI_SCHEDULER=false` sur l'autre) |

## 10. Pour aller plus loin
- `docs/deploiement.md` : détails Docker, limiteur de connexions derrière un proxy, ce que fait (et ne fait pas) la configuration.
- `docs/images-et-versions.md` : images de base épinglées, mise à jour des empreintes, nommage et publication des versions.
- `docs/runbook.md` : exploitation au quotidien (supervision, rotation des secrets, restauration, mise à jour, incidents).
- `docs/securite.md` : revue de sécurité, ce qui est vérifié, ce qui reste à décider.
- `docs/statut-fonctions.md` : quelles fonctions sont « validées en réel » et lesquelles sont « expérimentales ».
- `docs/cadrage-prod-entreprise.md` : ce qui sépare ce lab d'une production en entreprise.
- **Signaler un problème** : un ticket sur le dépôt. **Une faille de sécurité** : pas de ticket public, suis `SECURITY.md` (signalement privé). L'historique des versions est dans `CHANGELOG.md`.
