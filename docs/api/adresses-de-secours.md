# Adresses de secours d'une connexion (#668)

Une connexion a une adresse principale. On peut lui en ajouter jusqu'à 5 autres (les autres nœuds du cluster) : quand la principale ne répond plus, Kaji passe seul à une adresse de secours, puis revient.

## À faire par l'administrateur
1. Page « Connexions » : épingler d'abord le certificat de l'adresse principale (`docs/api/connexions-tls.md`) : c'est à travers cette adresse que les nœuds sont reconnus.
2. « Adresses de secours… » → « Proposer les adresses des nœuds » (ou saisir une adresse) → vérifier → « Ajouter cette adresse ».
3. « Tester » chaque adresse. Les adresses proposées sont celles de corosync : si ce réseau est séparé et que Kaji ne le joint pas, saisir l'adresse de gestion.

Le pare-feu doit laisser Kaji joindre le port 8006 de chaque adresse.

## Routes (administrateurs de Kaji seulement, `/api/connections/{id}/addresses`)
| Route | Rôle |
|---|---|
| `GET` | Principale et secours : `current` (celle en cours), `problem` (`unreachable`, `certificate` ou `null`, dernier essai), nœud, empreinte. Aucun appel à Proxmox. |
| `GET /suggestions` | Adresses des nœuds d'après `/cluster/status`. N'ajoute rien. |
| `POST /check` `{host, port}` | Certificat présenté et nœud correspondant (`node: null` s'il n'est celui d'aucun). N'envoie ni jeton ni mot de passe à cette adresse. |
| `POST` `{host, port, fingerprint, confirm}` | Ajoute, ou remplace l'épingle d'une adresse déjà là. Audit `connection-address-add`. |
| `DELETE /{aid}?confirm=true` | Retire. Audit `connection-address-remove`. |
| `POST /{aid}/test` | `/version` sur cette adresse seulement. |

`POST /api/connections/{id}/test` ne teste que l'adresse principale.

## Sécurité
- Une adresse n'est acceptée que si le certificat qu'elle présente (la poignée de main TLS prouve qu'elle en détient la clé) est le `pve-ssl.pem` ou le `pveproxy-ssl.pem` d'un nœud, lu par `/nodes/{node}/certificates/info`. Ce certificat est épinglé pour cette adresse, **quel que soit** le réglage de la principale.
- C'est ce qui permet de garder les jetons personnels et le jeton de service (au contraire d'un changement d'hôte) : ils ne vont que vers un nœud du même cluster.
- Si l'adresse principale n'est pas vérifiée (ni épingle ni `verify_ssl`), quelqu'un placé entre Kaji et elle peut fausser la liste des certificats, comme il peut déjà lire le jeton : épingler d'abord.
- Changer l'hôte ou le port de la connexion retire ses adresses de secours. Aucun secret n'est stocké (table `connection_addresses`, certificats publics) : rien à ajouter à la rotation des clés ; la sauvegarde de la base les contient. Table nouvelle, schéma inchangé : revenir à la version précédente ne demande aucune restauration.

## Quand Kaji bascule
- **Seulement** si la connexion (TCP ou TLS) ne s'établit pas (4 s par adresse) : rien n'est parti, la requête, écriture comprise, est envoyée une fois à l'adresse suivante.
- **Jamais** sur une réponse de Proxmox (401, 403, 5xx), ni sur une coupure ou un délai après la connexion : une écriture qui a pu atteindre Proxmox n'est pas rejouée. La requête en cours au moment où un nœud tombe peut donc échouer ; la suivante bascule.
- Un certificat refusé sur l'adresse principale **en cours d'usage** donne une erreur, sans bascule. Pendant une bascule, une principale au mauvais certificat n'est pas reprise (badge « Certificat refusé »). Après un redémarrage de Kaji, elle redonne une erreur tant que son certificat n'est pas réglé.
- Retour : pendant une bascule, la principale est réessayée par une requête toutes les 30 s au plus. Sans aucune activité, l'affichage garde la dernière adresse utilisée.
- Chaque changement est écrit dans l'audit (`connection-failover`, compte `kaji`).

## Ce qui bascule, ce qui ne bascule pas
Bascule : pages et API, flux temps réel, jetons personnels, session administrateur (jeton ou mot de passe `root@pam`), planificateur, alertes, supervision, rapport de santé, mise à jour du cluster.

Ne bascule pas :
- un mandataire HTTP donné par les variables d'environnement (`HTTPS_PROXY`) n'est pas utilisé pour les appels d'une connexion qui a des adresses de secours ;
- une console ou un terminal **déjà ouvert** (le rouvrir : la nouvelle passe par l'adresse en cours) ; un fichier SPICE déjà téléchargé ;
- un envoi de fichier ou une requête en cours quand le nœud tombe ;
- les tickets de session de Proxmox restent valables sur tout le cluster, mais une console demandée juste avant la panne est à redemander ;
- la perte du **quorum** : les autres nœuds répondent, mais Proxmox refuse les écritures.

Le certificat d'un nœud renouvelé (Proxmox le fait à l'approche de l'expiration, ou ACME) n'est plus celui épinglé : « Certificat refusé » sur cette adresse, à vérifier et ajouter de nouveau.
