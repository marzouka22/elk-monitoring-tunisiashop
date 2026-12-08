"""Route de recherche dans les logs : GET /search (ELK-29). Le traitement est partagé avec GET /api/v1/logs."""
import logging

from flask import Blueprint, current_app, jsonify, request

import logs_search

logger = logging.getLogger("logops.search")

bp = Blueprint("search", __name__)


def handle_search():
    """Recherche plein texte et filtres (level, service, période), paginée par 50 et triable par colonne."""
    params, errors = logs_search.parse_search_args(request.args)
    if errors:
        return jsonify(error="Paramètres invalides", details=errors), 400
    es = current_app.extensions.get("clients", {}).get("elasticsearch")
    if es is None:
        return jsonify(error="Recherche indisponible : Elasticsearch ne répond pas"), 503
    try:
        result = logs_search.search_logs(es, current_app.config["ES_LOGS_INDEX"], params)
    except Exception as exc:
        logger.error("Recherche impossible (%s)", type(exc).__name__)
        return jsonify(error="Recherche indisponible : Elasticsearch ne répond pas"), 503
    return jsonify(result)


@bp.get("/search")
def search():
    return handle_search()
