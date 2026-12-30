# Journal des tâches (lecture seule)

| Route | Rôle |
|---|---|
| `GET /api/connections/{id}/tasks` | **Liste** des tâches de tous les nœuds en ligne (ou d'un seul), fusionnées et triées, les plus récentes d'abord |
| `GET /api/connections/{id}/tasks/{node}/{upid}` | État d'une tâche (existant, jalon M2) |
| `GET /api/connections/{id}/tasks/{node}/{upid}/log?start=&limit=` | Journal d'une tâche, par morceaux (existant, jalon M2) |

Lecture seule : **aucune écriture** (Kaji n'annule ni ne supprime aucune tâche). Droit Proxmox : `Sys.Audit` sur `/nodes` (déjà accordé).

## Liste (`GET …/tasks`)

Paramètres (tous facultatifs, validés ; une valeur invalide donne **422** et rien n'est envoyé à Proxmox) :

| Paramètre | Sens |
|---|---|
| `node` | Un seul nœud ; sinon tous les nœuds **en ligne** (32 au plus) |
| `limit` | 1 à 500 (défaut 100) : les plus récentes, **tous nœuds confondus** (chaque nœud en fournit `limit`, puis la fusion garde les `limit` plus récentes, sans doublon d'UPID) |
| `errors` | Seulement les tâches dont l'état n'est pas « OK » (échecs **et avertissements**, comme Proxmox) |
| `running` | Seulement les tâches en cours |
| `vmid` | Une machine (100 à 999999999) |
| `type` | Un type de tâche (`qmstart`, `vzdump`…) : `^[a-z0-9_]{1,40}$` |

Réponse : `{"tasks": [...], "failed": [{"node", "reason"}]}`.

| Champ d'une tâche | Sens |
|---|---|
| `upid`, `node`, `type`, `id`, `user`, `token` | Tels que Proxmox les donne (`id` toujours en texte ; une valeur absente ou d'un autre type devient `null`) |
| `start`, `end`, `duration` | ISO 8601 UTC ; `end` et `duration` sont `null` pour une tâche en cours |
| `state` | `running`, `ok`, `warning` (« WARNINGS: n », réussie avec avertissements) ou `error` |
| `status_text` | Message d'état d'une tâche **non réussie** (borné à 200 caractères), sinon `null` |
| `by_kaji` | `true` si la tâche a été lancée par le **jeton de cette connexion** : même utilisateur **et** même nom de jeton |
| `kaji_user` | Compte de Kaji qui a **lancé** la tâche, ou `null` si Kaji ne le sait pas (voir « Auteur ») |
| `scheduled` | `true` si la tâche vient d'une action planifiée ; `kaji_user` est alors le créateur de la planification |

Pour une tâche **active**, Proxmox renvoie `user` = « compte!jeton » sans `tokenid` (il ne découpe que les tâches archivées) : Kaji fait le découpage.

### Auteur (`app/taskauthor.py`)
Proxmox ne connaît que le jeton, le même pour tous. Le compte est retrouvé dans le **journal d'audit de Kaji** par l'UPID exact et la connexion, sans appel à Proxmox.
- Celui qui **arrête** une tâche n'en devient pas l'auteur (`task-stop` est écarté) ; la première ligne d'audit qui porte l'UPID l'emporte.
- **Droits** : le journal d'audit est réservé aux administrateurs, donc seul un administrateur voit tous les noms ; un opérateur ou un lecteur ne voit que **le sien** (les autres tâches gardent l'utilisateur Proxmox).
- Action planifiée : `scheduled`, avec le créateur de la planification si elle existe encore ; le nom apparaît à la fin du suivi (15 s au plus après le lancement).
- **Sans nom** (jamais deviné) : tâche lancée dans Proxmox ; tâches créées par Proxmox lui-même (HA, sauvegardes programmées, réplication, tâches filles d'un « tout démarrer / arrêter / migrer » : seule la tâche principale est nommée) ;
  changement de disque ou d'option fait par un appel de Proxmox sans UPID ; audit purgé (`KAJI_AUDIT_RETENTION_DAYS`) ; consoles, actions groupées d'un nœud, réseau, SDN, agrandissement de disque et planifications lancés **avant** cette version (leur UPID n'était pas noté).

Règles de prudence :
- **Constaté en réel** : par défaut, Proxmox ne renvoie que les tâches **archivées** (terminées) ; Kaji demande donc `source=all`
  (ou `source=active` pour le filtre « en cours »), sinon les tâches en cours seraient absentes. Une tâche active a le statut
  **`RUNNING`** et pas d'heure de fin.
- Une tâche qui a une heure de fin sans état lisible est `error`, **jamais `ok` par défaut**. Un état `RUNNING` avec une fin est aussi `error`.
- Une entrée dont l'UPID est absent ou de forme inattendue est ignorée (elle ne peut pas servir à lire un journal).
- **Un nœud en échec n'empêche pas les autres** : il est listé dans `failed`. Si **aucun** nœud ne répond, l'erreur est renvoyée
  (pas une liste vide trompeuse) ; aucun nœud en ligne : **503**.
- Aucun secret : les messages d'état sont du texte libre de Proxmox, borné, affiché sans interprétation.

## Page « Tâches »

Tableau (état en toutes lettres, tâche en français, machine nommée, nœud, auteur : compte de Kaji puis utilisateur Proxmox en discret, sinon utilisateur Proxmox avec la mention **Kaji** pour son jeton ; début, durée), filtres
(état, nœud, nombre, recherche), rafraîchissement toutes les 3 s tant qu'une tâche est en cours (15 s sinon). Un clic ouvre un **tiroir**
avec l'état et le **journal**, lu par morceaux de 1000 lignes (20 000 au plus) et **suivi en direct** tant que la tâche tourne.
Le filtre « Échecs » exclut les avertissements (que Proxmox compte comme « pas OK »).

## Validé en réel, et ce qui ne l'a pas été

Validé sur un vrai cluster (lecture seule, et des conteneurs jetables du bac à sable, supprimés ensuite) : la liste sur les deux nœuds,
les quatre états (dont **En cours** pour une tâche active, `RUNNING`), les filtres, le badge **Kaji**, les noms de machines, le tiroir
d'une tâche terminée (journal complet jusqu'à `TASK WARNINGS: 1`) et d'une tâche en cours (« Journal suivi en direct »).

**Non validé en réel** : le suivi en direct d'une tâche **jusqu'à sa fin** depuis le tiroir (la tâche de test avait déjà fini quand je
l'ai ouverte) ; un nœud qui ne répond pas (le cas est testé sur le faux Proxmox) ; plus de 500 tâches ; un journal de plus de 20 000
lignes ; l'écran étroit.

## Onglet « Tâches » d'une machine
L'onglet utilise `GET /api/connections/{id}/tasks?vmid=<id>&limit=250` (tous les nœuds : la machine a pu migrer). L'interface masque par défaut les tâches de console (`vncproxy`, `termproxy`, `spiceproxy`, `vncshell`, `spiceshell`), qui représentaient près de la moitié de l'historique constaté en réel ; une case permet de les afficher. Aucune route nouvelle.

## Arrêter une tâche en cours (lot #310)
> **Validé en réel le 2026-11-12** (voir plus bas). Fichiers : `routers/task_stop.py`, `taskstopspec.py`, `tests/test_task_stop.py`, bouton dans `components/TaskDrawer.tsx`.

`DELETE /api/connections/{id}/tasks/{node}/{upid}?confirm=true` → `GET …/tasks/{upid}/status` puis `DELETE /nodes/{node}/tasks/{upid}`. Droit Proxmox : être propriétaire de la tâche, ou `Sys.Modify` sur
`/nodes/<nœud>`. Réponse : `{stopped, upid, node, type}`. Audit `task-stop` (succès, refus, erreurs).

| Contrôle (dans l'ordre, un refus n'écrit rien) | Réponse |
|---|---|
| UPID bien formé (regex) | 422 |
| nœud de l'UPID = nœud du chemin | 422 |
| `confirm=true` | 400 |
| **type dans la liste blanche** : sauvegarde (`vzdump`), migration (`qmigrate`, `vzmigrate`), clonage (`qmclone`), déplacement de disque (`qmmove`), restauration (`qmrestore`, `vzrestore`), téléchargement (`download`), copie de volume (`imgcopy`), actualisation apt (`aptupdate`), arrêt ou redémarrage propre (`qmshutdown`, `vzshutdown`, `qmreboot`, `vzreboot`), démarrage (`qmstart`, `vzstart`) | 409 sinon (jamais une console, un terminal, une tâche de stockage, de cluster, de HA, de Ceph ou de réseau) |
| **aucune machine de `KAJI_PROTECTED_VMIDS`** visée (l'id de la tâche, entier ou liste d'entiers) | 409 |
| tâche relue chez Proxmox, **en cours** (`running`) | 409 si terminée, 502 si l'état est illisible |

`GET …/tasks/{node}/{upid}` (état d'une tâche) renvoie un champ **`stoppable`** : vrai seulement si la tâche est en cours, de type autorisé et sur une machine non protégée. Le tiroir d'une tâche
(page Tâches, barre de tâches, onglet Tâches d'une machine) affiche « Arrêter la tâche » dans ce cas, avec une confirmation en ligne ; `stoppable` n'est qu'un indice : le serveur refait tous les contrôles.

**Validé en réel (2026-11-12, interface déployée, tâche d'essai : téléchargement de l'ISO `alpine-extended` de 1,4 Go par le nœud `enzo`)** :
- `GET …/tasks/{node}/{upid}` renvoie `stoppable: true` pour la tâche en cours ; l'interface (page Tâches, tiroir de la tâche) affiche « Arrêter la tâche », puis une confirmation en ligne ; confirmer arrête la tâche.
- **Proxmox accepte `DELETE /nodes/{node}/tasks/{upid}` avec le token de Kaji** (propriétaire de la tâche). La tâche s'arrête en quelques secondes et Proxmox l'affiche **« Échec : download failed: received interrupt »** (c'est son libellé pour une tâche interrompue, pas une erreur de Kaji) ; **aucun fichier partiel** ne reste (`GET …/isos`).
- Refus constatés : sans `confirm` 400, nœud différent 422, UPID invalide 422, tâche terminée 409 (« La tâche n'est plus en cours »), **type console (`vncproxy`) 409** avec `stoppable: false`.
- Audit `task-stop` : succès (« arrêt demandé : Téléchargement ») et refus, sans secret.

**Pas vu en réel** : arrêter une sauvegarde, une migration ou un clonage (le mécanisme est le même, non essayé) ; le refus d'une tâche sur une machine protégée (couvert par les tests : aucune tâche terminée du CT 116 n'existait pour l'essayer sans risque) ; la barre de tâches et l'onglet Tâches d'une machine (même tiroir, non ouverts).

