# Vieux snapshots (#638)

`GET /api/connections/{conn_id}/old-snapshots?days=30` : snapshots de VM et de conteneurs de plus de `days` jours (1 à 365, défaut 30). Lecture seule, tous les rôles. Page « Sauvegardes » → onglet « Vieux snapshots ».

```json
{"days": 30, "total": 4, "read": 3, "complete": false, "blind": false, "hidden": false,
 "items": [{"vmid": 101, "type": "qemu", "name": "web", "node": "n1", "snapshot": "avant-maj", "date": "…", "age_days": 120, "vmstate": true, "state": {"bytes": 4294967296, "kind": "allocated"}}],
 "undated": [{"vmid": 103, "type": "qemu", "name": "sup", "node": "n2", "snapshot": "x"}],
 "unreadable": [{"vmid": 102, "type": "lxc", "name": "proxy", "node": "n2", "message": "Nœud hors ligne"}]}
```
- Une requête par machine (`GET /nodes/{node}/{type}/{vmid}/snapshot`), 6 à la fois, 40 s au plus : les machines restantes passent dans `unreadable`. Un nœud hors ligne n'est pas interrogé ; un nœud qui ne répond pas n'est pas attendu pour chacune de ses machines. Modèles ignorés (Proxmox y refuse les snapshots).
- L'entrée `current` de Proxmox (l'état actuel) est ignorée. `undated` : Proxmox écrit `snaptime: 0` quand la date manque ; âge inconnu, jamais compté.
- `unreadable` : **lecture impossible**, jamais « aucun vieux snapshot ». `blind` : rien ne permet de conclure. `hidden` : le jeton n'a pas `VM.Audit` propagé sur `/vms`, or Proxmox filtre la liste des machines sans erreur.
- **Aucune suppression** ici : chaque ligne mène à l'onglet Snapshots de la machine (parcours existant, confirmation serveur).
- Compte restreint à des machines : refusé (politique par défaut) ; il a l'onglet Snapshots de chacune.

## Place prise : ce que Proxmox donne, et rien d'autre
L'API de Proxmox ne donne **jamais** la place prise par les disques d'un snapshot (lu dans son code le 2026-12-24 : liste des snapshots sans taille ; contenu des stockages sans les snapshots). Kaji affiche « taille inconnue ».
Seule exception : le volume d'**état mémoire** d'un snapshot de VM pris « avec mémoire ». `state.kind` : `used` (place occupée, stockages en fichiers) ou `allocated` (taille réservée par le volume : la place réelle peut être moindre sur un stockage thin). 30 volumes au plus par lecture ; refusé ou introuvable : `state: null`.

## Droits Proxmox
| Lecture | Droit |
|---|---|
| Snapshots d'une machine | `VM.Audit` : **le jeton de service l'a déjà**, l'alerte marche avec lui |
| Taille de l'état mémoire (page seulement) | `Datastore.Allocate`, ou `Datastore.Audit` + `VM.Config.Disk` ; sinon « taille inconnue » |

## Alerte
Règle `snapshot` (`docs/api/alertes.md`), seuil en jours. Une alerte par machine (« VM 101 »), valeur : l'âge de son plus vieux snapshot ; résolue quand il n'y en a plus de trop vieux. Relecture toutes les **10 minutes**, 2 minutes si une machine n'a pas pu être lue ; 20 s au plus par lecture (la même boucle exécute les actions planifiées).
Machine non lue : son alerte est **gelée** (ni déclenchée, ni résolue) et une alerte « Lecture impossible » le signale. De même si une machine disparaît de la liste alors que `hidden` est vrai : avec un jeton limité à un pool, l'alerte d'une machine supprimée reste donc ouverte jusqu'à la suppression de la règle.

**Limites** : pas d'exclusion d'une machine ou d'un snapshot ; tri par âge et non par taille ; une machine cachée au jeton par une ACL posée sur elle seule n'est pas détectée ; pas d'avis sur le tableau de bord (une requête par machine à chaque ouverture).

## Validation
Faux Proxmox strict (`tests/test_old_snapshots.py`), 28 mutations tuées, écran vu à 390 / 768 / 1400 px. **Jamais essayé sur un vrai cluster.**
