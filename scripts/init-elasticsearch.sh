#!/usr/bin/env bash
set -euo pipefail

ES_URL="${ES_URL:-http://localhost:9200}"
DIR="$(cd "$(dirname "$0")/.." && pwd)"

until curl -sf "$ES_URL/_cluster/health" >/dev/null; do
  echo "Attente d'Elasticsearch..."
  sleep 3
done

curl -sf -X PUT "$ES_URL/_index_template/logs-ecommerce" \
  -H 'Content-Type: application/json' \
  --data-binary @"$DIR/elasticsearch/index-template.json"
echo
echo "Template logs-ecommerce installé."
