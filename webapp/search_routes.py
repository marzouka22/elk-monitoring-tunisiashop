"""Route de recherche dans les logs : GET /search (ELK-29). Le traitement est partagé avec GET /api/v1/logs."""
import logging

from flask import Blueprint, current_app, jsonify, request

import logs_search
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
    _record_history(params, result, source)
    return jsonify(result)


@bp.get("/search")
def search():
    return handle_search()
