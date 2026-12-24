# Supervision par Zabbix (#639)

**Propre à Kaji.** Zabbix vient LIRE l'état de Kaji (élément « HTTP agent », JSON) : nœuds, quorum, Ceph, sauvegardes et alertes, pour chaque connexion Proxmox. Kaji n'envoie rien. Réglage : page « Compte », section « Administration », carte « Supervision (Zabbix) » (administrateurs).

| Route | Accès | Effet |
|---|---|---|
| `GET /api/monitoring/status?backup_days=7` | jeton de supervision, dans `Authorization: Bearer kajimon_…` | L'état, voir plus bas. `backup_days` : 1 à 365 |
| `GET /api/monitoring/tokens` | administrateur | Jetons : nom, auteur, dernière lecture. Jamais le jeton |
| `POST /api/monitoring/tokens` `{name}` | administrateur | Crée un jeton, renvoyé **par cette seule réponse** ; 5 au plus |
| `DELETE /api/monitoring/tokens/{id}?confirm=true` | administrateur | Révoque ; effet immédiat |

## Mise en place
1. **HTTPS.** Kaji doit être servi en HTTPS (`docs/deploiement.md`), sinon le jeton circule en clair.
2. **Jeton.** Dans Kaji : Compte → « Supervision… » → nom (ex. `zabbix`) → « Créer le jeton ». Copie-le tout de suite.
3. **Modèle.** Même fenêtre : « Télécharger le modèle Zabbix » (dans le dépôt : `frontend/public/zabbix/kaji-zabbix-7.0.yaml`). Dans Zabbix : Collecte de données → Modèles → Importer.
4. **Certificat.** Avec le certificat interne de Kaji (Caddy, `tls internal`), fais approuver son autorité par la machine qui interroge Kaji (serveur Zabbix, ou proxy si l'hôte passe par un proxy) :
   - sur la machine de Kaji : `docker compose -f docker-compose.yml -f docker-compose.tls.yml cp tls:/data/caddy/pki/authorities/local/root.crt ./kaji-root.crt`, puis copie ce fichier (public, sans secret) sur la machine Zabbix ;
   - Zabbix installé par paquets, `SSLCALocation` non défini (cas par défaut) : autorités du système. Debian, Ubuntu : `cp kaji-root.crt /usr/local/share/ca-certificates/ && update-ca-certificates`. RHEL, Rocky, Alma : `cp kaji-root.crt /etc/pki/ca-trust/source/anchors/ && update-ca-trust`. Puis redémarre `zabbix-server` (ou `zabbix-proxy`) ;
   - `SSLCALocation` défini : c'est un DOSSIER à noms hachés ; copie le fichier dedans, puis `openssl rehash <dossier>` ;
   - Zabbix en conteneur officiel : monte le fichier dans `/var/lib/zabbix/ssl/ssl_ca/`, **lisible par tous (`chmod 644`)**, puis redémarre le conteneur (le hachage est fait au démarrage).
   - Contrôle : `curl --cacert kaji-root.crt https://<adresse de Kaji>/api/health` répond `{"status":"ok"}`.

   **Ne désactive pas** « SSL verify peer » ni « SSL verify host » (activés dans le modèle, alors que Zabbix les laisse désactivés par défaut) : sans eux, n'importe quelle machine du réseau peut se faire passer pour Kaji et recevoir le jeton. L'autorité vaut 10 ans ; elle change si le volume `caddy-data` est perdu.
5. **Hôte.** Crée un hôte (aucune interface nécessaire), attache le modèle « Kaji by HTTP », puis dans ses macros : `{$KAJI.URL}` = l'adresse de Kaji en `https://`, sans barre finale, **exactement celle du certificat** (`KAJI_TLS_SITE` ou `KAJI_TLS_NAME`) ; `{$KAJI.TOKEN}` = le jeton, de type « Texte secret ».
6. **Contrôle.** Hôte → Éléments → « Kaji : lecture de l'état » → « Exécuter maintenant », puis Dernières données. Clusters et nœuds apparaissent en une à deux minutes. Une erreur de certificat ou de jeton (401) s'affiche sur cet élément.

Tester sans Zabbix : `curl --cacert kaji-root.crt -H "Authorization: Bearer $JETON" https://<adresse de Kaji>/api/monitoring/status`.

## Modèle
Format d'export **7.0** : Zabbix 7.0 LTS ou plus récent. Un Zabbix plus ancien (6.x) le refuse. Une seule requête par minute ; tout le reste en est tiré (éléments dépendants, découverte des clusters et des nœuds).

| Déclencheur | Gravité |
|---|---|
| Kaji injoignable (`{$KAJI.NODATA}`, 5 min : arrêté, réseau, certificat, jeton révoqué) | haut |
| Quorum perdu | désastre |
| Nœud hors ligne (ne se ferme que quand il est REVU en ligne) | haut |
| Nœud à l'état inconnu | avertissement |
| Ceph en erreur, Ceph en avertissement (codes joints) | haut, avertissement |
| Machines sans sauvegarde récente (`{$KAJI.BACKUP.DAYS}`, 7 jours ; machines listées) | moyen |
| Alerte de Kaji en cours (règle et sujet joints) | moyen |
| Nœuds, quorum, Ceph, sauvegardes ou alertes : donnée illisible ou trop vieille (`{$KAJI.UNREADABLE}`, 10 min) | avertissement |
| Sauvegardes lues en partie | information |

Quand une donnée devient illisible, Zabbix garde le dernier problème ouvert au lieu de le croire résolu. Problème devenu sans objet (nœud retiré du cluster, Ceph désinstallé) : fermeture manuelle permise.

## Réponse
`{schema, generated_at, connections: [{id, name, nodes, quorum, ceph, backups, alerts}], nodes: [{key, connection_id, connection, node, status}]}`. Chaque rubrique porte `state`, `measured_at` (heure de SA mesure) et `age` (secondes). **Si `state` n'est ni `ok` ni `partial`, toutes ses valeurs sont `null`** : jamais un « 0 problème » par défaut.

| `state` | Sens |
|---|---|
| `ok` | lu, récent |
| `partial` | sauvegardes : un nœud ou un stockage non lu, ou des machines invisibles au jeton (`VM.Audit` absent sur `/vms`) ; le compte peut être faux |
| `pending` | première lecture en cours ; alertes : pas encore évaluées (ou planificateur coupé, `KAJI_SCHEDULER=false`) |
| `unreadable` | panne, droits insuffisants, forme inattendue |
| `stale` | mesure de plus de 5 min (sauvegardes : 1 h) ; alertes : plus évaluées depuis 5 min |
| `absent` | Ceph : TOUS les nœuds en ligne disent qu'il n'est pas installé. Un nœud muet donne `unreadable` |
| `single` | quorum : nœud seul, sans cluster |
| `no_rules` | aucune règle d'alerte active |

Jamais dans la réponse : adresse de Proxmox, compte, jeton, noms des machines (numéros seulement), messages détaillés de Ceph. Les noms des connexions, des nœuds, des règles et des sujets d'alerte y sont.

## Charge et garde-fous
- **Proxmox** : une mesure par minute au plus et par connexion (sauvegardes : 15 min ; après un échec, 2 min), quel que soit le nombre de lecteurs, une seule à la fois ; rien n'est lu si personne n'interroge. La réponse attend 8 s au plus, puis part avec ce qui est connu : un cluster muet n'en cache pas un autre.
- **Kaji** : 30 lectures par minute et par jeton, 20 échecs par minute et par adresse (429). Le bon jeton est reconnu avant de compter les échecs : un tiers derrière la même adresse ne peut pas couper Zabbix.
- **Jeton** : 256 bits, seule son empreinte SHA-256 est en base, comparaison à temps constant, refusé dans l'adresse, sans effet sur les autres routes ; une session, même d'administrateur, n'ouvre pas la route. Sans jeton : 401, comme un mauvais jeton. Pas d'échéance : renouvelle-le en créant le nouveau avant de révoquer l'ancien.
- **Audit** : `monitoring-token-create`, `monitoring-token-revoke`, `monitoring-refused` (une ligne par minute au plus, sans le jeton présenté). Les lectures réussies ne sont pas auditées (« dernière lecture » sur la carte).
- **Identité Proxmox** : celle des tâches de fond (jeton de service s'il existe, `jeton-service.md`). Un jeton de service limité ne voit pas les sauvegardes : elles sortent `unreadable`.

## Limites
- Une tâche Proxmox en échec est une alerte instantanée dans Kaji (jamais « en cours ») : elle n'apparaît pas dans Zabbix.
- Une panne plus courte qu'une minute peut passer inaperçue.
- La surveillance dépend de Kaji : garde dans Zabbix une surveillance directe des nœuds si tu en as une.

## Validation
Faux Proxmox strict (`tests/test_monitoring.py`) et **vrai Zabbix 7.0.33 jetable en local** (images officielles) lisant Kaji à travers son vrai Caddy (`tls internal`) : import, refus sans l'autorité, lecture avec elle, découverte, déclencheurs et retour à la normale. **Non essayé** : cluster Proxmox réel, Zabbix 7.2 et suivants, proxy Zabbix, installation par paquets.
