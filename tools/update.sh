#!/bin/sh
# Mise à jour de Kaji en une commande : sauvegarde, git, construction, démarrage, contrôle, retour arrière si le contrôle échoue. Voir docs/api/mise-a-jour-kaji.md.
#
#   kaji-maj                 lance la mise à jour EN ARRIÈRE-PLAN (la console peut se couper) et suit le journal
#   kaji-maj --log           relit le journal de la dernière mise à jour
#   kaji-maj --force         reconstruit même si Kaji est déjà à jour
#   sh tools/update.sh --install     une fois, en root : commande `kaji-maj` et service systemd du bouton de l'interface
#   sh tools/update.sh --uninstall   retire la commande et le service
#
# Internes : --run (le travail), --demande (lancé par systemd quand l'interface dépose maj/demande/demande).
# SÉCURITÉ : la demande de l'interface n'est qu'un SIGNAL. Son contenu n'est jamais lu ; le dépôt, la branche et les commandes sont fixes.
# L'état est écrit dans maj/etat (lecture seule pour le backend) ; le journal (maj/journal.log) n'est pas monté dans le conteneur.

KAJI_DIR_DEFAUT=""          # rempli par --install dans la copie /usr/local/bin/kaji-maj
BRANCHE=main

say() { printf '%s %s\n' "$(date '+%H:%M:%S')" "$*"; }
die() { printf 'ERREUR : %s\n' "$*" >&2; exit 1; }
now() { date -u '+%Y-%m-%dT%H:%M:%SZ'; }

ecrire() {          # ecrire FICHIER CONTENU : atomique, lisible par le conteneur
  printf '%s\n' "$2" > "$ETAT/.tmp" && chmod 644 "$ETAT/.tmp" && mv -f "$ETAT/.tmp" "$ETAT/$1"
}
etat() {            # etat CODE : publie l'état (valeurs fixes et identifiants de commit seulement, jamais de texte libre)
  CODE=$1
  FIN=""; [ "$CODE" = en_cours ] || FIN=$(now)
  ecrire etat.json "{\"etat\":\"$CODE\",\"etape\":\"$ETAPE\",\"de\":\"$ANCIEN\",\"vers\":\"$CIBLE\",\"debut\":\"$DEBUT\",\"fin\":\"$FIN\"}"
}
etape() { ETAPE=$1; etat en_cours; say "== $2"; }

# Fichiers Compose de l'installation : ceux que l'utilisateur a réglés (COMPOSE_FILE), sinon ceux qui sont réellement en service. Le fichier TLS n'est jamais oublié.
choisir_compose() {
  [ -z "${COMPOSE_FILE:-}" ] || return 0
  ! grep -q '^COMPOSE_FILE=' .env 2>/dev/null || return 0
  liste=docker-compose.yml
  if [ -f docker-compose.tls.yml ]; then
    if grep -q '^KAJI_TLS_SITE=.' .env 2>/dev/null \
       || docker compose -f docker-compose.yml -f docker-compose.tls.yml ps -a --services 2>/dev/null | grep -qx tls; then
      liste=$liste:docker-compose.tls.yml
    fi
  fi
  [ ! -f docker-compose.override.yml ] || liste=$liste:docker-compose.override.yml
  COMPOSE_FILE=$liste
  export COMPOSE_FILE
}
avec_tls() { docker compose ps -a --services 2>/dev/null | grep -qx tls; }

sain() {            # sain [ESSAIS] : le backend répond À TRAVERS nginx, deux fois de suite ; Caddy tourne
  essai=0; bons=0; max=${1:-${KAJI_MAJ_ESSAIS:-30}}
  while [ "$essai" -lt "$max" ]; do
    if docker compose exec -T web wget -q -O /dev/null http://127.0.0.1/api/health >/dev/null 2>&1; then
      bons=$((bons + 1)); [ "$bons" -lt 2 ] || break
    else
      bons=0
    fi
    essai=$((essai + 1)); sleep "${KAJI_MAJ_PAUSE:-3}"
  done
  [ "$bons" -ge 2 ] || return 1
  ! avec_tls || docker compose ps --status running --services 2>/dev/null | grep -qx tls
}

# Retient l'image en service d'un service (nom et identifiant) et l'étiquette pour qu'elle survive à la construction.
retenir() {
  cid=$(docker compose ps -a -q "$1" 2>/dev/null | head -n 1)
  [ -n "$cid" ] || return 0
  id=$(docker inspect -f '{{.Image}}' "$cid") && nom=$(docker inspect -f '{{.Config.Image}}' "$cid") || return 0
  docker tag "$id" "kaji-avant-maj-$1:latest" && printf '%s %s\n' "$id" "$nom" >> "$IMAGES"
}

