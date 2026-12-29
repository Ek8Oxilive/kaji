# Mode maintenance d'un nœud

Vider un nœud (migrer ses VM et conteneurs ailleurs), puis remettre chacun à sa place. Page du nœud → « Système » → « Maintenance »,
ou page « Mises à jour », carte du nœud : « Mettre en maintenance… », puis avancement, arrêt, reprise et sortie au même endroit (#670).
Ce n'est **pas** le mode maintenance de la HA de Proxmox (`ha-manager crm-command node-maintenance`, sans API) : rien n'est posé sur le nœud.

## Routes (préfixe `/api/connections/{id}`)
| Route | Rôle | Effet |
|---|---|---|
| `GET /maintenance` | tout compte non restreint | `{run, last}` : la maintenance ouverte, la dernière terminée |
| `POST /nodes/{node}/maintenance` | admin | `dry_run` : aperçu ; sinon ouvre et lance les migrations (202) |
| `POST /maintenance/{run}/stop` | admin | arrêt immédiat : plus rien n'est lancé, la migration en cours est annulée |
| `POST /maintenance/{run}/resume` | admin | reprend la phase après arrêt, échec ou redémarrage de Kaji (tout est revérifié) |
| `POST /maintenance/{run}/restore` | admin | `dry_run` : aperçu du retour ; sinon remet les machines sur leur nœud d'origine (202) |
| `POST /maintenance/{run}/close` | admin | quitte la maintenance **sans** remettre les machines |

Confirmations, côté serveur : `confirm` ; `type_name` (nom du nœud retapé) pour entrer, sortir et quitter ; `accept_running` si une machine en marche
va migrer ; `accept_remaining` si une machine ne peut pas migrer. Chaque action, chaque migration et chaque refus sont audités (`maintenance-*`).

Options : `with_local_disks` (défaut vrai : copier les disques locaux d'une VM en marche), `target` (un seul nœud de destination ; sinon réparti
sur celui qui a le plus de mémoire libre).

## Ce qui ne bouge pas (listé avec sa raison, jamais forcé)
Modèles ; machines de `KAJI_PROTECTED_VMIDS` ; machines verrouillées ; vérifications préalables illisibles ; périphérique transmis (`hostpci`, `usb`,
`devN`) ; dossier de l'hôte monté dans un conteneur ; CD/DVD local ; disque local d'une VM en marche sans `with_local_disks` ; aucun nœud permis par
Proxmox (stockage, HA : la raison de chaque nœud visé est affichée, et la règle HA se modifie dans la page HA) ; stockage local absent ou trop plein ; mémoire insuffisante (10 % de la RAM de chaque nœud d'accueil reste libre).

Refus de tout le vidage : cluster sans quorum, aucun nœud d'accueil, maintenance déjà ouverte (**une seule par cluster**), mise à jour du cluster
en cours ou en attente (409 pour entrer, reprendre, sortir et quitter ; `stop` reste permis ; arrêtée ou en échec, elle ne bloque plus). Un nœud témoin n'est jamais une
destination, ni au plan, ni à l'écriture (`cluster.py::_px`), ni au retour.

## Déroulement
Une migration à la fois, **arrêt au premier échec**. Chaque machine est revérifiée juste avant (présence, quorum, stockage, mémoire, témoin, démarrage
survenu depuis la confirmation), et n'est comptée comme partie qu'une fois vue sur sa destination (et en marche si elle l'était) : une tâche HA finit
avant la migration. L'état est en base (`maintenance_runs`, `maintenance_items`). Après un redémarrage de Kaji la maintenance est « interrompue » ; rien
ne repart sans « Reprendre », qui suit la tâche Proxmox encore en cours au lieu d'en relancer une. Si une machine ne peut pas revenir, la maintenance
reste ouverte.

Arrêt d'une machine gérée par la HA : la demande déjà transmise à la HA ne s'annule pas.

## Règles HA d'affinité de nœud (`app/affinity.py`)
Proxmox refuse de migrer une machine hors des nœuds de priorité la plus haute de sa règle `node-affinity` (`not_allowed_nodes.<nœud>.blocking-ha-resources`,
`cause: node-affinity`). Quand c'est la **seule** raison du refus d'un nœud d'accueil, l'aperçu le propose quand même et liste `ha_rules[{rule, mode,
resources, vmids, nodes}]`. Une règle **stricte** qui nomme un autre nœud en ligne n'ouvre que les nœuds qu'elle nomme
(un témoin pas encore déclaré n'est donc pas proposé). L'entrée et la reprise exigent alors `accept_rules`.

| Cluster | Ce que Kaji écrit avant de migrer | Après |
|---|---|---|
| sans nœud témoin (ou règle qui le nomme déjà) | `disable=1` | `delete=disable` (Proxmox 9 ignore `disable=0`) |
| avec un témoin | `nodes` = tous sauf le témoin, sans priorité, `strict=1` | `nodes` et `strict` d'origine |

La seconde façon évite que la HA place la machine sur le témoin en cas de panne. Avec la première, la HA peut la placer sur n'importe quel nœud tant que dure
la maintenance. Chaque règle est mémorisée en base (`ha_rule_suspensions`) **avant** l'écriture, puis relue ; Kaji laisse un tour du CRM (12 s) et revérifie
les préalables de chaque machine avant de la migrer. Seules les règles mémorisées sont remises ; une règle déjà désactivée n'est jamais touchée.

- **Remise** : à la sortie de maintenance, nœud en ligne et machines revenues (déjà ramenées par la HA comprises), avant de clore. En échec, la maintenance
  reste ouverte.
- **Clôture sans remise, échec du vidage** : remise seulement si elle ne déplace rien (nœud en ligne, quorum, priorités, `failback`). Sinon, elle attend.
- **Arrêt, redémarrage de Kaji** : rien n'est écrit tout seul.
- Toute règle en attente s'affiche en bandeau sur toutes les pages, avec « Réactiver » (administrateur) quand aucune maintenance ne s'en charge. Une règle
  modifiée entre-temps n'est pas écrasée automatiquement ; « Réactiver » remet la version d'origine.
- Jamais touchées : règles `resource-affinity` (la raison du refus reste affichée), règles contenant une machine de `KAJI_PROTECTED_VMIDS`.
- Audit : `ha-affinity-suspend`, `ha-affinity-restore`, erreurs comprises.

| Route | Effet |
|---|---|
| `GET /api/ha-suspensions` | tout compte non restreint : règles en attente, toutes connexions (`expected`, `busy`, `error`) |
| `POST /api/connections/{id}/ha-suspensions/{n}/restore` | admin, `confirm` : remet la règle (409 tant qu'une maintenance travaille) |

Droit requis chez Proxmox : `Sys.Console` sur `/`.

Page « Mises à jour » → « Migrer toutes les machines » : la migration groupée de Proxmox ne touche à aucune règle. Quand une règle bloque, la fenêtre propose
le mode maintenance, qui la gère et remet les machines ensuite. Les boutons « Migrer » d'une seule machine ne touchent pas aux règles.

## Depuis le code (mise à jour du cluster)
`app/maintenance.py` : `build_plan`, `start_drain`, `plan_restore`, `start_restore`, `resume`, `request_stop(..., cancel_task=False` pour ne plus rien
écrire`)`, `close_run`, `get_run`, `open_run`, `shape_run`, `wait`.

## NON testé en réel
Tout : migrations, annulation de tâche, HA, disques locaux, retour. Essayé seulement contre un faux Proxmox (`tests/test_maintenance.py`).
