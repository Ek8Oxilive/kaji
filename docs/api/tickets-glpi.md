# Tickets GLPI ouverts par les alertes (#640)

**Propre à Kaji.** Une alerte dont la règle a la case « Ticket GLPI » cochée ouvre un ticket toute seule. Page « Tâches » : case dans « Alertes », réglages dans « Tickets GLPI ». Un seul GLPI pour tout Kaji. **Désactivé par défaut**, case **décochée** par défaut (les règles n'ont pas de gravité : c'est la case qui dit qu'une alerte est grave).

## Versions de GLPI
Kaji utilise `apirest.php` : même API de **GLPI 9.4 à 11** (toujours présente dans la branche de développement qui suit). La nouvelle API (`api.php`, OAuth2) n'existe qu'à partir de la 11 : elle couvrirait moins de versions. Avant la 9.4, le ticket s'ouvrirait mais pas le suivi (`ITILFollowup` n'existe pas) ; non pris en charge.
Sources : `apirest.md` et code de l'API des branches 9.4, 9.5, 10.0 et 11.0 du dépôt `glpi-project/glpi`.

## À préparer dans GLPI
1. **Configuration > Générale > API** : activer l'API REST et la connexion par jeton externe. (En 11, c'est l'API « héritée ».)
2. Au même endroit, un **client d'API** « Kaji » : actif, limité à l'adresse IP de Kaji, avec un jeton d'application (App-Token).
3. Un **compte** réservé à Kaji, avec un profil qui peut **voir et créer des tickets** et **ajouter un suivi**, sur l'entité voulue. Voir tous les tickets de l'entité est préférable : c'est ce qui permet de retrouver un ticket après une réponse perdue.
4. Dans les préférences de ce compte, générer le **jeton d'API** (user_token).
5. Facultatif : numéros de l'entité et de la catégorie (visibles dans l'adresse de leur fiche, `id=…`).

Côté Kaji : GLPI en **https** obligatoire (les jetons ne partent jamais en clair). GLPI sur une adresse interne : `KAJI_WEBHOOK_ALLOW_PRIVATE=true` dans `.env`, puis redémarrer (même option que les webhooks). Certificat signé par une autorité interne : coller le certificat **public** de cette autorité dans les réglages.

## API (administrateurs seulement, lecture comprise)
| Route | Effet |
|---|---|
| `GET /api/glpi` | Réglages, sans les jetons (`has_app_token`, `has_user_token`), et compteurs (`stats`) |
| `PUT /api/glpi` | Enregistre ; `app_token` / `user_token` remplacent, absents = conservés, `clear_app_token` retire. **Changer l'adresse exige de ressaisir les jetons.** Relance les tickets en échec dont l'alerte dure encore |
| `DELETE /api/glpi?confirm=true` | Supprime réglages et jetons (les tickets restent dans GLPI) |
| `POST /api/glpi/test` | Ouvre une session, vérifie entité, catégorie et droits. **Lectures seulement, aucun ticket créé.** Une fois toutes les 10 s |

Règles d'alerte : champ `open_ticket` (absent d'un `PUT` : inchangé). `GET …/alerts/events` : champ `ticket` (`state`, numéro, lien, raison d'un échec), visible par tout utilisateur de Kaji.

## Un seul ticket par alerte
- La ligne d'envoi (`glpi_tickets`) est enregistrée avec le passage de l'alerte en « en alerte » ; l'envoi se fait dans une **boucle à part** (15 s) : un GLPI lent ne retarde pas les alertes.
- Chaque ticket porte une référence aléatoire (`KAJI-…`) dans son titre et sa description. L'envoi est noté **avant** de partir ; après une réponse perdue ou un redémarrage, Kaji cherche d'abord cette référence dans toutes les entités du compte. Recherche impossible = rien n'est créé.
- **Essais** : après 2, 5, 15, 30, 60, 120 puis 240 min ; au 8e échec, abandon, visible dans l'alerte et dans l'audit.
- **Résolution** : un suivi public est ajouté, le ticket n'est **jamais fermé**. Une tâche en échec n'a pas de résolution, donc pas de suivi.
- **Rafale** : N tickets par heure au plus (10 par défaut, 1 à 100), toutes connexions confondues. Au-delà, l'alerte attend et n'ouvre son ticket que si elle dure encore ; signalé dans l'alerte, dans la section « Tickets GLPI » et dans l'audit (`glpi-cap`).

## Garde-fous
- Jetons **chiffrés** (`KAJI_SECRET_KEY`), jamais renvoyés, journalisés ni audités ; couverts par `rotate-secret-key` et `verify`.
- Adresse contrôlée à l'enregistrement et à l'envoi (`alerts.safe_address`), connexion à l'adresse validée, certificat vérifié sur le nom, redirections et proxys ignorés, 5 s pour se connecter, 10 s par appel, réponse limitée à 2 Mo.
- Les messages de GLPI ne sont jamais recopiés (seulement son code `ERROR_…`). Contenu du ticket échappé, chevrons remplacés par `‹ ›` (GLPI 9.5 décode les entités HTML avant l'affichage).
- Audit : `glpi-save|test|delete` (utilisateur), `glpi-ticket|followup|cap` (« tickets GLPI »).

## Limites
- **Jamais essayé avec un vrai GLPI** : faux GLPI strict écrit d'après le code source (`tests/fake_glpi.py`, `test_glpi.py`, `test_glpi_settings.py`). Le bouton « Tester la connexion » est la première chose à essayer.
- Doublon encore possible si le compte ne peut pas voir le ticket qu'il vient de créer, ou si la référence est retirée du titre **et** de la description avant le nouvel essai.
- Connexion par identifiant et mot de passe non prise en charge. Un gabarit de ticket avec d'autres champs obligatoires fait refuser le ticket.
- Le ticket s'ouvre au **déclenchement** : cocher la case pendant qu'une alerte est déjà en cours n'en ouvre pas pour elle.
- Désactiver GLPI abandonne les tickets pas encore partis. Kaji arrêté : rien n'est surveillé.