revenir() {         # revenir DEMARRER(oui|non) : code, images et (si le schéma a changé) base d'avant
  say "== Retour à la version d'avant"
  [ "$(git rev-parse HEAD)" = "$ANCIEN" ] || git reset --quiet --keep "$ANCIEN" || { say "git reset impossible"; return 1; }
  while read -r id nom; do docker tag "$id" "$nom" || return 1; done < "$IMAGES"
  [ "$1" = oui ] || return 0
  if [ "$SCHEMA_NOUVEAU" -gt "$SCHEMA_ANCIEN" ]; then
    say "La nouvelle version a changé le schéma de la base : restauration de $SAUVEGARDE"
    sh tools/restore.sh "$SAUVEGARDE" --yes || return 1
  fi
  docker compose up -d --no-build --force-recreate --wait --wait-timeout 240 || return 1
  ! avec_tls || docker compose restart tls || return 1
  sain
}

echec() {           # echec MESSAGE : avant tout changement de conteneur
  say "ÉCHEC : $1"
  etat echec
  exit 1
}

fin_inattendue() {
  if [ "${CODE:-}" = en_cours ]; then
    say "Interrompu pendant l'étape « $ETAPE »."
    case "$ETAPE" in demarrage|controle|retour) etat casse ;; *) etat echec ;; esac          # après le démarrage, on ne sait plus ce qui tourne
  fi
  rm -f "$IMAGES"
}

executer() {
  [ -d .git ] || die "$KAJI_DIR n'est pas un dépôt Kaji"
  command -v flock >/dev/null 2>&1 || die "flock est absent (paquet util-linux)"
  exec 9> maj/verrou
  flock -n 9 || die "une mise à jour est déjà en cours (kaji-maj --log)"
  [ ! -f maj/journal.log ] || mv -f maj/journal.log maj/journal.precedent.log
  ( umask 077; : > maj/journal.log )
  exec > maj/journal.log 2>&1

  ETAPE=preparation; DEBUT=$(now); ANCIEN=""; CIBLE=""; IMAGES=maj/.images.$$; : > "$IMAGES"
  trap fin_inattendue EXIT
  trap 'exit 1' HUP INT TERM
  chmod 755 "$ETAT"
  etat en_cours
  say "== Préparation"
  [ -f .env ] || echec ".env absent"
  docker compose version >/dev/null 2>&1 || echec "Docker Compose ne répond pas"
  [ "$(git symbolic-ref --quiet --short HEAD)" = "$BRANCHE" ] || echec "le dépôt n'est pas sur la branche $BRANCHE (version figée ?) : mise à jour à la main"
  [ -z "$(git status --porcelain --untracked-files=no -- . ':(exclude)maj')" ] || echec "des fichiers suivis par git ont été modifiés : git status"
  libre=$(df -Pk . | awk 'NR==2 {print $4}')
  [ "${libre:-0}" -ge "${KAJI_MAJ_MIN_LIBRE_KO:-1500000}" ] || echec "moins de 1,5 Go libres sur le disque (docker image prune)"
  choisir_compose
  cid=$(docker compose ps -a -q backend 2>/dev/null | head -n 1)
  if [ -n "$cid" ]; then
    case "$(docker inspect -f '{{.Config.Image}}' "$cid" 2>/dev/null)" in
      ghcr.io/*) echec "installation par images publiées : mets à jour avec « sh install.sh --image »" ;;
    esac
  fi

  ETAPE=telechargement; etat en_cours; say "== Recherche de la nouvelle version"
  git fetch --quiet origin "$BRANCHE" || echec "téléchargement impossible (réseau, GitHub)"
  CIBLE=$(git rev-parse "origin/$BRANCHE") || echec "origin/$BRANCHE introuvable"
  ANCIEN=$(cat "$ETAT/version" 2>/dev/null)
  git cat-file -e "$ANCIEN^{commit}" 2>/dev/null || ANCIEN=$(git rev-parse HEAD)
  if [ -z "$FORCE" ] && [ "$(cat "$ETAT/version" 2>/dev/null)" = "$CIBLE" ] && [ "$(git rev-parse HEAD)" = "$CIBLE" ] && sain 3; then
    say "Kaji est déjà à jour."
    etat a_jour; exit 0
  fi
  git merge-base --is-ancestor HEAD "$CIBLE" || echec "le dépôt local a des commits absents de GitHub : mise à jour à la main"

  etape sauvegarde "Sauvegarde de la base"
  SCHEMA_ANCIEN=$(docker compose exec -T backend python -m app.migrations status 2>/dev/null | sed -n "s/.*'current': \([0-9]*\).*/\1/p")
  [ -n "$SCHEMA_ANCIEN" ] || echec "le backend ne répond pas : impossible de sauvegarder la base, rien n'a été changé"
  DEST=${KAJI_BACKUP_DIR:-$HOME/sauvegardes}
  sortie=$(sh tools/backup.sh "$DEST" 2>&1) || { printf '%s\n' "$sortie"; echec "sauvegarde échouée, rien n'a été changé"; }
  printf '%s\n' "$sortie"
  SAUVEGARDE=$(printf '%s\n' "$sortie" | sed -n 's/^Base sauvegardée : //p' | tail -n 1)
  [ -s "$SAUVEGARDE" ] || echec "fichier de sauvegarde introuvable, rien n'a été changé"
  retenir backend; retenir web

  etape telechargement "Récupération du code"
  git merge --quiet --ff-only "$CIBLE" || echec "git merge --ff-only refusé"
  SCHEMA_NOUVEAU=$(grep -c '^    Migration(' backend/app/migrations.py 2>/dev/null) || SCHEMA_NOUVEAU=0

  etape construction "Construction (quelques minutes ; l'ancien Kaji reste en service)"
  if ! docker compose build; then
    revenir non || say "Retour du code incomplet : vérifie « git log -1 »."
    echec "construction échouée, Kaji n'a pas été redémarré"
  fi

  etape demarrage "Démarrage de la nouvelle version"
  if docker compose up -d --wait --wait-timeout 240 && { ! avec_tls || docker compose restart tls; }; then
    etape controle "Contrôle de santé"
    if sain; then
      ecrire version "$CIBLE"
      etat reussie
      say "Mise à jour réussie : $(git log -1 --format='%h %s' "$CIBLE")"
      actualiser_commande
      exit 0
    fi
  fi

  say "La nouvelle version ne répond pas correctement."
  docker compose logs --tail 60 backend web 2>&1 || true
  ETAPE=retour; etat en_cours
  if revenir oui; then
    etat annulee
    say "Retour arrière réussi : l'ancienne version répond. Sauvegarde : $SAUVEGARDE"
  else
    etat casse
    say "Retour arrière INCOMPLET. Sauvegarde : $SAUVEGARDE ; images : kaji-avant-maj-backend, kaji-avant-maj-web ; voir docs/api/mise-a-jour-kaji.md."
  fi
  exit 1
}

