"""Cache Redis des réponses de recherche (60 s) et de statistiques (30 s) (ELK-31).

Statut renvoyé à l'appelant : HIT (servi par le cache), MISS (calculé puis mis en cache)
ou BYPASS (Redis indisponible ou non configuré : le résultat est calculé sans cache).
"""
import hashlib
import json
import logging

logger = logging.getLogger("logops.cache")

KEY_VERSION = "v1"  # à changer si le format des réponses change


def _key(kind, payload):
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return f"logops:cache:{kind}:{KEY_VERSION}:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:32]}"


def search_key(params):
    """Même clé pour deux recherches identiques (ordre des filtres et casse sans importance)."""
    return _key("search", {
        "q": params["q"],
        "levels": sorted(value.lower() for value in params["levels"]),
        "services": sorted(value.lower() for value in params["services"]),
        "upload_id": params["upload_id"],
        "from": params["date_from"].isoformat() if params["date_from"] else None,
        "to": params["date_to"].isoformat() if params["date_to"] else None,
        "sort": params["sort"], "order": params["order"], "page": params["page"], "per_page": params["per_page"],
    })


def stats_key(params):
    return _key("stats", {
        "from": params["date_from"].isoformat() if params["date_from"] else None,
        "to": params["date_to"].isoformat() if params["date_to"] else None,
        "interval": params["interval"],
    })


def wants_fresh(request):
    """Cache-Control: no-cache demande un résultat recalculé (qui remplace celui du cache)."""
    return "no-cache" in request.headers.get("Cache-Control", "").lower()


def fetch_or_compute(guard, key, ttl, compute, force_refresh=False):
    """Renvoie (corps, statut). Une panne de Redis n'est jamais une erreur : le corps est simplement calculé.

    Les erreurs de `compute` (par exemple Elasticsearch indisponible) sont propagées et jamais mises en cache.
    """
    if guard is None:
        return compute(), "BYPASS"
    available = True
    if not force_refresh:
        available, raw = guard.run(lambda redis: redis.get(key))
        if available and raw is not None:
            try:
                return json.loads(raw), "HIT"
            except ValueError:
                logger.warning("Entrée de cache illisible, elle est recalculée")
    body = compute()
    if not available:
        return body, "BYPASS"
    stored, _ = guard.run(lambda redis: redis.set(key, json.dumps(body, ensure_ascii=False), ex=ttl))
    return body, "MISS" if stored else "BYPASS"
