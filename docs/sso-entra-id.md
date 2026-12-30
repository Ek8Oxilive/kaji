# SSO avec Microsoft Entra ID

Se connecter à Kaji avec son compte Microsoft 365. Fonctionnement et sécurité : `docs/api/sso.md`. **Jamais essayé avec un vrai locataire Entra** : la découverte et les clés publiques de Microsoft ont été lues par le code de Kaji (2026-12-30), la connexion elle-même repose sur un faux fournisseur (`backend/tests/test_sso.py`).

Garde un **compte administrateur local** : il reste le secours si Microsoft est injoignable. Il n'est jamais relié à un compte Microsoft par son nom seul.

## 1. Réseau
| De | Vers | Port |
|---|---|---|
| la machine qui héberge Kaji | `login.microsoftonline.com` (et un DNS qui le résout) | 443 (HTTPS), sortant |
| le navigateur | les pages de connexion Microsoft, comme pour Microsoft 365 | 443 |

Rien n'est à ouvrir **depuis** Internet vers Kaji : le retour passe par le navigateur. Filtrer par nom de domaine : les adresses IP de Microsoft changent. Un pare-feu qui déchiffre le HTTPS casse la connexion (Kaji vérifie le certificat). Heure de la machine à jour (1 minute de tolérance).

## 2. Dans Entra (<https://entra.microsoft.com>)
Les libellés du portail peuvent varier.
1. **Inscriptions d'applications → Nouvelle inscription** : nom `Kaji` ; comptes de **cet annuaire uniquement** ; URI de redirection de type **Web** : `https://<adresse de Kaji>/api/auth/oidc/callback`, avec l'adresse et le port tapés dans le navigateur.
2. **Vue d'ensemble** : noter l'**ID d'application (client)** et l'**ID de l'annuaire (locataire)**.
3. **Certificats et secrets → Nouveau secret client** : copier la **Valeur** (pas l'« ID de secret ») directement dans Kaji. Noter sa date de fin : passé cette date, le SSO s'arrête.
4. **Rôles d'application → Créer** : types de membres « Utilisateurs/Groupes », valeurs `Kaji.Admin` et `Kaji.Operateur`.
5. **Applications d'entreprise → Kaji → Propriétés** : **Affectation obligatoire = Oui**. Sans cela, toute personne de l'annuaire pourrait obtenir un compte en lecture seule.
6. **Applications d'entreprise → Kaji → Utilisateurs et groupes** : affecter les personnes à leur rôle. Affecter un **groupe** demande Entra ID P1 ou P2 ; les groupes imbriqués ne comptent pas.

Pourquoi des rôles d'application plutôt que `groups` : Entra met des identifiants d'objet dans `groups`, et n'y met plus la liste au-delà de 200 groupes.

## 3. Dans Kaji (**Compte → Authentification… → SSO**)
| Champ | Valeur |
|---|---|
| Adresse du fournisseur (émetteur) | `https://login.microsoftonline.com/<ID de l'annuaire>/v2.0` (ni `common`, ni `organizations`) |
| Identifiant du client | l'ID d'application (client) |
| Adresse de retour | exactement celle déclarée dans Entra (préremplie) |
| Périmètres demandés | `openid profile` |
| Champ qui désigne le compte de Kaji | `preferred_username` |
| Domaine à retirer du nom | la partie après le `@` des identifiants Microsoft, par exemple `exemple.fr` |
| Champ des groupes dans le jeton | `roles` |
| Groupe administrateur de Kaji | `Kaji.Admin` |
| Groupe opérateur de Kaji | `Kaji.Operateur` |
| Texte du bouton de connexion | `Microsoft` |
| Secret du client | la Valeur du secret |
| Créer le compte à la première connexion | coché |
| Rôle par défaut | Lecture seule |
| Autoriser les administrateurs | coché |

**Un membre de `Kaji.Admin` est administrateur de Kaji, donc de Proxmox.** « Tester la connexion » vérifie seulement que Kaji joint Microsoft et que l'émetteur est bon, **pas** le secret ni l'adresse de retour. Puis « Enregistrer ».

## 4. Essai
Garder la session administrateur ouverte. Dans une **fenêtre privée** : bouton « Se connecter avec Microsoft » (en premier ; « Compte local » en dessous reste le secours), connexion, puis vérifier le nom (`prenom.nom`) et le rôle dans **Compte**. Recommencer avec une personne non affectée : Microsoft doit la refuser.

## 5. Retour arrière
**Compte → Authentification… → SSO → Retirer mes réglages…** : le bouton disparaît, le mot de passe local continue de marcher. Une session déjà ouverte dure jusqu'à son expiration.

## 6. Dépannage
Une page d'erreur **chez Microsoft** (code `AADSTS…`) se règle dans Entra : `AADSTS50011` = adresse de retour différente, `AADSTS50105` = personne non affectée. De retour dans Kaji avec un refus, le journal d'audit (`login-sso`) donne le motif :

| Motif | À vérifier |
|---|---|
| fournisseur injoignable | flux 443 vers `login.microsoftonline.com`, DNS, déchiffrement HTTPS |
| réponse du fournisseur illisible | idem (page d'un proxy à la place de la réponse) |
| émetteur annoncé différent de celui configuré | l'ID de l'annuaire dans l'émetteur, `/v2.0` à la fin, pas `common` |
| échange du code impossible / le fournisseur a refusé le code | secret faux (ID à la place de la Valeur) ou expiré, adresse de retour, flux réseau |
| état de connexion absent ou expiré | plus de 10 minutes, ou adresse de Kaji différente entre le départ et le retour |
| jeton refusé (signature, émetteur, audience ou expiration) | identifiant du client, heure de la machine |
| nom absent du jeton | champ `preferred_username`, périmètre `profile` |
| nom refusé : il contient « @ » | remplir « Domaine à retirer du nom » |
| nom refusé : domaine absent ou différent de celui réglé | le domaine de l'identifiant Microsoft de la personne (pas forcément celui de son e-mail) ; invité |
| nom refusé : avant le « @ »… | invité, ou nom avec un caractère non admis |
| un compte administrateur existant n'est jamais relié par son nom seul | un administrateur local porte déjà ce nom : le secours doit porter un autre nom (par exemple `admin`) |
| ce nom de compte est déjà relié à une autre identité | compte Microsoft recréé, ou nom repris par une autre personne |
| plusieurs comptes de Kaji portent ce nom à la casse près | supprimer le compte en trop |
| aucun compte de Kaji pour cette personne | cocher « Créer le compte à la première connexion » |

Après 5 refus en 5 minutes, l'adresse est bloquée quelques minutes.

## Sources
Documentation Microsoft Learn (Microsoft identity platform, lue le 2026-12-30) : `id-token-claims-reference`, `v2-protocols-oidc`, `v2-oauth2-auth-code-flow`, `reply-url`, `howto-add-app-roles-in-apps`, `optional-claims`, `assign-user-or-group-access-portal`. **Non confirmé par ces pages** : une adresse de retour en `https` sur une **IP privée** (seuls `https`, la correspondance exacte et la prise en compte du port y sont écrits) ; si Entra la refuse, donner un nom DNS à Kaji. La durée maximale d'un secret, l'affichage unique de sa Valeur et les codes `AADSTS` ci-dessus ne viennent pas non plus de ces pages.
