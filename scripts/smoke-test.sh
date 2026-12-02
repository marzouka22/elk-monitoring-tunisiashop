#!/usr/bin/env bash
set -u
ok=0; ko=0
check() {
  if eval "$2" >/dev/null 2>&1; then echo "OK  $1"; ok=$((ok+1)); else echo "KO  $1"; ko=$((ko+1)); fi
}
check "Elasticsearch repond"        "curl -sf localhost:9200/_cluster/health"
check "Template logs-ecommerce"     "curl -sf localhost:9200/_index_template/logs-ecommerce"
check "Kibana disponible"           "curl -sf localhost:5601/api/status | grep -q available"
check "Logstash repond"             "curl -sf localhost:9600"
check "Webapp /health"              "curl -sf localhost:8000/health"
check "Redis repond"                "docker compose exec -T redis redis-cli ping | grep -q PONG"
check "MongoDB repond"              "docker compose exec -T mongodb mongosh --quiet --eval 'db.adminCommand(\"ping\").ok' | grep -q 1"
echo "Resultat : $ok OK, $ko KO"
[ "$ko" -eq 0 ]
