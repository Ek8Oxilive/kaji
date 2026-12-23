# Nœud témoin (vote seulement)

Réglage **de Kaji**, par connexion : un ou plusieurs nœuds désignés « témoin » servent au vote ; Kaji n'y place aucune machine. Le quorum et les votes ne changent pas, et rien n'est écrit chez Proxmox. Page **Cluster**, bouton sous le nom du nœud.

| Route | Accès | Effet |
| --- | --- | --- |
| `GET /api/connections/{id}/witness-nodes` | tout compte sans périmètre | `{"nodes": [...]}` |
| `PUT /api/connections/{id}/witness-nodes/{node}` `{"confirm": bool}` | administrateur | désigne ; `confirm` exigé si le nœud porte déjà des machines (elles y restent) ; refusé s'il ne resterait aucun nœud ordinaire |
| `DELETE /api/connections/{id}/witness-nodes/{node}` | administrateur | retire (même si le nœud a disparu) |

Audit : `witness-set`, `witness-unset` ; chaque placement refusé est audité sous l'action demandée. Supprimer la connexion efface ses témoins.

## Refusé par le serveur (409), aperçus `dry_run` compris
Migration (VM, conteneur, en masse, page « Mises à jour »), création de VM et de conteneur, clone (vers le témoin, ou sur place depuis le témoin), restauration, migration et relocalisation HA, règle HA d'affinité de nœud qui nomme un témoin (création, modification, réactivation), réplication vers un témoin. La pré-vérification de migration ne propose pas le témoin.

La garde est dans `routers/cluster.py::_px`, par où passent les écritures (`app/witness.py::placed_on`). Une route nouvelle qui choisit un nœud fait échouer `tests/test_witness.py` tant qu'elle n'est pas classée.

## Ce que le réglage ne fait PAS
- **Proxmox, la HA et les autres outils peuvent encore y placer des machines** : bascule HA, interface de Proxmox, `qm migrate`. Pour le limiter côté Proxmox, donner à chaque règle HA d'affinité de nœud la liste des autres nœuds et la rendre **stricte** (une machine sans règle reste libre). Kaji ne le fait pas automatiquement.
- Migration vers un **autre cluster** : Proxmox choisit le nœud contacté, Kaji ne le vérifie pas.
- Les jobs de réplication et règles HA existants ne sont pas modifiés ; les machines déjà sur le témoin peuvent être démarrées, arrêtées et sorties.
