# Mise à jour du cluster, nœud par nœud

Page « Mises à jour » (`#/updates`), carte « Mise à jour du cluster » (dès deux nœuds). **Expérimentale : jamais essayée sur un vrai cluster.**

## Ce qui n'est pas automatique
L'API de Proxmox **n'installe aucun paquet** : un jeton peut actualiser la liste (`Sys.Modify`) et redémarrer un nœud (`Sys.PowerMgmt`), pas lancer
`apt dist-upgrade`. La seule voie est le terminal `pveupgrade` réservé à `root@pam` (`mises-a-jour.md`). Kaji n'y tape rien à ta place : à chaque nœud, il
s'arrête, tu lances la mise à jour dans ce terminal, tu cliques « Mise à jour terminée : continuer ». Le « 1 clic » couvre tout le reste.

## Déroulé d'un nœud
1. Santé : quorum, tous les nœuds en ligne, HA sans erreur, Ceph `HEALTH_OK` (s'il est installé).
2. `apt update`. Rien à installer et aucun redémarrage conseillé : nœud passé.
3. Mode maintenance (`maintenance.md`) : les machines partent ailleurs (conteneurs en marche : redémarrage). Un nœud **témoin** n'a pas de machine : étape sautée.
4. Toutes les machines du nœud doivent être arrêtées, puis **pause** : mise à jour dans le terminal.
5. `apt update` à nouveau : s'il reste un paquet, pas de redémarrage.
6. Santé et nœud vide revérifiés, redémarrage, retour attendu (20 min au plus), santé à nouveau (30 min au plus).
7. Retour des machines, puis nœud suivant.

Ordre : témoin, autres nœuds par nom, puis **le nœud qui porte Kaji** (machine de `KAJI_PROTECTED_VMIDS` en marche). Arrivé là, Kaji s'arrête : migre son
conteneur à la main vers un nœud déjà mis à jour (Kaji redémarre), puis « Reprendre ». Il n'est pas remis automatiquement à sa place.

Les règles HA `node-affinity` qui bloquent le vidage sont mises de côté puis remises par le mode maintenance (`maintenance.md`) ; les vérifications préalables
les annoncent (`ha_rules_off`, `ha_rules_restrict`). « Arrêter maintenant » les laisse en attente : un bandeau le dit.

## Vérifications préalables
Bloquent sans dérogation : quorum, nœud hors ligne, Ceph non sain ou illisible, HA en erreur, sauvegarde ou migration en cours, droits `Sys.Modify` /
`Sys.PowerMgmt` manquants, maintenance déjà ouverte, machine en marche impossible à déplacer, machine en marche sur un témoin, un seul nœud, perte de quorum
avec la HA. Bloquent **sauf acceptation** : sauvegarde de plus de 7 jours ou invérifiable (`backups`), perte de quorum sans HA pendant le redémarrage, donc
tout cluster à 2 nœuds sans QDevice (`quorum_loss` ; le QDevice n'est pas lu), `KAJI_PROTECTED_VMIDS` vide (`kaji_outside`).

## Arrêt et reprise
« Arrêter maintenant » (sans confirmation) : plus aucune demande n'est envoyée à Proxmox. Une migration ou un redémarrage **déjà lancé se termine seul**
(Kaji ne l'annule pas), et les machines déjà parties ne sont pas remises (reprendre, ou le faire depuis le mode maintenance). Après une erreur, un arrêt ou un
redémarrage de Kaji, rien ne repart seul : « Reprendre » continue à l'étape atteinte. Une demande de redémarrage est mémorisée **avant** d'être envoyée et
n'est **jamais renvoyée** tant qu'on ne sait pas si elle est partie : redémarre alors le nœud toi-même, puis reprends.

## API (`/api/connections/{id}/cluster-update`, écritures réservées aux administrateurs)
| Route | Effet |
| --- | --- |
| `GET` | `{run}` : `status` (`running`, `waiting`, `ok`, `stopped`, `failed`, `interrupted`), `wait` (`upgrade`, `kaji`), `error_code`, `nodes[].step` |
| `GET /checks?backup_days=7` | `{name, nodes, checks}` ; `checks[]` : `{code, level, node, detail, accept}` ; aucune écriture |
| `POST` | `{nodes, accept, confirm: true, type_name: "<nom de la connexion>"}` ; 409 si une vérification bloque ou si une mise à jour est ouverte |
| `POST /{run}/continue` | `{confirm: true}` : après le terminal, après avoir déplacé Kaji, ou pour reprendre |
| `POST /{run}/stop` | arrêt immédiat |
| `POST /{run}/close` | `{confirm: true}` : abandonner ou ranger (refusé si elle tourne) |

Audit : `cluster-update`, `cluster-update-apt`, `cluster-update-reboot`, `cluster-update-stop`, plus les lignes du mode maintenance.
État en base : table `cluster_updates` (nouvelle table, aucune migration).

## Limites
- Kaji ne pose pas le drapeau Ceph `noout` : pendant le redémarrage, Ceph peut commencer à rééquilibrer si le nœud tarde.
- La mise à jour tourne dans le processus de Kaji avec l'identité de la personne qui l'a lancée ou reprise ; un redémarrage de Kaji l'interrompt.
- Les machines hors mode maintenance (passthrough, disques non migrables) doivent être arrêtées avant.
