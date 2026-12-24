# Test de restauration

Kaji restaure une sauvegarde de **VM** dans une copie temporaire **sans réseau**, la démarre, vérifie qu'elle tient, puis la supprime.
Page « Sauvegardes » → « Essais » (lancer, planifier, historique), ou « Tester » sur une sauvegarde. Dernier essai affiché dans la liste des sauvegardes et sur la page de la machine.

**Ce que ça prouve** : « Démarrée » = restée en marche pendant toute la durée demandée, rien de plus (un système bloqué au démarrage reste « en marche »).
« Le système répond » = l'agent invité QEMU a aussi répondu. Aucun des deux ne prouve que les applications fonctionnent.

## Routes (préfixe `/api/connections/{id}/restore-tests`)
| Route | Rôle | Effet |
|---|---|---|
| `GET ""` | tout compte non restreint | `{running, leftovers, items, schedules}` |
| `POST ""` | admin | `dry_run` : contrôles sans écriture ; sinon `confirm` et lance (202). `vmid, volid?, node, storage, hold_seconds` (30 à 1800) |
| `POST /schedules`, `PUT /schedules/{sid}` | admin | idem + `days` (0 = lundi), `time`, `timezone`, `enabled`. `can_schedule` dans l'aperçu : seuls des empêchements passagers |
| `DELETE /schedules/{sid}?confirm=true` | admin | supprime la planification |
| `POST /{essai}/stop` | admin | arrêt à la fin de l'étape en cours, puis suppression de la copie |
| `POST /{essai}/cleanup` | admin | `confirm` : retente la suppression, mêmes vérifications |
| `POST /{essai}/dismiss` | admin | `confirm` : ne plus signaler la copie (l'administrateur s'en occupe) |

Audit : `restore-test-*` pour chaque étape et chaque refus.

## Déroulement et garde-fous
1. **Contrôles** : nœud en ligne et non témoin, quorum, aucune maintenance ni mise à jour du cluster ouverte, aucun autre essai ni copie restante, place et mémoire (10 % réservés), droits du
   jeton, configuration contenue dans la sauvegarde. Un réglage que Kaji ne sait pas isoler = refus avec la raison (liste blanche dans `restoretestspec.py`).
2. **Restauration** sous un identifiant libre et vierge (ni volume, ni règle HA ou réplication à ce numéro). Jamais `force`, jamais `start` ; adresses MAC et
   identifiants neufs ; démarrage automatique coupé ; marque unique dans la description.
3. **Isolement** : cartes réseau (une carte sans pont aurait encore un accès NAT), périphériques USB et PCI par correspondance, dossiers partagés et CD retirés, puis configuration **relue**.
   Au moindre doute, la copie n'est pas démarrée. Relue encore juste avant le démarrage, puis pendant la vérification.
4. **Démarrage, vérification, arrêt, suppression.** Kaji ne supprime que la machine dont le numéro est en base **et** qui porte la marque de cet essai, le nom attendu et aucun disque
   ajouté. Sinon elle reste, signalée en rouge (tableau de bord et Sauvegardes), et aucun nouvel essai ne part.

Redémarrage de Kaji en plein essai : l'essai est « interrompu », la tâche Proxmox en cours est suivie (jamais relancée), puis la copie est supprimée.

Refusés : conteneurs (isolement moins sûr), modèles, `args`, `hookscript`, matériel ou port série de l'hôte transmis directement (seul root peut le retirer), disques hors des stockages gérés.

## Planification
Un seul essai à la fois par connexion : le second prévu à la même heure n'est pas lancé et laisse une trace « Non lancé ». Créneau manqué = jamais rattrapé.
L'identité est celle des **tâches de fond** : jeton de service s'il existe, sinon jeton partagé de la connexion. Le jeton de service n'accepte pas les droits nécessaires
(`VM.Allocate`, `VM.Config.*`, `Datastore.AllocateSpace`…) : avec lui, la planification est refusée et les droits manquants sont affichés. Kaji n'élargit rien.

Droits, sur la machine, le stockage de sauvegarde, celui de destination et le nœud : l'aperçu nomme ceux qui manquent, chemin par chemin.

## Limites
- Une tâche de sauvegarde « toutes les machines » qui passe pendant l'essai peut sauvegarder la copie : éviter cette heure.
- Disques exclus de la sauvegarde (`backup=0`) : absents de la copie, signalés dans l'aperçu.
- Essayé sur faux Proxmox seulement (`backend/tests/test_restore_tests.py`).
