# Machines sans sauvegarde (#625)

`GET /api/connections/{conn_id}/backup-coverage?days=7` : VM et conteneurs **sans sauvegarde**, ou dont la dernière a plus de `days` jours (1 à 365, défaut 7). Lecture seule, tous les rôles. Visible dans la page « Sauvegardes » : onglet « Sans sauvegarde », et avis en tête des autres onglets (bouton « Voir la liste »). Rien sur le tableau de bord ; les comptes restreints, qui n'ont pas la page Sauvegardes, ne le voient donc pas à l'écran (l'API leur reste ouverte).

```json
{"days": 7, "total": 4, "complete": true, "blind": false, "no_storage": false, "unreadable": [],
 "items": [{"vmid": 101, "type": "qemu", "name": "web", "node": "n1", "status": "old", "last_backup": "…", "age_days": 12, "in_job": true}]}
```
- `status` : `none` (aucune) ou `old`. `in_job` : couverte par un job planifié (`/cluster/backup-info/not-backed-up`) ; `null` si Proxmox le refuse.
- L'âge vient du **contenu** des stockages de sauvegarde (`/nodes/{node}/storage/{storage}/content?content=backup`, vzdump et Proxmox Backup Server), pas des jobs. Un stockage partagé n'est lu qu'une fois. Modèles ignorés ; la sauvegarde d'un autre type (vmid réutilisé) ne compte pas.
- `complete: false` + `unreadable` : nœud hors ligne, stockage inactif ou en erreur, ou droits insuffisants. La liste peut alors contenir de **faux** « sans sauvegarde ».
- `blind: true` : rien ne permet de conclure (aucun stockage visible faute de droits, rien de lisible, sauvegardes masquées) ; `items` est **vide**, « lecture impossible » est affiché.
- `no_storage: true` : le cluster n'a aucun stockage de sauvegarde (le jeton a `Datastore.Audit` ou `Datastore.AllocateSpace` propagé sur `/storage`) ; les machines sont listées sans sauvegarde.
- **Compte restreint** : ses machines seulement, et `unreadable` vide (noms de stockages hors périmètre).

## Droits Proxmox
Proxmox **masque** (sans erreur) les sauvegardes au jeton qui n'a ni `Datastore.Allocate` sur le stockage, ni `Datastore.AllocateSpace` sur le stockage **et** `VM.Backup` sur `/vms`. Kaji le vérifie (`/access/permissions`) et le signale. Un droit retiré sur une seule machine n'est pas détecté.
La liste des stockages est filtrée de la même façon (sans erreur) : sans droit propagé sur `/storage`, une liste vide ne prouve pas qu'il n'y en a aucun. **Non détecté** : un stockage précis caché par une ACL posée sur `/storage/<nom>`, ou des droits posés stockage par stockage qui n'en couvrent qu'une partie.

**Jeton de service** (`docs/api/jeton-service.md`) : sa liste blanche n'a volontairement aucun de ces droits. Avec un jeton de service, la règle d'alerte ne peut donc pas surveiller les machines : elle le dit (alerte « Lecture impossible »). La page Sauvegardes, elle, utilise le jeton de la personne connectée ou celui de la connexion.

## Alerte
Règle `backup` (`docs/api/alertes.md`) : le seuil est l'âge maximal en jours. Une alerte par machine (« VM 101 »), résolue quand une sauvegarde récente apparaît. Contenu relu **toutes les 10 minutes** au plus. Lecture impossible : alerte « Lecture impossible », aucune alerte de machine déclenchée ni résolue. Lecture partielle (un stockage en panne parmi d'autres) : les machines dont les sauvegardes y sont peuvent être signalées à tort.

**Limites** : pas d'exclusion d'une machine (volontairement non sauvegardée : elle reste signalée) ; une notification par machine (la première évaluation peut en envoyer beaucoup).

## Validation
Faux Proxmox strict (`tests/test_backup_coverage.py`). **Jamais essayé sur un vrai cluster** : format réel des listes (PBS surtout), masquage selon les droits.
