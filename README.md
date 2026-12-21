# TunisiaShop LogOps

Mini-projet ELK (ITBS) : monitoring et analyse de logs d'une plateforme e-commerce tunisienne.

## Stack
Elasticsearch, Logstash, Kibana (8.15.3), MongoDB, Redis, webapp Flask, le tout avec Docker Compose.

## Prérequis
- Docker et Docker Compose
- 4 Go de RAM disponibles
- `sudo sysctl -w vm.max_map_count=262144` (permanent : fichier `/etc/sysctl.d/99-elasticsearch.conf`)

## Démarrage
```bash
cp .env.example .env        # puis modifier SECRET_KEY
docker compose up -d --build
docker compose ps           # attendre « healthy » partout (1 à 3 minutes)
./scripts/init-elasticsearch.sh
./scripts/smoke-test.sh
```

## Générer et analyser des logs
```bash
python3 scripts/generate_logs.py --lines 2000 --out samples/ --spike
docker compose exec webapp mkdir -p /data/incoming/uploads
docker compose cp samples/. webapp:/data/incoming/uploads/
curl -s 'localhost:9200/logs-ecommerce-2*/_count?pretty'
```
Dans Kibana (http://localhost:5601) : Stack Management > Data Views > `logs-*` (champ temps `@timestamp`), puis Discover.

## Services
| Service | URL |
|---|---|
| Webapp | http://localhost:8000 |
| Kibana | http://localhost:5601 |
| Elasticsearch | http://localhost:9200 |
| Logstash (monitoring) | http://localhost:9600 |

## Structure
- `docker-compose.yml` : les 6 services
- `elasticsearch/index-template.json` : mapping des logs
- `logstash/pipeline/` : pipelines CSV, JSON et TXT
- `scripts/` : initialisation, générateur de logs, smoke test
- `webapp/` : application Flask
- `docs/` : livrables de conception (PDF)

## Route /health

`GET /health` renvoie l'état de l'application et de chaque dépendance (MongoDB, Redis, Elasticsearch).

```json
{
  "status": "ok",
  "service": "tunisiashop-logops",
  "time": "2026-12-02T12:00:00+00:00",
  "dependencies": {
    "mongodb": {"status": "up", "latency_ms": 2},
    "redis": {"status": "up", "latency_ms": 1},
    "elasticsearch": {"status": "up", "latency_ms": 2}
  }
}
```

- `status` vaut `ok` si tout est joignable, `degraded` sinon. Le code HTTP reste 200 pour ne pas rendre le conteneur « unhealthy » pendant le démarrage des services.
- Un service injoignable apparaît avec `"status": "down"` et le nom de l'erreur (jamais d'URL ni d'identifiants).
- L'application démarre même si une dépendance est absente : le test de connectivité du démarrage est écrit dans les logs.

## Collection MongoDB `uploads`

Une fiche par import **confirmé** (un fichier annulé après prévisualisation n'a pas de fiche).

| Champ | Contenu |
|---|---|
| `upload_id` | Identifiant unique, ex. `UP-20261204-101530-a1b2` |
| `filename` | Nom du fichier envoyé |
| `file_type` | `csv`, `json` ou `txt` |
| `size_bytes` | Taille en octets |
| `uploaded_at` | Date d'envoi (UTC) |
| `status` | `PENDING`, `PROCESSING`, `INDEXED` ou `ERROR` |
| `lines_total` | Lignes de données trouvées à la validation |
| `log_count` | Lignes indexées dans Elasticsearch |
| `rejected_count` | Lignes rejetées par Logstash |
| `errors` | 20 premières erreurs au maximum (`rejected_count` garde le total) |
| `completed_at` | Date de fin (vide tant que l'import n'est pas terminé) |

Statuts : `PENDING` (en attente de traitement par Logstash), `PROCESSING` (en cours), `INDEXED` (au moins une ligne indexée, les lignes rejetées sont comptées), `ERROR` (aucune ligne indexée).

Index : `upload_id` (unique), `uploaded_at` (décroissant, pour l'historique) et `status` (filtres).

## Formats de fichiers acceptés

Extensions `.csv`, `.json` et `.txt`, taille maximale 100 Mo (variable d'environnement `MAX_UPLOAD_MB`), encodage UTF-8.

| Format | Règle |
|---|---|
| CSV | En-tête obligatoire : `timestamp,level,service,status_code,response_time_ms,city,payment_method,user_id,order_id,amount_tnd,ip,upload_id,message`. Chaque ligne doit avoir 13 colonnes. |
| JSON | Un objet JSON par ligne (format JSON Lines). Un tableau `[...]` est refusé. |
| TXT | Une entrée de log par ligne. Les lignes qui ne respectent pas le format sont rejetées par Logstash et comptées. |

Un fichier CSV ou JSON avec au moins une ligne invalide est refusé en entier, avec le numéro de ligne (20 erreurs détaillées au maximum). Vérification en ligne de commande :

```bash
docker compose run --rm --no-deps -v "$PWD/samples:/data/samples:ro" webapp python -m validation /data/samples/fichier.csv
```

## Prévisualisation avant l'import

Un fichier validé attend la confirmation de l'utilisateur dans le dossier de transit `/data/incoming/staging/<upload_id>/`. Logstash ne lit que `/data/incoming/uploads/` : tant que le fichier est en transit, rien n'est indexé.

`GET /upload/<upload_id>/preview` renvoie les 10 premières lignes de données, avec leur numéro de ligne dans le fichier :

```json
{
  "upload_id": "UP-20261204-120000-abcd",
  "filename": "logs.csv",
  "file_type": "csv",
  "columns": ["timestamp", "level", "service", "..."],
  "rows": [{"line": 2, "values": {"timestamp": "2026-12-04T10:00:00Z", "level": "INFO", "...": "..."}}],
  "rows_shown": 10,
  "limit": 10,
  "has_more": true
}
```

- CSV : une ligne par enregistrement, champ par champ. JSON : les objets, avec l'union des clés comme colonnes.
- TXT : chaque ligne est découpée comme le fait Logstash. Une ligne que Logstash rejetterait a `"values": null` et son texte dans `"raw"`.
- Import inconnu ou expiré : réponse 404.

## Envoi, confirmation et annulation d'un import

| Route | Rôle |
|---|---|
| `POST /upload` (champ `file`) | Valide le fichier, le nettoie (BOM, fins de ligne Windows, lignes vides) et le range dans le dossier de transit. Réponse 201 : `upload_id`, `filename`, `file_type`, `size_bytes`, `lines_total` et l'aperçu des 10 premières lignes. Fichier invalide : 422 avec les erreurs et leurs numéros de ligne. Trop gros : 413. |
| `GET /upload/<id>/preview` | Réaffiche l'aperçu d'un import en attente. |
| `POST /upload/<id>/confirm` | Crée la fiche MongoDB (`PENDING`) puis déplace le fichier vers `/data/incoming/uploads/<id>.<ext>` : Logstash l'indexe automatiquement. Réponse 202. |
| `DELETE /upload/<id>` | Annule : le fichier en transit est supprimé, rien n'est enregistré ni indexé. |

- Un import jamais confirmé est supprimé au bout de 24 heures (`STAGING_TTL_HOURS`).
- Le nom du fichier est nettoyé : `rapport ventes (1).csv` devient `rapport_ventes_1.csv`.
- Les pipelines Logstash lisent l'`upload_id` dans le nom du fichier (`UP-AAAAMMJJ-HHMMSS-xxxx.csv`) : tous les logs d'un import sont retrouvables avec ce champ.
- Gunicorn attend jusqu'à 120 secondes (gros fichiers).

## Suivi du statut d'un import

`GET /upload/<id>/status` renvoie l'état d'un import confirmé, recalculé à chaque lecture (l'interface l'interrogera toutes les 2 secondes) :

```json
{
  "upload_id": "UP-20261205-094308-5bf3",
  "status": "INDEXED",
  "filename": "rapport_ventes.csv",
  "file_type": "csv",
  "size_bytes": 25479,
  "lines_total": 200,
  "log_count": 200,
  "rejected_count": 0,
  "progress_percent": 100,
  "errors": [],
  "uploaded_at": "2026-12-05T09:43:08.498Z",
  "completed_at": "2026-12-05T09:43:13.101Z"
}
```

Le statut compare les compteurs Elasticsearch de l'import (index `logs-ecommerce-2*` pour les logs indexés, `logs-ecommerce-errors-*` pour les lignes rejetées) au nombre de lignes du fichier :

| Situation | Statut |
|---|---|
| Aucun log reçu | `PENDING` (Logstash n'a pas encore traité le fichier, ou est arrêté) |
| Une partie des lignes est arrivée | `PROCESSING` (`progress_percent` indique l'avancement) |
| Toutes les lignes sont arrivées, au moins une est indexée | `INDEXED` (les lignes rejetées sont comptées dans `rejected_count`) |
| Toutes les lignes sont arrivées, aucune n'est indexée | `ERROR` |
| Les compteurs ne bougent plus depuis 30 s (`STALL_SECONDS`) | L'import est terminé ; les lignes manquantes comptent comme rejetées, avec une explication dans `errors` |

- Un import terminé (`INDEXED` ou `ERROR`) n'est plus jamais modifié, et il est servi sans interroger Elasticsearch.
- Si Elasticsearch est injoignable, la route renvoie le statut enregistré avec `"counts_stale": true`.
- Champs internes de la fiche MongoDB (non renvoyés par l'API) : `progress_count` (dernier total vu) et `progress_at` (moment du dernier changement).
- Import inconnu ou non confirmé : réponse 404.

## Fichiers mal formés

Selon l'endroit où le problème est détecté :

| Problème | Détecté par | Résultat |
|---|---|---|
| Structure : colonnes CSV incohérentes, JSON invalide, extension, encodage, fichier trop gros | Validation (à l'envoi) | Fichier refusé en entier (422) avec les numéros de ligne ; rien n'est importé |
| Valeur illisible : date illisible (CSV, JSON), ligne TXT hors format | Logstash (`date`, `grok`) | La ligne va dans `logs-ecommerce-errors-*` avec son tag (`_dateparsefailure`, `_grokparsefailure`) et l'`upload_id` de l'import ; le reste du fichier est indexé |
| Valeur de mauvais type (`status_code` = `abc` en CSV ou JSON) | Elasticsearch (mapping) | La ligne est refusée par Elasticsearch ; elle est comptée comme rejetée par la détection de blocage du suivi de statut (30 s) |

Statut final : `INDEXED` si au moins une ligne est indexée (les lignes rejetées sont comptées dans `rejected_count`), `ERROR` si aucune ne l'est.

**Limite connue :** une ligne refusée par le mapping d'Elasticsearch est comptée mais son contenu n'est pas conservé dans l'index des erreurs (Logstash l'abandonne). Les lignes rejetées par Logstash lui-même (date, grok) sont conservées.

Fabriquer des fichiers de test qui passent la validation mais sont partiellement rejetés :

```bash
python3 scripts/generate_logs.py --lines 200 --bad 0 --out /tmp/ok
python3 scripts/make_invalid_logs.py /tmp/ok/FICHIER.csv --bad-dates 5 --out /tmp/invalides         # 5 dates illisibles
python3 scripts/make_invalid_logs.py /tmp/ok/FICHIER.csv --bad-values 3 --out /tmp/invalides        # 3 status_code non numériques
python3 scripts/make_invalid_logs.py /tmp/ok/FICHIER.csv --keep 10 --bad-dates 10 --out /tmp/invalides  # fichier entièrement invalide
```

## Historique des imports : GET /api/v1/files

Liste paginée des imports confirmés, la plus récente d'abord.

| Paramètre | Valeurs | Défaut |
|---|---|---|
| `page` | entier ≥ 1 | 1 |
| `per_page` | 1 à 100 | 20 |
| `sort` | `uploaded_at`, `filename`, `size_bytes`, `status`, `log_count` | `uploaded_at` |
| `order` | `asc`, `desc` | `desc` |
| `status` | un ou plusieurs de `PENDING`, `PROCESSING`, `INDEXED`, `ERROR`, séparés par des virgules | tous |
| `from`, `to` | date `AAAA-MM-JJ` ou date et heure ISO 8601, en UTC. `to=2026-12-05` inclut toute la journée du 5 | aucune |

```bash
curl 'localhost:8000/api/v1/files?status=INDEXED,ERROR&sort=size_bytes&order=desc&per_page=10&from=2026-12-01&to=2026-12-31'
```

La réponse contient `items` (nom, date d'envoi, taille, statut, nombre de logs, lignes rejetées, avancement, erreurs), `page`, `per_page`, `total`, `pages`, `sort` et `order`.

- Un paramètre invalide donne une erreur 400 qui liste tous les paramètres fautifs. Dans l'URL, utilisez `Z` pour l'heure UTC (ou encodez le `+` en `%2B`).
- Avant chaque liste, les imports non terminés (50 au maximum) sont recalculés : le filtre par statut est exact. Si Elasticsearch est injoignable, la réponse contient `"counts_stale": true`.
- Le tri est stable (à valeur égale, par identifiant) et sensible à la casse pour les noms de fichier.
- L'historique est dans MongoDB (volume `mongodata`) : il est conservé après un redémarrage des conteneurs.

## Recherche dans les logs : GET /search

Recherche plein texte et filtres sur les logs indexés (index `logs-ecommerce-2*`, jamais l'index des erreurs).

| Paramètre | Rôle | Défaut |
|---|---|---|
| `q` | Texte libre, 200 caractères au plus. Cherché dans le message (insensible à la casse) et dans `city`, `user_id`, `order_id`, `payment_method` (valeur exacte). Les mots sont combinés avec « et » ; `"phrase exacte"`, `-mot` et `mot*` sont acceptés | aucun |
| `level`, `service` | Une ou plusieurs valeurs séparées par des virgules, sans tenir compte de la casse | tous |
| `from`, `to` | Période sur la date de l'événement, en UTC (`AAAA-MM-JJ` ou date et heure ISO 8601 ; `to=2026-12-05` inclut toute la journée) | aucune |
| `upload_id` | Logs d'un import précis | tous |
| `sort` | `timestamp`, `level`, `service`, `status_code`, `response_time_ms`, `city`, `payment_method`, `user_id`, `order_id`, `amount_tnd`, `ip`, `upload_id` | `timestamp` |
| `order` | `asc` ou `desc` | `desc` |
| `page`, `per_page` | Pagination, 1 à 100 par page | 1 et 50 |

```bash
curl 'localhost:8000/search?q=passerelle&level=ERROR&service=payment&from=2026-12-05&sort=response_time_ms&order=desc'
```

La réponse contient `total`, `page`, `per_page`, `pages`, `sort`, `order`, `took_ms` (durée d'Elasticsearch), `duration_ms` (durée mesurée par l'application) et `items` (identifiant, date, niveau, service, code, temps de réponse, ville, moyen de paiement, utilisateur, commande, montant, IP, import, format, message).

- Elasticsearch limite la pagination à 10 000 résultats : au-delà (page 201 avec 50 par page), la réponse est une erreur 400 qui demande d'affiner la recherche.
- Un paramètre invalide donne une erreur 400 qui liste tous les paramètres fautifs ; si Elasticsearch ne répond pas, la réponse est un 503.
- Le texte saisi n'est jamais interprété comme du code : une syntaxe de recherche incorrecte ne provoque pas d'erreur.

## API REST et Swagger

Documentation interactive : **http://localhost:8000/api/docs/** (Swagger UI, fichiers embarqués : aucune connexion internet nécessaire). La spécification OpenAPI est sur `/api/v1/openapi.json`. Elle décrit toutes les routes, y compris l'envoi, l'aperçu, la confirmation, l'annulation et le statut d'un import, que l'on peut tester depuis la page (« Try it out »).

| Route | Rôle |
|---|---|
| `GET /search` et `GET /api/v1/logs` | Recherche dans les logs (mêmes paramètres et même réponse, voir plus haut) |
| `GET /api/v1/logs/<id>` | Un log complet (champs, tags, index) ; 404 si l'identifiant est inconnu ou mal formé |
| `GET /api/v1/files` | Historique des imports (pagination, tri, filtres statut et période) |
| `GET /api/v1/stats` | Statistiques sur les logs et les imports |

`GET /api/v1/stats` accepte `from` et `to` (période en UTC, appliquée aux logs, aux lignes rejetées et aux imports) et `interval` (`day` par défaut, ou `hour` avec `from` et `to` sur 14 jours au plus) :

```bash
curl 'localhost:8000/api/v1/stats?from=2026-12-05&to=2026-12-06'
```

Réponse : `logs` (`total`, `by_level`, `by_service` avec le temps de réponse moyen, `error_rate` entre 0 et 1, `rejected_lines` dans l'index des erreurs, `response_time_ms` avec `avg`, `min`, `max` et `p95`, et `over_time` : le nombre de logs par jour ou par heure), `imports` (`total`, `by_status`, `logs_indexed`, `lines_rejected`), `took_ms` et `duration_ms`. Si MongoDB est indisponible, `imports` vaut `null` et les statistiques des logs sont quand même servies. Les imports non terminés sont recalculés avant le résumé.

Un test vérifie que chaque route de l'application est décrite dans la spécification, et réciproquement.

## Historique des recherches : GET /api/v1/searches

Chaque recherche réussie sur `/search` ou `/api/v1/logs` est enregistrée automatiquement dans la collection MongoDB `searches` :

| Champ | Contenu |
|---|---|
| `searched_at` | Date de la recherche (UTC) |
| `q` | Texte recherché (vide si la recherche n'utilise que des filtres) |
| `filters` | Les filtres utilisés : `level`, `service`, `from`, `to`, `upload_id` |
| `sort`, `order`, `per_page` | Tri et taille de page |
| `results` | Nombre de résultats |
| `took_ms`, `duration_ms` | Durée d'Elasticsearch et durée mesurée par l'application |
| `source` | Route utilisée : `search` (`/search`) ou `api` (`/api/v1/logs`) |

Règles :
- Seules la **première page** et les recherches avec **au moins un critère** (texte, filtre ou période) sont enregistrées : afficher la page 2 ou charger la liste complète n'est pas une nouvelle recherche. Changer le tri en est une.
- Les recherches en erreur (400, 503) ne sont pas enregistrées, et l'adresse IP n'est pas conservée.
- Une panne de MongoDB ne fait jamais échouer une recherche (un avertissement est écrit dans les logs).
- Les recherches sont supprimées automatiquement au bout de 30 jours (index d'expiration).

`GET /api/v1/searches` liste les recherches récentes, la plus récente d'abord, avec `page` et `per_page` (20 par défaut, 100 au maximum) :

```bash
curl 'localhost:8000/api/v1/searches?per_page=10'
```

## Cache Redis et limitation de débit

**Cache** : les recherches (`/search`, `/api/v1/logs`) sont mises en cache 60 s dans Redis, et les statistiques (`/api/v1/stats`) 30 s. Deux recherches équivalentes (filtres dans un autre ordre, `ERROR` ou `error`) partagent la même entrée.

| Signal | Contenu |
|---|---|
| En-tête `X-Cache` et champ `cache` du JSON | `HIT` (servi par le cache, Elasticsearch n'est pas interrogé), `MISS` (calculé puis mis en cache) ou `BYPASS` (Redis indisponible : calculé sans cache) |
| `duration_ms` | Très petit sur un `HIT` (lecture du cache) ; `took_ms` reste la durée de la requête Elasticsearch d'origine |

- `Cache-Control: no-cache` force un recalcul, qui remplace l'entrée du cache.
- Seules les réponses réussies sont mises en cache. Chaque recherche reste enregistrée dans l'historique, même servie par le cache.
- Au plus 60 s de retard : un import qui vient de se terminer peut mettre ce délai à apparaître dans les recherches mises en cache (30 s pour les statistiques).

**Limitation de débit** : 120 requêtes par minute et par adresse IP (fenêtre fixe d'une minute, compteurs dans Redis) sur `/search` et `/api/v1/*` (sauf `/api/v1/openapi.json`). Chaque réponse porte `X-RateLimit-Limit`, `X-RateLimit-Remaining` et `X-RateLimit-Reset` (secondes avant la minute suivante). Au-delà, la réponse est un **429** avec `Retry-After` :

```json
{"error": "Trop de requêtes : limite de 120 par minute atteinte", "retry_after_s": 37}
```

- Ne sont pas limités : `/health`, la documentation Swagger et les routes d'import (`/upload...`), car l'interface interroge le statut d'un import toutes les 2 secondes.
- Derrière Docker, les requêtes venant de la machine hôte partagent la même adresse (celle de la passerelle Docker) et donc le même compteur.

**Si Redis est indisponible**, l'API continue : plus de cache (`X-Cache: BYPASS`) et plus de limite. Redis est alors ignoré pendant 10 secondes (disjoncteur) avant d'être réessayé.

Réglages par variables d'environnement : `CACHE_SEARCH_TTL` (60), `CACHE_STATS_TTL` (30), `RATE_LIMIT_PER_MINUTE` (120, `0` pour désactiver), `REDIS_COOLDOWN_S` (10).
