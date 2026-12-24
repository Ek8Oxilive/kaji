# Rapport de santé hebdomadaire (#628)

Préfixe `/api/connections/{conn_id}/health-report`. **Propre à Kaji** : une fois par semaine, un résumé des disques (SMART), des certificats, des mises à jour disponibles et des sauvegardes, par e-mail (SMTP) et / ou Microsoft Teams (webhook). Réglage dans la page « Tâches », section « Rapport de santé ».

**Administrateurs seulement**, lecture comprise (les réglages nomment un serveur et des destinataires) ; un compte restreint à un périmètre est refusé comme partout ailleurs.

| Route | Effet |
|---|---|
| `GET` | Réglages (jamais les secrets : `has_password`, `has_webhook`), prochain envoi, dernier résultat |
| `PUT` | Enregistre ; `smtp_password` et `teams_url` remplacent, absents = conservés, `clear_teams_url` retire ; identifiant vide = mot de passe retiré |
| `DELETE ?confirm=true` | Supprime les réglages et les secrets |
| `GET /preview?lang=fr\|en` | Le rapport qui partirait maintenant. N'envoie rien |
| `POST /test?channel=email\|teams&confirm=true` | Envoie le rapport (objet préfixé `[TEST]`) sur un canal, avec les réglages **enregistrés** ; une fois par minute et par canal |

## Contenu
| Rubrique | Source (lecture seule) | Signalé |
|---|---|---|
| Nœuds | `GET /nodes` | nœud hors ligne |
| Disques | `GET /nodes/{n}/disks/list` | santé autre que `PASSED` / `OK` ; usure ≥ `wear_percent` (80). Santé `UNKNOWN` : mentionnée, pas comptée |
| Certificats | `GET /nodes/{n}/certificates/info` | expiré, ou expire avant `cert_days` (30) |
| Mises à jour | `GET /nodes/{n}/apt/update` | paquets en attente, d'après le dernier `apt update` du nœud (Kaji ne le relance pas) |
| Sauvegardes | contenu des stockages (`sauvegardes-manquantes.md`) | VM ou CT sans sauvegarde, ou plus vieille que `backup_days` (7). Droits insuffisants pour tout voir, ou aucun stockage visible faute de droits : aucune machine n’est accusée |

Ce qui n'a pas pu être lu est marqué `[?]` : le rapport ne dit « Tout va bien » que si **tout** a été lu. Cluster injoignable : le rapport part quand même et le dit.

**Droits** : la collecte utilise la même identité que les autres tâches de fond (jeton de service s'il existe, `docs/api/jeton-service.md`). Proxmox demande `Sys.Modify` pour lire la liste des paquets : avec un jeton de service limité, la rubrique « Mises à jour » sort en « lecture refusée », et « Sauvegardes » en « non vérifiées » (Proxmox masque les sauvegardes à ce jeton).

## Envoi et garde-fous
- Une fois par semaine au jour, à l'heure et dans le fuseau réglés ; **un créneau manqué n'est jamais rattrapé**, un envoi échoué n'est pas retenté (le résultat s'affiche et s'audite).
- Mot de passe SMTP et adresse Teams : **chiffrés** (`KAJI_SECRET_KEY`), jamais renvoyés, journalisés ni audités ; couverts par `rotate-secret-key` et `verify` ; supprimés avec la connexion.
- Changer le serveur, le port, le chiffrement ou l'identifiant SMTP **exige de ressaisir le mot de passe**.
- Même règle d'adresse que les webhooks d'alerte, pour le SMTP aussi : adresses publiques seulement, sauf `KAJI_WEBHOOK_ALLOW_PRIVATE=true` (**nécessaire pour un relais de messagerie interne**) ; jamais la boucle locale ni le lien local. Connexion à l'adresse validée.
- SMTP : `starttls` (défaut), `tls` ou `none` (sans identifiants) ; certificat vérifié sur le nom saisi (une autorité interne doit être connue du conteneur). STARTTLS absent : rien n'est envoyé.
- Teams : carte adaptative (webhooks « Workflows »), tronquée à 20 000 caractères ; redirections non suivies.
- Audit : `health-report-save|delete|test` (utilisateur) et `health-report-send` (« rapport de santé »).

## Validation
Faux Proxmox (GET seuls), faux serveur SMTP local avec STARTTLS et authentification, envoi Teams remplacé (`tests/test_health_report.py`). **Non vérifié en réel** : aucun serveur SMTP ni webhook Teams réel, aucun cluster réel (format de `disks/list`, droits), pas de redéploiement.
