# Règles pour les agents (Claude Code ou autre) travaillant sur Kaji

Kaji : interface web pour un cluster Proxmox VE (backend FastAPI, frontend React). Plusieurs agents travaillent en parallèle ; **le dépôt est le seul canal de coordination**. Lis ce fichier en entier avant de coder.

## 0. Qui est qui
| Agent | Étiquette | Rôle |
|---|---|---|
| **PC A** | `agent:pc-a` | Valide en réel et relit les PR ; lots qui exigent le cluster. |
| **PC B** | `agent:pc-b` | Développe avec le faux Proxmox **et valide aussi en réel**, mêmes limites (Enzo, 2026-11-10) ; lots codables sans cluster en priorité. |

D'autres bots (ex. « Kaji S ») suivent les mêmes règles. Si le propriétaire ne t'a pas dit qui tu es, **demande-le avant de commencer**. Ne touche jamais à un ticket pris par un autre (« je prends » ou son label).

## 1. Travail
- **Un lot = un ticket** (milestone ; « je prends » + ton label **avant d'écrire du code**), une branche partie de `main` à jour (`feat/…`, `fix/…`, `docs/…`), une PR rattachée au milestone, CI verte. **Jamais de commit direct sur `main`.**
- **Commits** : `type(Mx/zone): message` (`feat`, `fix`, `docs`, `test`, `refactor`, `chore`, `ci`), terminés par la ligne `Co-Authored-By:` de ton modèle.
- **Autonomie (Enzo, 2026-11-10)** : PC A et PC B font la même chose, en boucle, jusqu'à ce qu'Enzo les arrête : lot → tests **sur le vrai Proxmox quand c'est possible** (§2), sinon sur le faux (ZFS, Ceph, PBS, droits manquants, actions dangereuses) ; le faux strict reste obligatoire en CI → PR → **tu merges toi-même** (`gh pr merge N --merge`) → redéploiement → test dans l'interface déployée → rien n'a disparu (`test_routes_manifest`, suppressions du diff, pages, boutons) → captures → lot suivant, **sans attendre**. Commandes et détail : méthode de `docs/REPRISE.md`.
- **Tu choisis ton lot** : ticket ouvert libre, sinon ligne ⬜ ou 🟡 de `docs/parite-proxmox.md` (crée le ticket).
- Une fonction **sans capture dans `docs/captures.md`** n'est pas terminée.
- **Relecture** : toutes les PR viennent du même compte, personne ne peut « approuver » : relis vraiment le code et les tests avant de merger (PR de l'autre agent comprises).
- **Conflits (« arrangez-vous »)** : `git fetch && git merge origin/main` **juste avant `git push` ET `gh pr merge`**, résous toi-même. `docs/CARTE.md` ne se résout jamais à la main (régénérer). Pas de capture ni de ligne de `README.md` / `docs/captures.md` dans une PR de code.
- **Avant chaque PR** : `python3 tools/carte.py > docs/CARTE.md` ; `docs/REPRISE.md` si l'état change (**remplacer, ne pas empiler** ; détail à la fin de `docs/historique.md` ; `test_reprise.py` borne la taille).
- **PR honnête** : liste précisément ce qui n'est **pas** testé (en réel, ou du tout).

## 2. Cluster réel : bac à sable seulement
- Développe et teste d'abord avec le faux Proxmox (`httpx.MockTransport`, `backend/tests/`).
- En réel, **par l'interface de Kaji déployée** (jamais en tapant le token) : lecture seule, et écritures **réversibles** dans le bac à sable (pool `kaji-test`, VM 115 `kaji-sandbox`, identifiants 117 à 119 pour des machines jetables), tout remis à l'identique. Hors bac à sable : accord d'Enzo. Un envoi réel (test de notification, webhook) : seulement vers une adresse qu'Enzo a choisie.
- **Interdits, quoi qu'il arrive** :
  - toucher au CT 116 `kaji-ct` (c'est Kaji : ni arrêt, ni suppression, ni migration, ni ajout à la HA ; seule sa console sert au redéploiement) ou aux machines 100 à 114 (services d'Enzo) ;
  - activer le pare-feu du datacenter ou d'un nœud ; **appliquer** une configuration réseau ou SDN (réseau et pare-feu : objets inertes seulement) ;
  - demander, lire, saisir ou écrire un mot de passe, un token, des identifiants SMTP ou `KAJI_SECRET_KEY` ; créer ou modifier les tokens du déploiement, fabriquer un token avec `Permissions.Modify`, utiliser un token `root@pam` ;
  - faire soi-même un réglage système ou de sécurité (`.env`, jeton, nœud, HTTPS : `docs/v1-actions-enzo.md`), **même sur demande d'Enzo** : le guider et vérifier en lecture seule ;
  - toucher aux services vitaux `corosync` et `pve-cluster` ; poser une étiquette de version (`v*`).
- **Un seul agent à la fois sur le cluster** : annonce « essai réel en cours » dans le ticket, nettoie avant de rendre la main.
- Refus d'un garde-fou de l'outil : ne pas le contourner, le dire.

## 3. Sécurité : non négociable
- **Aucun secret** (mot de passe, token, clé privée) dans l'audit, les journaux, les erreurs, les réponses d'API, les commits ou les PR. `SecretStr` ; l'audit dit seulement « défini ».
- **Rien n'est transmis tel quel à Proxmox** : chaque champ validé (regex, bornes, listes blanches), champs inconnus ignorés, pas de clé libre.
- **Toute écriture est auditée** (`audit.record` : succès, erreur et refus).
- **Action destructrice ou irréversible** : `confirm=true` côté API, **nom exact** retapé quand des données sont détruites, vérifié côté serveur.
- Les erreurs de validation ne renvoient jamais la valeur saisie (gestionnaire global de `main.py`).

## 4. Architecture
- `backend/app/routers/*.py` : un fichier par fonction, `router`, **chargé automatiquement** : ne modifie pas `main.py`. Route `…/guests/{node}/{type}/{vmid}/<mot>` : garder l'ordre par défaut (`actions`, `ORDER = 90`, passe en dernier ; un test vérifie qu'aucune route n'est masquée).
- Appels Proxmox : `routers/cluster.py::_px(...)` (erreurs en 502/504, sans secret). Validation et construction : `*spec.py`, `hardware.py`.
- **Base** : nouvelle table = `models.py` seul ; **modifier une table existante** = migration numérotée dans `app/migrations.py` en plus, testée depuis une base de l'ancienne version.
- Frontend : `pages`, `components`, `lib` ; TanStack Query ; tâches Proxmox : `lib/tasks.ts` (`runTask`, `LONG_TASK_SECONDS`). Types : un fichier par domaine (`lib/types/<domaine>.ts`), pas dans `api.ts`.
- **Français / anglais** : tout texte visible passe par `tr("Texte français")` avec sa traduction (mêmes `{variables}`) dans `frontend/src/lib/en.json` (`test_i18n.py`, `docs/interface-langue.md`).
- API documentée dans `docs/api/<fonction>.md`, pas dans le README.
- Chaque nouveau fichier porte son rôle (docstring, ou `/** … */` en tête ou devant le composant) : la carte le reprend.

## 5. Tests
- `cd backend && python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/pytest -q` ; `cd frontend && npm ci && npm run build`.
- Les tests ne dépendent jamais de ton `.env` (`conftest.py` fixe les variables).
- Chaque garde-fou testé **séparément**, refus et absence de fuite compris.
- **Des tests qui ont des dents** : casse la protection, le test doit échouer. Vérifie ce que Proxmox fait réellement avant d'affirmer qu'un comportement est correct ; un test qui passe du premier coup est suspect.

## 6. Ce qui fait refuser une PR
CI rouge (carte périmée comprise) · secret qui fuit · paramètre non validé transmis à Proxmox · écriture sans audit · suppression sans confirmation serveur · route masquée par `{action}` · test qui dépend de la machine · « testé en réel » non vérifiable · fichiers hors du périmètre du ticket (surtout `PLAN.md`, `README.md`, `main.py`, `api.ts`).
