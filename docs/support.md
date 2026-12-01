# Politique de support (jalon J4, ticket #460)

> **Statut : en vigueur.** Les versions suivies et les délais ci-dessous ont été décidés par le propriétaire du projet. Ce sont les délais qu'il s'engage à tenir, **seul et sans astreinte** : ce n'est **pas un accord de niveau de service** (SLA).

**Confirmé par le propriétaire le :** 2026-12-01

## Ce que ce support est, et n'est pas
- Kaji est tenu par **une seule personne**, sans astreinte, sans équipe de sécurité dédiée. **Aucun accord de niveau de service** (SLA) ; la licence (MIT) est « sans garantie ».
- Il couvre : les **corrections de sécurité** et les **défauts bloquants** des versions suivies ; l'aide à la mise à jour ; la **documentation** d'exploitation (`docs/runbook.md`).
- Il ne couvre pas : l'installation sur ta machine, la configuration de ton Proxmox, un déploiement exposé sur Internet (Kaji est une « V1 candidate pour un lab interne non exposé », `docs/installation-lab.md`), les versions modifiées localement.

## Versions suivies
| Version | Corrections de sécurité | Défauts bloquants |
|---|---|---|
| `main` et la **dernière** étiquette publiée | oui | oui |
| Toute version plus ancienne, dès la sortie de la suivante | non : mets à jour | non |

Une version candidate (`-rcN`) est suivie jusqu'à la version suivante.

## Signaler une faille
De façon **privée**, par le canal décrit dans `SECURITY.md`. C'est le mainteneur qui répond.

## Délais de correction
Accusé de réception sous **7 jours**, première évaluation (gravité, versions touchées) sous **14 jours**. Les délais ci-dessous se comptent **à partir de la première évaluation** et sont remplis par un **correctif ou un contournement documenté**.

| Gravité | Correctif ou contournement documenté | Publication |
|---|---|---|
| **Critique** (exécution de code à distance, contournement de l'authentification, fuite de secrets) | **7 jours** | version corrective, annonce dans `CHANGELOG.md` (rubrique « Sécurité ») |
| **Élevée** (élévation de droits, fuite de données limitée) | **14 jours** | idem |
| **Moyenne** | **30 jours** | prochaine version |
| **Faible** | prochaine version | prochaine version |

Une faille dans une image de base ou une dépendance : le workflow « SBOM et audit » (`docs/sbom.md`) la signale chaque lundi ; la conduite à tenir est au runbook § 6.7.

## Mettre à jour, et revenir en arrière
Procédure : `docs/runbook.md` § 5 (sauvegarde, `git checkout <étiquette>`, reconstruction **avec les deux fichiers Compose** si le HTTPS est actif, `migrations status`, `verify`). 

**Retour arrière : les migrations de la base ne se défont pas.** Une base plus récente que le code est **refusée au démarrage**. Revenir à une ancienne étiquette exige donc de **restaurer la sauvegarde faite avant la mise à jour** (`tools/restore.sh`) : tout ce qui a été écrit depuis cette sauvegarde est perdu. **Toujours sauvegarder avant de mettre à jour** ; la CI migre des bases d'exemple de chaque version vers le code courant, et rejoue mise à jour et retour arrière avec le vrai Docker (`tools/essai_docker.sh mise-a-jour`) ; **pas par un tiers** (`docs/runbook.md`).

## Fin de support d'une version
Une version n'est plus suivie dès la sortie de la suivante, annoncée dans `CHANGELOG.md`.
