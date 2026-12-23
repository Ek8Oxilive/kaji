# Système d'un nœud (M11, lecture seule)

Deux routes, toutes protégées par la session Kaji. Aucune écriture : Kaji n'envoie que des `GET` à Proxmox.

## `GET /api/connections/{id}/nodes/{node}/system`
Rubriques lues en parallèle : `status`, `time`, `dns`, `services`, `updates`, `versions`, `repositories`, `certificates`, `disks`, `subscription`.
Chacune vaut `{ "state": "ok" | "forbidden" | "error", "data": … }` : un droit manquant (`forbidden`) n'empêche pas les autres.
`502` seulement si **toutes** les rubriques échouent (Proxmox injoignable).

| Rubrique | Proxmox | Droit nécessaire |
|---|---|---|
| status, time, dns, services, versions, repositories, certificates, disks, subscription | `/nodes/{n}/status`, `time`, `dns`, `services`, `apt/versions`, `apt/repositories`, `certificates/info`, `disks/list`, `subscription` | `Sys.Audit` |
| updates | `/nodes/{n}/apt/update` | **`Sys.Modify`** (exigé par Proxmox même pour lire la liste) |

Garde-fous : champs en liste blanche, textes bornés, noms de service et de disque validés (`fullmatch`). Les certificats sont renvoyés **sans leur PEM** ;
l'abonnement ne montre que son état (ni clé, ni identifiant de serveur) ; les numéros de série des disques ne sont pas repris.

## `GET /api/connections/{id}/nodes/{node}/syslog?limit=100&since=AAAA-MM-JJ`
Fin du journal système : `{ "lines": [{ "n": 1, "text": "…" }], "total": … }`. `limit` de 1 à 500, `since` ancré `^AAAA-MM-JJ$`. Sans `since`, Kaji lit `/nodes/{node}/journal?lastentries=limit` (lecture par la fin ; `total` vaut `null`, `n` numérote les lignes rendues). Avec `since`, il lit `/syslog` (d’abord le `total`, puis les dernières lignes). `/syslog` sans date part du début du journal et dépassait le délai (504) sur un nœud actif depuis des mois.
Droit `Sys.Syslog` ; sans lui : `502 « Droits insuffisants pour cette opération »`.

## Droits de Kaji (page Accès)
Deux fonctions ajoutées : `node-syslog` (`Sys.Syslog` sur `/nodes`) et `node-updates` (`Sys.Modify` sur `/nodes`), avec leur commande `pveum` à copier.
Attention : `Sys.Modify` autorise aussi des modifications du nœud ; ne l'accorde que si tu veux voir les mises à jour dans Kaji.

## `POST /api/connections/{id}/nodes/{node}/services/{service}/{action}` (écriture)
`action` : `start`, `stop`, `restart`, `reload`. Corps : `{ "confirm": true, "type_name": "…" }`. Réponse `202 {upid, node}` (tâche Proxmox à suivre).
Droit `Sys.Modify` sur `/nodes` (fonction `node-services` de la page Accès). Garde-fous, **vérifiés côté serveur** avant tout appel à Proxmox, et audités (succès, refus, erreur) :