# La commande installée est une copie : on la rafraîchit après une mise à jour réussie (un retour arrière du dépôt ne la retire pas).
copier_commande() {
  sed "s|^KAJI_DIR_DEFAUT=.*|KAJI_DIR_DEFAUT=\"$KAJI_DIR\"          # rempli par --install|" "$KAJI_DIR/tools/update.sh" > "$COMMANDE.tmp" \
    && chmod 755 "$COMMANDE.tmp" && mv -f "$COMMANDE.tmp" "$COMMANDE"
}
actualiser_commande() { [ ! -f "$COMMANDE" ] || copier_commande || say "(commande $COMMANDE non rafraîchie)"; }

installer() {
  [ "$(id -u)" -eq 0 ] || [ -n "${KAJI_MAJ_SANS_ROOT:-}" ] || die "à lancer en root"
  command -v systemctl >/dev/null 2>&1 || die "systemd est absent : le bouton de l'interface ne peut pas être installé (la commande « sh tools/update.sh » marche quand même)"
  case "$KAJI_DIR" in *[!A-Za-z0-9_./-]*) die "le chemin de Kaji contient un caractère inattendu : $KAJI_DIR" ;; esac
  chmod 755 maj/etat
  # uid 10001 = utilisateur du backend (backend/Dockerfile) : lui seul (et root) peut déposer une demande.
  chown "${KAJI_MAJ_UID:-10001}" maj/demande && chmod 700 maj/demande || die "impossible de donner maj/demande au backend"
  copier_commande || die "écriture de $COMMANDE impossible"
  mkdir -p "$UNITES"
  cat > "$UNITES/kaji-maj.service" <<UNIT
