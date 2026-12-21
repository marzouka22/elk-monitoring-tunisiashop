"""Route de recherche dans les logs : GET /search (ELK-29). Le traitement est partagé avec GET /api/v1/logs."""
import logging
import time

from flask import Blueprint, current_app, jsonify, request

import logs_search
import response_cache
import searches_store

logger = logging.getLogger("logops.search")

bp = Blueprint("search", __name__)


def _has_criteria(params):
    return bool(params["q"] or params["levels"] or params["services"] or params["upload_id"]
                or params["date_from"] is not None or params["date_to"] is not None)


def _record_history(params, result, source):
    """Enregistre la recherche dans MongoDB. Ne doit jamais faire échouer la recherche.

    Seules les recherches avec au moins un critère et la première page sont enregistrées : afficher la page
    suivante ou charger la liste complète n'est pas une nouvelle recherche.
    """
    db = current_app.extensions.get("db")
    if db is None or params["page"] != 1 or not _has_criteria(params):
        return
    args = request.args
    filters = {
        "level": params["levels"], "service": params["services"], "upload_id": params["upload_id"],
        "from": args.get("from", "").strip(), "to": args.get("to", "").strip(),
    }
    try:
        searches_store.record_search(
            db, q=params["q"], filters={name: value for name, value in filters.items() if value},
            sort=params["sort"], order=params["order"], per_page=params["per_page"], results=result["total"],
            took_ms=result["took_ms"], duration_ms=result["duration_ms"], source=source,
        )
    except Exception as exc:
        logger.warning("Historique des recherches non enregistré (%s)", type(exc).__name__)


def handle_search(source="search"):
    """Recherche plein texte et filtres (level, service, période), paginée par 50 et triable par colonne.

    Le résultat est mis en cache 60 s dans Redis : une recherche répétée est servie par le cache (en-tête X-Cache).
    """
    params, errors = logs_search.parse_search_args(request.args)
    if errors:
        return jsonify(error="Paramètres invalides", details=errors), 400
    es = current_app.extensions.get("clients", {}).get("elasticsearch")
    if es is None:
        return jsonify(error="Recherche indisponible : Elasticsearch ne répond pas"), 503
    config = current_app.config
    started = time.perf_counter()
    try:
        result, cache_status = response_cache.fetch_or_compute(
            current_app.extensions.get("redis_guard"), response_cache.search_key(params), config["CACHE_SEARCH_TTL"],
            lambda: logs_search.search_logs(es, config["ES_LOGS_INDEX"], params),
            force_refresh=response_cache.wants_fresh(request),
        )
    except Exception as exc:
        logger.error("Recherche impossible (%s)", type(exc).__name__)
        return jsonify(error="Recherche indisponible : Elasticsearch ne répond pas"), 503
    if cache_status == "HIT":
        result["duration_ms"] = round((time.perf_counter() - started) * 1000)
    result["cache"] = cache_status
    _record_history(params, result, source)
    response = jsonify(result)
    response.headers["X-Cache"] = cache_status
    return response


@bp.get("/search")
def search():
    return handle_search()
