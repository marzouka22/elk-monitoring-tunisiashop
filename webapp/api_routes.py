"""API REST /api/v1. Pour l'instant : l'historique des imports (GET /api/v1/files, ELK-61)."""
import logging
import math

from flask import Blueprint, current_app, jsonify, request
from pymongo.errors import PyMongoError

import ingestion_status
import uploads_store
from query_params import date_arg, int_arg

logger = logging.getLogger("logops.api")

bp = Blueprint("api", __name__, url_prefix="/api/v1")

DEFAULT_PER_PAGE = 20
MAX_PER_PAGE = 100
MAX_PAGE = 1_000_000
REFRESH_LIMIT = 50  # imports non terminés recalculés avant chaque liste


def _refresh_active(db, es):
    """Recalcule le statut des imports non terminés. Renvoie True si Elasticsearch n'a pas pu être interrogé."""
    config = current_app.config
    for upload_id in uploads_store.list_active_ids(db, REFRESH_LIMIT):
        _record, stale = ingestion_status.refresh_upload(
            db, es, upload_id,
            logs_index=config["ES_LOGS_INDEX"],
            errors_index=config["ES_ERRORS_INDEX"],
            stall_seconds=config["STALL_SECONDS"],
        )
        if stale:
            return True  # Elasticsearch est injoignable : inutile d'insister pour les suivants
    return False


@bp.get("/files")
def list_files():
    """Historique des imports : liste paginée, triable, filtrable par statut et par période."""
    args = request.args
    errors = []
    page = int_arg(args, "page", 1, 1, MAX_PAGE, errors)
    per_page = int_arg(args, "per_page", DEFAULT_PER_PAGE, 1, MAX_PER_PAGE, errors)

    sort = args.get("sort", "uploaded_at")
    if sort not in uploads_store.SORTABLE:
        errors.append({"param": "sort", "message": f"sort doit être l'un de : {', '.join(uploads_store.SORTABLE)}"})
        sort = "uploaded_at"
    order = args.get("order", "desc").lower()
    if order not in ("asc", "desc"):
        errors.append({"param": "order", "message": "order doit être asc ou desc"})
        order = "desc"

    statuses = None
    raw_status = args.get("status", "").strip()
    if raw_status:
        statuses = [item.strip().upper() for item in raw_status.split(",") if item.strip()]
        unknown = [s for s in statuses if s not in uploads_store.STATUSES]
        if unknown:
            errors.append({"param": "status", "message": f"status doit être parmi : {', '.join(uploads_store.STATUSES)}"})
            statuses = None

    date_from = date_arg(args, "from", False, errors)
    date_to = date_arg(args, "to", True, errors)
    if date_from is not None and date_to is not None and date_from >= date_to:
        errors.append({"param": "from", "message": "from doit être antérieure à to"})

    if errors:
        return jsonify(error="Paramètres invalides", details=errors), 400

    db = current_app.extensions.get("db")
    if db is None:
        return jsonify(error="Base de données indisponible, réessayez dans un instant"), 503
    es = current_app.extensions.get("clients", {}).get("elasticsearch")
    try:
        stale = _refresh_active(db, es) if es is not None else bool(uploads_store.list_active_ids(db, 1))
        records, total = uploads_store.list_uploads(
            db, statuses=statuses, date_from=date_from, date_to=date_to,
            sort=sort, order=order, page=page, per_page=per_page,
        )
    except PyMongoError as exc:
        logger.error("Lecture de l'historique impossible (%s)", type(exc).__name__)
        return jsonify(error="Base de données indisponible, réessayez dans un instant"), 503

    body = {
        "items": [ingestion_status.public_view(record) for record in records],
        "page": page,
        "per_page": per_page,
        "total": total,
        "pages": math.ceil(total / per_page),
        "sort": sort,
        "order": order,
    }
    if stale:
        body["counts_stale"] = True  # Elasticsearch injoignable : certains statuts peuvent être en retard
    return jsonify(body)