[Unit]
Description=Mise à jour de Kaji (demandée par l'interface)
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
Environment=HOME=$HOME
Environment=KAJI_DIR=$KAJI_DIR
ExecStart=$COMMANDE --demande
UNIT
  cat > "$UNITES/kaji-maj.path" <<UNIT
[Unit]
Description=Attend une demande de mise à jour de Kaji

[Path]
PathExists=$KAJI_DIR/maj/demande/demande
Unit=kaji-maj.service

[Install]
WantedBy=multi-user.target
UNIT
  rm -rf -- maj/demande/demande          # une vieille demande ne doit pas partir toute seule
  systemctl daemon-reload && systemctl enable --now kaji-maj.path || die "systemd a refusé d'activer kaji-maj.path"
  ecrire service "installé le $(now)"
  echo "Installé. Commande : kaji-maj. Lance-la maintenant une fois pour brancher le bouton de l'interface."
}

desinstaller() {
  [ "$(id -u)" -eq 0 ] || [ -n "${KAJI_MAJ_SANS_ROOT:-}" ] || die "à lancer en root"
  systemctl disable --now kaji-maj.path 2>/dev/null || true
  rm -f "$UNITES/kaji-maj.path" "$UNITES/kaji-maj.service" "$COMMANDE" "$ETAT/service"
  systemctl daemon-reload 2>/dev/null || true
  echo "Commande et service retirés."
}

lancer() {          # en arrière-plan, détaché de la console, puis suivi du journal
  command -v flock >/dev/null 2>&1 || die "flock est absent (paquet util-linux)"
  flock -n maj/verrou true || die "une mise à jour est déjà en cours (kaji-maj --log)"
  moi=$KAJI_DIR/tools/update.sh
  [ ! -f "$COMMANDE" ] || moi=$COMMANDE
  [ ! -f maj/journal.log ] || mv -f maj/journal.log maj/journal.precedent.log
  KAJI_DIR=$KAJI_DIR nohup setsid sh "$moi" --run ${FORCE:+--force} >/dev/null 2>&1 &
  echo "Mise à jour lancée en arrière-plan : elle continue même si la console se coupe. Pour relire : kaji-maj --log"
  i=0
  while [ ! -f maj/journal.log ] && [ "$i" -lt 20 ]; do i=$((i + 1)); sleep 0.5; done
  [ -f maj/journal.log ] || die "la mise à jour n'a pas démarré"
  suivre
}

suivre() {
  [ -f maj/journal.log ] || { echo "Aucun journal."; return 0; }
  vu=0
  while :; do
    total=$(wc -l < maj/journal.log)
    [ "$total" -lt "$vu" ] && vu=0
    [ "$total" -le "$vu" ] || { sed -n "$((vu + 1)),${total}p" maj/journal.log; vu=$total; }
    flock -n maj/verrou true 2>/dev/null && break
    sleep 2
  done
  sed -n "$((vu + 1)),\$p" maj/journal.log
}

principal() {
  set -u
  umask 022
  KAJI_DIR=${KAJI_DIR:-$KAJI_DIR_DEFAUT}
  [ -n "$KAJI_DIR" ] || KAJI_DIR=$(cd "$(dirname "$0")/.." && pwd)
  cd "$KAJI_DIR" 2>/dev/null && [ -f docker-compose.yml ] || die "Kaji introuvable dans « $KAJI_DIR »"
  HOME=${HOME:-/root}; export HOME
  ETAT=maj/etat
  COMMANDE=${KAJI_MAJ_COMMANDE:-/usr/local/bin/kaji-maj}
  UNITES=${KAJI_MAJ_UNITES:-/etc/systemd/system}
  mkdir -p maj/demande "$ETAT"

  MODE=lancer; FORCE=""
  for arg in "$@"; do
    case "$arg" in
      --run) MODE=executer ;;
      --demande) MODE=demande ;;
      --force) FORCE=1 ;;
      --log) MODE=suivre ;;
      --install) MODE=installer ;;
      --uninstall) MODE=desinstaller ;;
      -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
      *) die "option inconnue : $arg (voir --help)" ;;
    esac
  done
  case "$MODE" in
    demande)
      # Retirée AVANT de travailler (sinon systemd relancerait en boucle) et jamais lue. rm -rf ne suit pas les liens symboliques.
      rm -rf -- maj/demande/demande
      executer ;;
    *) "$MODE" ;;
  esac
}

# Tout sur une ligne : le shell a lu le script en entier avant que `git merge` ne le remplace.
principal "$@"; exit
