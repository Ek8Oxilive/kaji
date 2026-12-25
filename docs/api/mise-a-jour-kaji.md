# Mise à jour de Kaji

Mettre Kaji à jour par une commande (`kaji-maj`) ou par un bouton de la page « Mises à jour », et être prévenu des nouvelles versions de la branche `main`.
À ne pas confondre avec les mises à jour des nœuds Proxmox (`mises-a-jour.md`), affichées plus bas sur la même page.

## Installation (une fois, en root, sur la machine de Kaji)

```sh
cd ~/kaji && git pull && sh tools/update.sh --install && kaji-maj
```

`--install` crée la commande `/usr/local/bin/kaji-maj`, les unités systemd `kaji-maj.path` et `kaji-maj.service`, et donne le dossier `maj/demande` au compte du backend (uid 10001).
Le premier `kaji-maj` reconstruit Kaji : c'est lui qui branche les dossiers dans le conteneur et note la version installée. Retrait : `sh tools/update.sh --uninstall`.

| Commande | Effet |
|---|---|
| `kaji-maj` | met à jour en arrière-plan (la console peut se couper) et suit le journal |
| `kaji-maj --log` | relit le journal de la dernière mise à jour (`maj/journal.log`) |
| `kaji-maj --force` | reconstruit même si la version est déjà la bonne |

## Ce que fait le script

1. Refuse, sans rien changer : pas sur la branche `main` (version figée), fichiers suivis modifiés, commits locaux, moins de 1,5 Go libres, backend arrêté, installation par images publiées (`install.sh --image` pour celle-là), mise à jour déjà en cours.
2. Sauvegarde la base avec `tools/backup.sh` dans `~/sauvegardes` (`KAJI_BACKUP_DIR` pour changer). Pas de sauvegarde, pas de mise à jour.
3. `git merge --ff-only origin/main`, puis `docker compose build` pendant que l'ancien Kaji tourne.
4. `up -d`, redémarrage de Caddy, contrôle : `/api/health` à travers nginx, deux fois, et le conteneur `tls` en marche.
5. En cas d'échec du contrôle : ancien code, anciennes images, et base restaurée **seulement si** la nouvelle version en avait changé le schéma (les écritures faites entre la sauvegarde et la restauration sont alors perdues, journal d'audit compris).

Les fichiers Compose sont ceux de l'installation : `docker-compose.tls.yml` est ajouté si `KAJI_TLS_SITE` est réglé ou si le conteneur `tls` existe ; un `COMPOSE_FILE` déjà réglé est respecté.
Le script ne supprime ni images ni sauvegardes : faire le ménage de temps en temps (`docker image prune`, dossier `~/sauvegardes`).

### Retour arrière à la main

Les images d'avant restent étiquetées `kaji-avant-maj-backend` et `kaji-avant-maj-web`. Le journal donne la sauvegarde et le commit.

```sh
cd ~/kaji
git reset --keep <commit d'avant>
docker tag kaji-avant-maj-backend kaji-backend && docker tag kaji-avant-maj-web kaji-web
sh tools/restore.sh ~/sauvegardes/kaji-….db        # seulement si la nouvelle version avait migré la base
docker compose -f docker-compose.yml -f docker-compose.tls.yml up -d --no-build --force-recreate
```

## Bouton de l'interface : ce qui passe par où

| Dossier (hôte) | Vu par le backend | Contenu |
|---|---|---|
| `maj/demande` | écriture | le fichier vide `demande` : un signal |
| `maj/etat` | lecture seule | `service`, `version`, `etat.json` (valeurs fixes et commits) |

Le backend n'a ni socket Docker ni accès à l'hôte. Le service du conteneur retire la demande sans la lire, et lance le script avec des commandes fixes : dépôt, branche et options ne viennent jamais du navigateur.
Un backend compromis pourrait au pire demander une mise à jour vers la branche `main` du dépôt. La confiance reste celle d'une mise à jour à la main : **ce qui est fusionné dans `main` est exécuté sur la machine de Kaji, en root**.

## Nouvelles versions

Kaji interroge `api.github.com/repos/Ek8Oxilive/kaji/compare/<version installée>...main`, sans jeton, au plus toutes les 6 heures (et à la demande, une fois par minute). GitHub voit l'adresse publique et le commit installé.
Désactivable dans la page, ou pour tout le serveur avec `KAJI_UPDATE_CHECK=false`. La vérification automatique suit le planificateur (`KAJI_SCHEDULER`).

Option « Me prévenir par e-mail / Teams » (décochée par défaut) : utilise les canaux réglés dans le rapport de santé (`rapport-sante.md`), même si le rapport hebdomadaire est désactivé ; une fois par version, au plus une fois par jour.

## API (administrateurs seulement)

| Route | Rôle |
|---|---|
| `GET /api/kaji-update` | version, dernier résultat, état de la mise à jour ; n'appelle pas GitHub |
| `POST /api/kaji-update/check` | vérifie maintenant |
| `PUT /api/kaji-update/settings` | `check_enabled`, `notify` |
| `POST /api/kaji-update` | `{"confirm": true}` : demande la mise à jour ; 409 si service absent, mise à jour déjà en cours, mise à jour du cluster, maintenance ou test de restauration en cours |

Chaque action est auditée (`kaji-update-*`), refus compris.

## Non testé

Jamais exécuté avec un vrai Docker Compose, un vrai systemd ni dans le conteneur LXC de Kaji ; jamais appelé le vrai GitHub ; aucun e-mail ni message Teams réel. Les tests (`test_update_script.py`, `test_selfupdate.py`) utilisent de faux `docker` et `systemctl`, un vrai `git` et un faux GitHub.