| Règle | Réponse |
|---|---|
| Service hors liste blanche (`chrony`, `cron`, `ksmtuned`, `postfix`, `pvefw-logger`, `pveproxy`, `pvedaemon`, `pvestatd`, `pvescheduler`, `pve-firewall`, `proxmox-firewall`, `pve-ha-crm`, `pve-ha-lrm`, `sshd`, `lxcfs`, `pve-lxc-syscalld`, `qmeventd`, `systemd-journald`, `spiceproxy`, `corosync`, `pve-cluster`) | 404 |
| Nom de service ou de nœud mal formé (motif ancré) | 422 |
| `stop` de `corosync`, `pve-cluster`, `pveproxy`, `pvedaemon`, `sshd`, `systemd-journald`, `lxcfs` : jamais depuis Kaji | 422 |
| `stop`, `restart`, `reload` sans `confirm: true` (`start` n'en a pas besoin) | 400 |
| `restart` ou `reload` de `corosync` / `pve-cluster` sans `type_name` égal au nom du service | 400 |

`GET …/system` ajoute par service : `manageable`, `risk` (`normal`, `sensitive`, `vital`), `stoppable`.

## Redémarrer / éteindre un nœud (écriture)
Droit `Sys.PowerMgmt` sur `/nodes` (fonction `node-power`).

`GET …/nodes/{node}/power` (lecture seule) : conséquences lues auprès de Proxmox : `running_guests`, `protected_running`, `quorum_loss`, `nodes_online_after`.

`POST …/nodes/{node}/power` — `{ "action": "reboot" | "shutdown", "confirm": true, "type_name": "<nœud>", "accept_guests": false, "accept_quorum_loss": false }` → `202 {node, action}` (Proxmox ne renvoie pas de tâche). Garde-fous serveur, audités :

| Règle | Réponse |
|---|---|
| État du cluster illisible (fail closed) | 502 |
| Nœud inconnu / déjà hors ligne | 404 / 409 |
| Pas de `confirm` ou `type_name` ≠ nom exact du nœud | 400 |
| Machine **protégée** (`KAJI_PROTECTED_VMIDS`) en marche sur le nœud : jamais, même avec les acceptations | 422 |
| Machines en marche sans `accept_guests` | 409 |
| Les nœuds restants perdraient le quorum (`nœuds restants × 2 ≤ total`) sans `accept_quorum_loss` | 409 |

## `POST /api/connections/{id}/nodes/{node}/apt/update` (écriture légère)
Lance `apt update` sur le nœud (actualise la liste des paquets) : `202 {upid, node}`. Droit `Sys.Modify`. Aucun paramètre n'est transmis
à Proxmox (ni `notify`, ni `quiet`), aucune confirmation (l'index change, pas les paquets installés), audité (`apt-refresh`).

**L'installation des mises à jour n'est pas faite par Kaji** : l'API de Proxmox n'a pas de route d'installation (l'interface native
ouvre un terminal qui lance `apt dist-upgrade`). Kaji affiche la commande à copier dans la console du nœud. Une route `…/apt/upgrade`
n'existe volontairement pas (test).

## DNS, fichier hosts, fuseau horaire (écriture)
Droit `Sys.Modify` (fonction `node-config` de la page Accès). Audités (`node-dns`, `node-hosts`, `node-timezone`) ; le contenu du fichier hosts n'entre jamais dans l'audit ni dans une erreur.

| Route | Corps | Garde-fous |
|---|---|---|
| `PUT …/nodes/{n}/dns` | `{search, servers: [1 à 3 IP], confirm}` | `confirm` ; domaine valide ; adresses IP valides, sans doublon ; au moins un serveur |
| `GET …/nodes/{n}/hosts` | — | `{content, digest}` (lecture seule) |
| `PUT …/nodes/{n}/hosts` | `{content, digest, confirm}` | `confirm` ; **digest** de 40 hexa lu juste avant (**relu avant l'écriture : un fichier modifié depuis ta lecture donne un 409 « digest périmé », sans écriture** ; si Proxmox signale lui-même la modification entre la relecture et l'écriture, c'est aussi un 409, plus un 502) ; 8 Ko au plus ; ni octet nul ni retour chariot ; chaque ligne = IP valide + noms valides ; **`localhost` conservé** ; **une ligne non locale pour le nœud lui-même** (sinon `pve-cluster` ne démarre plus) |
| `PUT …/nodes/{n}/time` | `{timezone}` | forme `Zone/Ville` contrôlée (Proxmox valide ensuite l'existence) |

Le firmware n'a pas de route dans l'API de Proxmox 9.1.9 (`GET /nodes/{n}/firmware` → 501) : il ne peut pas être géré par Kaji.

## Certificat personnalisé (écriture)
Droit `Sys.Modify` (fonction `node-certs` de la page Accès). Audités (`node-cert-install`, `node-cert-remove`). **La clé privée n'est jamais stockée, journalisée, auditée, renvoyée ni reprise dans une erreur** (`SecretStr`, messages fixes, testé sur les réponses, l'audit et les erreurs de validation).

| Route | Corps | Garde-fous |
|---|---|---|
| `POST …/nodes/{n}/certificates/custom/check` | `{certificates, key}` | contrôle **local**, aucun appel à Proxmox : résumé (sujet, émetteur, expiration, SAN, empreinte SHA-256, type de clé) |
| `PUT …/nodes/{n}/certificates/custom` | `{certificates, key, confirm, restart (défaut oui), replace_existing}` | `confirm` ; 1 à 6 blocs `CERTIFICATE` seulement (32 Ko), clé non chiffrée RSA ≥ 2048 ou EC (8 Ko) **qui correspond au premier certificat** ; ni expiré ni pas encore valide ; un certificat personnalisé déjà présent n'est écrasé qu'avec `replace_existing` ; **auto-signé refusé si la connexion vérifie le TLS** (Kaji perdrait l'accès) ; état des certificats illisible → 502 |
| `DELETE …/nodes/{n}/certificates/custom?confirm=true&restart=` | — | `confirm` ; 409 s'il n'y a pas de certificat personnalisé ; refusé si la connexion vérifie le TLS (retour à l'auto-signé de Proxmox) |

ACME (compte, plugin, commande) : lot suivant.

## Dépôts apt (écriture)
Droit `Sys.Modify` (fonction `node-repos` de la page Accès). Audités (`apt-repo-toggle`, `apt-repo-add`). `GET …/system` donne maintenant, par dépôt, sa position `index` **dans le fichier chez Proxmox**, et `digest` (empreinte commune des fichiers, 64 hexadécimaux) ; chaque `standard` porte `handle`, `description` et `status` (`null` : pas configuré, `0` : configuré mais désactivé, `1` : actif).

| Route | Corps | Garde-fous |
|---|---|---|
| `PUT …/nodes/{n}/apt/repositories` | `{path, index, enabled, digest, confirm, accept_risk}` | `confirm` ; `digest` égal à celui relu chez Proxmox au moment de l'action (409 si la configuration a changé) ; `path` sous `/etc/apt/` sans `..` ni `//`, **présent dans les fichiers lus** ; dépôt déjà dans cet état : 409 |
| `POST …/nodes/{n}/apt/repositories` | `{handle, digest, confirm, accept_risk}` | idem ; `handle` parmi les dépôts standard **non encore configurés** (déjà configuré : 409, il faut l'activer) |

`accept_risk` est exigé (409 avec la liste des raisons) pour : activer ou ajouter un dépôt *enterprise* **sans abonnement actif** (apt répondrait 401 et les mises à jour échoueraient) ; ajouter un dépôt de **test** ; **désactiver le dernier** dépôt Proxmox ou le dernier dépôt Debian actif. Abonnement illisible = « sans abonnement » ; dépôts illisibles : 502, rien n'est écrit.

## ACME : certificats automatiques (écriture)
Droit `Sys.Modify` sur `/nodes` **et** sur `/` (fonction `acme` de la page Accès). Audités (`acme-account-create`, `acme-account-delete`, `acme-config`, `acme-order`, `acme-renew`). **Ces opérations contactent une autorité extérieure (Let's Encrypt)** : l'adresse de contact lui est transmise, ses conditions d'utilisation doivent être acceptées, et une commande en production est limitée en nombre. L'interface propose l'annuaire de **test (staging)** par défaut ; son certificat n'est pas approuvé.

| Route | Corps | Garde-fous |
|---|---|---|
| `GET …/nodes/{n}/acme` | — | `accounts`, `directories`, `tos`, `plugins` (**sans leurs données** : un plugin DNS porte un jeton d'API), `config` ; rubriques indépendantes |
| `POST …/acme/accounts` | `{name, contact, directory, accept_tos, confirm}` | `accept_tos` + `confirm` ; adresse valide ; annuaire **parmi ceux de Proxmox** (https) ; nom libre ; les conditions envoyées sont **celles lues chez Proxmox**, jamais celles du client ; pas de champ EAB |
| `POST …/acme/accounts/{name}/delete` | `{confirm, type_name}` | nom retapé ; refusé si un nœud du cluster utilise le compte (état illisible = refus) ; irréversible chez l'autorité |
| `PUT …/nodes/{n}/acme/config` | `{account, domains: [{domain, plugin}] (1 à 5), digest, confirm}` | compte existant ; domaine valide sans doublon ; `*.` exige un plugin DNS ; plugin connu ; digest périmé → 409 ; **seuls** `acme`, `acmedomain0..4` (et `delete` des emplacements en trop) sont écrits |
| `POST …/nodes/{n}/acme/order` · `…/renew` | `{confirm, replace_existing}` | nœud configuré ; annuaire du compte lisible ; **annuaire de test refusé si la connexion vérifie le TLS** (Kaji perdrait l'accès) ; certificat personnalisé déjà présent : `replace_existing` explicite (commande seulement : le renouvellement ne force jamais) |

Les **plugins DNS** (création, modification, suppression) ne sont pas gérés ici (ils portent des secrets d'API) : à faire dans Proxmox.
