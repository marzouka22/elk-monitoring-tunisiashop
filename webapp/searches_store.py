"""Historique des recherches dans la collection MongoDB `searches` (ELK-30).

Seules les fonctions de ce module lisent ou écrivent dans la collection.
Un document par recherche : texte, filtres, tri, nombre de résultats, durées, date et route utilisée.
Les documents sont supprimés automatiquement après RETENTION_DAYS jours (index TTL).
"""
import logging
from datetime import datetime, timezone

from pymongo import DESCENDING

logger = logging.getLogger("logops.searches")

COLLECTION = "searches"
RETENTION_DAYS = 30


def ensure_indexes(db):
    """Index sur la date (tri du plus récent au plus ancien) avec expiration automatique."""
    db[COLLECTION].create_index([("searched_at", DESCENDING)], expireAfterSeconds=RETENTION_DAYS * 24 * 3600)


def ensure_indexes_safely(db):
    """Comme ensure_indexes, mais ne lève jamais d'erreur : l'application doit démarrer même si MongoDB est absent."""
    try:
        ensure_indexes(db)
    except Exception as exc:
        logger.warning("Index de l'historique des recherches non créés (%s)", type(exc).__name__)
        return False
    return True


def record_search(db, *, q, filters, sort, order, per_page, results, took_ms, duration_ms, source):
    """Enregistre une recherche. `filters` ne contient que les filtres réellement utilisés."""
    document = {
        "searched_at": datetime.now(timezone.utc),
        "q": q,
        "filters": filters,
        "sort": sort,
        "order": order,
        "per_page": per_page,
        "results": results,
        "took_ms": took_ms,
        "duration_ms": duration_ms,
        "source": source,
    }
    db[COLLECTION].insert_one(document)
    document.pop("_id", None)
    return document


def list_searches(db, page=1, per_page=20):
    """Recherches récentes, la plus récente d'abord. Renvoie (documents de la page, total)."""
    collection = db[COLLECTION]
    total = collection.count_documents({})
    cursor = (
        collection.find({}, {"_id": 0})
        .sort([("searched_at", DESCENDING)])
        .skip((page - 1) * per_page)
        .limit(per_page)
    )
    return list(cursor), total


def public_view(document):
    """Représentation JSON d'une recherche (date en ISO 8601 UTC)."""
    when = document["searched_at"]
    when = when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when.astimezone(timezone.utc)
    return {**document, "searched_at": when.isoformat(timespec="milliseconds").replace("+00:00", "Z")}
