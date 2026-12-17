# Marche et arrêt individuels des VM et CT

`POST /api/connections/{conn_id}/guests/{node}/{gtype}/{vmid}/{action}` accepte `start`, `shutdown`, `stop` et `reboot`. Réponse 202 avec `upid`, `node` et `action`. L’arrêt brutal exige toujours `confirm: true`.

Le corps JSON peut contenir `request_id` (32 chiffres hexadécimaux minuscules aléatoires générés par clic, sinon 422). Une même intention est réservée avant exécution pour cet utilisateur et cette connexion pendant 120 secondes, y compris en cas d’erreur. Un doublon ou une table pleine (4 096 réservations par processus) entraîne un refus 409 audité. Vérifier les tâches avant de relancer. Aucune persistance ni coordination interprocessus. Les clients sans identifiant conservent le comportement historique.
