# Reprise (état, restes, méthode, pièges)

Kaji = interface web (FastAPI + React) du Proxmox perso d'Enzo ; but : **ne perdre aucune fonction de l'interface Proxmox**. Détail et preuves : `grep -i mot docs/historique.md`. **Une session neuve par lot.**

## État (2026-12-25)
- Livré : M0 à M15 (parité : `docs/parite-proxmox.md` ; réel ou expérimental : `docs/statut-fonctions.md`), jalons J1 à J4 codés. #601 : boutons « Migrer » dans « Mises à jour » (aucune migration réelle par ce chemin). #628 : rapport de santé hebdomadaire par mail / Teams (`docs/api/rapport-sante.md`), faux serveurs seulement. #572 : l'audit dit quel compte ou jeton Proxmox a servi (migration 4). « Compte » : page `#/account`.
- #631 : mode maintenance d'un nœud (`docs/api/maintenance.md`) ; #635 : mise à jour du cluster nœud par nœud (`docs/api/mise-a-jour-cluster.md`, paquets installés à la main en root@pam). Faux Proxmox seulement.
- #640 : tickets GLPI (migration 6), faux GLPI seul.
- #639 : lien Zabbix, essayé avec un Zabbix 7.0 jetable ; reste le vrai (Enzo).
- #637 : test de restauration de VM (`docs/api/test-restauration.md`).
- Mise à jour de Kaji : `kaji-maj`, bouton et avis de version (`mise-a-jour-kaji.md`). Ni réel ni captures ; à installer (`--install`).
- Passe du 23/12 (#619 à #623, faux Proxmox) : tâches actives, Ceph, compte à périmètre, finitions.
- Version `v1.0.0-rc2` (préversion), **pas prête pour la production** : preuves réelles et relectures tierces manquent (#463, Enzo).
- Cluster réel : Proxmox 9.1.9, nœuds `enzo` et `enzo2`, 17 machines, VM 115 arrêtée ; ni ZFS, ni Ceph, ni PBS.
- Déployé : CT 116, `https://kaji.home` ou `https://192.168.1.214` (VPN). Dernier : `14fc4bb` (#600, #602), 22/12, base en schéma 5 ; avant : `6b7c1db`, images `:avant-602`, `/root/sauvegardes/kaji-20261222-140810.db`. #574, #612, #614, la page Compte, #619 à #623, #625 (sans sauvegarde), #631, #637, #638 (vieux snapshots), #639 et les dépendances : **à déployer** (`restart tls`).

## Reste, et qui peut le faire
**Règles HA pendant maintenance et mise à jour** (`docs/api/maintenance.md`) : codé, jamais essayé sur un vrai cluster ; essai à faire avec l'accord d'Enzo.
**Passe V1 du 23/12** (lecture seule, 390/768/1400 px) : aucune erreur HTTP ni console, affichage corrigé (#604). Aucune écriture rejouée.

**Accordé par Enzo (24/12)** : maintenance (#631), mise à jour du cluster (#635), rapport de santé, capacité (#627), « sans sauvegarde » (#625) et test de restauration (#637) codés, **à voir en réel** puis captures. Toute autre idée : la lui proposer d'abord.

**Agent seul** : boutons de la page d'une machine non filtrés par le rôle (le serveur refuse) ; appareils `devN` d'un conteneur (à sonder avec un LXC jetable) ; captures manquantes (`docs/captures.md` : menu Apparence, guide de connexion) ; lignes 🟡 de la parité (tri dans #557 : peu reste faisable) ; essais « expérimentaux » entrant dans le bac à sable.

**Enzo** (jeton, mot de passe, `.env`, étiquette, décision) :
- Essai réel de la mise à jour d'un nœud (#599, session `root@pam`, `docs/api/mises-a-jour.md`) : jamais fait par un agent.
- J2, procédure `docs/essais-j2-a-faire-par-enzo.md` : TOTP, compte restreint (#447), jeton de service (#441), formulaire de jeton (#442) ; pilote (#448).
- Collecteur de journaux : export d'audit **activé le 01/12** sur le CT 116 par fichier (`KAJI_AUDIT_FILE=/data/audit.jsonl`, 600, rotation 10 Mo × 10 ; hôte : `/var/lib/docker/volumes/kaji_kaji-data/_data/audit.jsonl`) ; **pas de syslog** (aucun collecteur) : Enzo doit brancher le sien (`docs/api/audit-export.md`).
- Essai Active Directory réel (VM 107, avec Enzo).
- #463 « stable » ; activer le signalement privé GitHub (désactivé).
- Facultatif : entrée désactivée dans `ceph.sources` d'`enzo2`, dossier vide `/var/lib/kaji-test` d'`enzo`. Risque assumé : jeton de Kaji `Administrator` + `KAJI_ADMIN_USE_KAJI_TOKEN`.

**Un tiers** : #458 vérification d'une signature. #428, #449, #450, #461, #462 : déclarés validés par Enzo (23/12), sans compte rendu ; #451 : correctifs faits.

**Ceph (#454)** : lecture vue en réel le 23/12 (#607) ; écritures jamais essayées (Ceph jetable requis) ; repli de nœud, journal et configuration (#620) non revus sur un vrai Ceph.

**Nœud témoin (#611)** : réglage de Kaji seul (`docs/api/noeud-temoin.md`) ; placements refusés non rejoués sur un vrai cluster.

**3 nœuds (#452)** : lecture et VM jetable faites le 23/12 (#609) ; restent la HA en écriture et la perte d'un nœud (plan à valider par Enzo ; le nœud 3 n'a pas démarré la VM d'essai).

**Matériel absent** : #453 ZFS, #454 Ceph jetable, #455 PBS ; M10 en écriture (banc d'essai imbriqué, pas assez de RAM) ; vrai téléphone, Safari.

Décision produit (Enzo) : écritures dangereuses permises mais **verrouillées** (`dry_run`, déverrouillage, phrase `COUPURE POSSIBLE`), jamais d'interdit absolu dans l'interface.

## Méthode d'un lot (1 PR)
1. `git fetch`, `git branch -r`, `gh issue list`, `gh pr list` ; ticket (jalon + label), **« je prends » avant de coder** ; branche depuis `main`.
2. Sonder le vrai Proxmox en lecture seule (schéma réel, `apidoc.js`, pas de mémoire).
3. Code + faux Proxmox strict (méthode et paramètres exacts, sinon 400) + tests, puis mutations (`PYTHONDONTWRITEBYTECODE=1`, `python -B`, base verte) : chaque survivante = un test.
4. Tests ciblés + `test_i18n`, `test_carte`, `test_routes_manifest`, `test_all_routes_need_session`, `test_reprise` (suite entière ≈ 16 min, CI ≈ 8) ; `npm run build` ; `docs/api/<fonction>.md` et parité ; carte.
5. PR avec « NON testé » honnête ; fusionner `main` avant push et avant merge ; merge CI verte.
6. Redéployer (console du CT 116, qui ouvre dans `~/kaji`) :
   `nohup sh -c 'cd ~/kaji && git pull && docker compose -f docker-compose.yml -f docker-compose.tls.yml up -d --build' > /root/redeploy.log 2>&1 &`
   puis lire le journal et `git log --oneline -1`. Si `deploy/Caddyfile` change : `restart tls`.
7. Tester dans l'interface déployée (pages, boutons, fenêtres du lot ; `?v=…` pour recharger), rien ne doit avoir disparu.
8. Captures (PR `docs(captures)`), y compris celles des lots de l'autre agent : `docs/captures.md` + `docs/captures/`, fenêtre 1400×900, plusieurs écrans si page longue, légende en français ; fenêtres fermées sans valider. **Dépôt public** : noms de machines, IP (`10.0.0.x`) et domaines masqués (`MutationObserver`, navigation par `location.hash`), jamais les pages Connexions et Compte ; aucun doublon (`md5`, légende).
9. Fin de lot : mettre à jour « État » et « Reste » ci-dessus en **remplaçant** les lignes (limite testée : 8 000 caractères, 600 par ligne) ; le détail (une entrée datée) va à la fin de `docs/historique.md`.

## Pièges connus
- **Redéployer sans le fichier TLS coupe le HTTPS.** Dans la console du CT, vérifier l'écran avant chaque clic (des clics ratés ont démarré des VM d'Enzo). Un `/api/health` 200 ne prouve rien : recharger deux fois. Caddy répond 200 vide à un `Host` inconnu.
- Extension Chrome : peut **rejouer** un script (une écriture par appel), bloque les retours en `a=b`, `form_input` ne déclenche pas toujours React. Annoncer « essai réel en cours » : un autre agent peut utiliser la VM 115.
- Proxmox : un rôle posé directement sur un chemin remplace ceux hérités de `/` ; écrire la TFA est interdit aux jetons ; `root@pam` seul : `keyctl`, `fuse`, `mount`, `affinity`, `hugepages`, moniteur QEMU ; l'API ne dépose pas de snippet ; après retrait HA, le watchdog reste `armed` quelques minutes (fenêtre de risque à 2 nœuds).
- Git : PR en conflit = aucune CI ; un run peut rester « queued » (commit vide) ; pas de changement de branche pendant des tests. Conflits : `en.json` / `en-server.json` (union des clés), carte à régénérer.
- Route perdue : `test_routes_manifest` ; retrait volontaire : `KAJI_UPDATE_ROUTES=1`, justifier chaque ligne dans la PR. `pgrep -f` / `pkill -f` se reconnaissent : `"[m]otif"`.

## Installer un autre PC
Cloner `Ek8Oxilive/kaji` ; `cd backend && python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt` ; `cd frontend && npm ci`. Kaji par le navigateur (VPN) : c'est Enzo qui se connecte.
