# Prévision de capacité (lecture seule)

« Plein dans X jours » sur la page **Stockage**, « RAM si un nœud tombe » sur la page **Cluster**. Rien n'est écrit chez Proxmox. Tout compte de Kaji sans périmètre (administrateur, opérateur, lecture seule) ; un compte restreint reçoit 403. Lu avec le jeton habituel (personnel s'il existe) : `Datastore.Audit` pour l'historique d'un stockage, `Sys.Audit` pour la mémoire des nœuds.

## `GET /api/connections/{id}/capacity/storage`
`{"min_days": 7, "storages": [{storage, node, shared, used, total, status, days_left, per_day, history_days}]}`, le plus urgent d'abord. Un stockage partagé n'apparaît qu'une fois (`node` : `null`). Source : `/cluster/resources` (occupation actuelle) et `/nodes/{node}/storage/{storage}/rrddata` (`timeframe=month`).

| `status` | Sens |
| --- | --- |
| `full` | plein |
| `filling` | plein dans `days_left` jours (droite des moindres carrés sur un mois) |
| `irregular` | même estimation, peu fiable : courbe en dents de scie (R² < 0,5) ou nette accélération sur les 7 derniers jours (retenue alors) |
| `stable` | stable, en baisse, ou plus de 10 ans |
| `insufficient` | moins de 7 jours ou de 7 mesures : **aucun chiffre** |
| `unreadable` | Proxmox refuse ou ne donne pas l'historique (les autres stockages restent affichés) |
| `inactive` | stockage inactif |

## `GET /api/connections/{id}/capacity/memory`
`{"nodes": [{node, online, witness, total, used}], "failures": [{node, status, guests, needed, free, remaining, remaining_allocated, unplaced}]}` (octets). Une entrée de `failures` par nœud en ligne non témoin.

- `needed` : RAM **allouée** aux machines démarrées du nœud perdu (on suppose qu'elles sont toutes relancées ailleurs, HA ou non).
- `free` : RAM libre actuelle des autres nœuds ; `remaining` = `free` − `needed`.
- `remaining_allocated` : RAM totale des autres − RAM allouée à toutes les machines démarrées concernées (négatif : surallocation).
- `unplaced` : machines qui ne tiennent sur aucun nœud restant (les plus grosses placées d'abord).
- `status` : `ok`, `short` (manque de RAM), `no_survivor`, `unknown` (mémoire illisible).
- Nœuds témoins et nœuds hors ligne : ne reçoivent rien, et leur panne n'est pas simulée.

**Non pris en compte** : quorum, stockage partagé ou local des disques, règles HA et affinités, ballooning, KSM, réserve de l'hyperviseur, cache ZFS.
