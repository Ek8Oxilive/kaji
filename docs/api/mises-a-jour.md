# Mises à jour des nœuds

Menu « Mises à jour » (`#/updates`) : paquets à mettre à jour par nœud, actualisation de la liste, mise à jour vérifiée. Le tableau de
bord affiche un avis (nœud, nombre de paquets, lien) dès qu'au moins un paquet est disponible.

Pour enchaîner tous les nœuds (vider, mettre à jour, redémarrer, remettre) : `mise-a-jour-cluster.md`.

## Utilisation
1. « Actualiser la liste » (`apt update`, droit `Sys.Modify` sur `/nodes`).
2. Vider le nœud : « Mettre en maintenance… » sur sa carte (`maintenance.md` ; grisé, avec la raison, si une maintenance ou une mise à jour du cluster est
   en cours ; absent sur un nœud témoin). Après la mise à jour, « Sortir de la maintenance… » sur la même carte remet les machines. Ou à la main :
   migrer ou arrêter **toutes** les VM et tous les conteneurs du nœud (le conteneur de Kaji aussi : migre-le d'abord).
   Le message rouge les liste avec un bouton « Migrer » par machine (fenêtre de la page Machine) et « Migrer toutes les machines… » (migration
   groupée du nœud, `POST …/bulk` : destination, mode de chaque machine, confirmation, nom du nœud retapé). VM en marche : à chaud ;
   conteneur en marche : redémarrage. Les machines non migrables sont nommées avec la raison (CD/DVD local, dossier de l'hôte monté,
   périphérique transmis à une VM en marche, destination refusée par Proxmox, aucun autre nœud). Les machines de `KAJI_PROTECTED_VMIDS`
   (dont le conteneur de Kaji) ne partent jamais en groupe : à migrer en dernier avec leur bouton.
   « Éteindre » (machine en marche, non protégée) : arrêt propre par l'action `…/shutdown` (droit `VM.PowerMgmt`, audit), puis attente de
   l'arrêt réel (3 min). Kaji n'envoie jamais d'arrêt forcé. Avec la HA, l'arrêt la fait passer à l'état « stopped » (elle ne redémarre pas seule), et
   **Proxmox force l'arrêt d'une VM après 60 s** (`forceStop=1` ajouté par la HA) : une case à cocher le fait accepter. Un conteneur n'est
   pas forcé (la HA le met en erreur).
3. « Mettre à jour le nœud… » puis « Ouvrir une session root@pam… » (mot de passe, et code TOTP si le compte en a un).
4. Retaper le nom du nœud, « Lancer la mise à jour », répondre aux questions d'apt dans le terminal, puis `exit`.
5. Si Kaji l'indique, redémarrer le nœud soi-même (page du nœud). Kaji ne redémarre jamais automatiquement.

## Pourquoi root@pam
L'API de Proxmox n'installe rien. Son interface ouvre `POST /nodes/{node}/termproxy` avec `cmd=upgrade` (`pveupgrade --shell`), que
Proxmox n'honore que pour l'utilisateur `root@pam` : un jeton d'API ou un autre compte reçoit un simple `login:`. Kaji exige donc la
session administrateur par ticket avec `root@pam`. Le mot de passe n'est jamais gardé ; le ticket reste en mémoire 30 minutes.
Attention : `pveupgrade` laisse un shell root à la fin de la mise à jour.

## API
- `GET /api/connections/{id}/updates` : par nœud `{node, online, state, packages, reboot_advised}` (`state` : `ok`, `forbidden`, `error`,
  `offline` ; `reboot_advised` : noyau installé plus récent que le noyau en marche, `null` si indéterminable).
- `GET /api/connections/{id}/nodes/{node}/upgrade` : `{blockers, root_session}` (chaque machine : `protected`, `ha` : `null` si illisible), aucune écriture.
- `POST /api/connections/{id}/nodes/{node}/upgrade` (administrateurs de Kaji) :
  - `{"confirm": true, "type_name": "<nœud>"}` : `{session}` à ouvrir sur `/api/console/{session}`.
  - Refus : 400 (confirmation), 403 (pas de session root@pam), 409 (machine non arrêtée, nœud hors ligne), 502 (liste illisible).
- Audit : `node-upgrade` (demande ou refus, avec les identifiants des machines bloquantes), puis `console-close` à la fermeture.

## Limites
- La vérification a lieu à la demande du terminal : rien n'empêche ensuite de démarrer une machine (ou la HA d'en ramener une) pendant la mise à jour.
- Fermer la page interrompt le terminal, donc éventuellement `apt` (comme dans l'interface de Proxmox). Coupure après 30 min sans un octet, ou 4 h.
- Jamais essayé sur un vrai nœud : validé avec un faux Proxmox et sur le code source de `pve-manager`.
