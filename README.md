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
