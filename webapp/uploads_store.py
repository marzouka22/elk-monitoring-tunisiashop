"""Accès à la collection MongoDB `uploads` : métadonnées des fichiers importés.

Seules les fonctions de ce module lisent ou écrivent dans la collection.
Elles reçoivent la base (`db`) en paramètre, ce qui permet de tester sur une base temporaire.
"""
import logging
import secrets
from datetime import datetime, timezone

from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError  # noqa: F401  (réexporté pour les appelants)

logger = logging.getLogger("logops.uploads")

COLLECTION = "uploads"

PENDING = "PENDING"
PROCESSING = "PROCESSING"
INDEXED = "INDEXED"
ERROR = "ERROR"
STATUSES = (PENDING, PROCESSING, INDEXED, ERROR)
FINAL_STATUSES = (INDEXED, ERROR)

FILE_TYPES = ("csv", "json", "txt")

# Un fichier avec des milliers de lignes cassées ne doit pas produire un document énorme :
# on garde les premières erreurs, `rejected_count` garde le total exact.
MAX_STORED_ERRORS = 20


def _now():
    return datetime.now(timezone.utc)


def new_upload_id():
    """Identifiant d'import, par exemple UP-20261204-101530-a1b2."""
    return f"UP-{_now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


def ensure_indexes(db):
    """Crée les index (sans effet s'ils existent déjà)."""
    uploads = db[COLLECTION]
    uploads.create_index([("upload_id", ASCENDING)], unique=True)
    uploads.create_index([("uploaded_at", DESCENDING)])  # historique, du plus récent au plus ancien
    uploads.create_index([("status", ASCENDING)])  # filtre par statut


def ensure_indexes_safely(db):
    """Comme ensure_indexes, mais ne lève jamais d'erreur : l'application doit démarrer même si MongoDB est absent."""
    try:
        ensure_indexes(db)
    except Exception as exc:
        logger.warning("Index MongoDB non créés (%s) : l'application démarre quand même", type(exc).__name__)
        return False
    return True


def create_upload(db, *, upload_id, filename, file_type, size_bytes, lines_total=0):
    """Crée la fiche d'un import confirmé, au statut PENDING. Lève DuplicateKeyError si l'identifiant existe."""
    if file_type not in FILE_TYPES:
        raise ValueError(f"Type de fichier inconnu : {file_type!r}")
    document = {
        "upload_id": upload_id,
        "filename": filename,
        "file_type": file_type,
        "size_bytes": size_bytes,
        "uploaded_at": _now(),
        "status": PENDING,
        "lines_total": lines_total,
        "log_count": 0,
        "rejected_count": 0,
        "errors": [],
        "completed_at": None,
        # Suivi de l'ingestion (internes) : dernier total vu dans Elasticsearch et moment du dernier changement.
        "progress_count": 0,
        "progress_at": None,
    }
    document["progress_at"] = document["uploaded_at"]
    db[COLLECTION].insert_one(document)
    document.pop("_id", None)
    return document


def get_upload(db, upload_id):
    """Renvoie la fiche d'un import, ou None s'il n'existe pas."""
    return db[COLLECTION].find_one({"upload_id": upload_id}, {"_id": 0})


def delete_upload(db, upload_id):
    """Supprime la fiche d'un import (annulation d'une confirmation qui a échoué). Renvoie True si elle existait."""
    return db[COLLECTION].delete_one({"upload_id": upload_id}).deleted_count == 1


ACTIVE_STATUSES = (PENDING, PROCESSING)


def update_if_active(db, upload_id, changes):
    """Applique `changes` seulement si l'import n'est pas terminé (jamais d'écrasement d'un INDEXED ou d'un ERROR).

    Renvoie la fiche mise à jour, ou None si elle est inconnue ou déjà terminée.
    """
    changes = dict(changes)
    if "errors" in changes:
        changes["errors"] = list(changes["errors"])[:MAX_STORED_ERRORS]
    return db[COLLECTION].find_one_and_update(
        {"upload_id": upload_id, "status": {"$in": list(ACTIVE_STATUSES)}},
        {"$set": changes},
        projection={"_id": 0},
        return_document=ReturnDocument.AFTER,
    )


SORTABLE = ("uploaded_at", "filename", "size_bytes", "status", "log_count")


def list_uploads(db, *, statuses=None, date_from=None, date_to=None, sort="uploaded_at", order="desc", page=1, per_page=20):
    """Liste paginée des imports. Renvoie (fiches de la page, total correspondant aux filtres).

    `date_from` est inclusive et `date_to` exclusive (sur la date d'envoi). Le tri est stable : à valeur égale,
    les imports sont départagés par `upload_id`, pour qu'une page ne répète jamais un import d'une autre page.
    """
    if sort not in SORTABLE:
        raise ValueError(f"Tri impossible sur {sort!r}")
    if order not in ("asc", "desc"):
        raise ValueError(f"Ordre inconnu : {order!r}")
    query = {}
    if statuses:
        unknown = [s for s in statuses if s not in STATUSES]
        if unknown:
            raise ValueError(f"Statut inconnu : {unknown[0]!r}")
        query["status"] = {"$in": list(statuses)}
    if date_from is not None or date_to is not None:
        window = {}
        if date_from is not None:
            window["$gte"] = date_from
        if date_to is not None:
            window["$lt"] = date_to
        query["uploaded_at"] = window
    direction = ASCENDING if order == "asc" else DESCENDING
    collection = db[COLLECTION]
    total = collection.count_documents(query)
    cursor = (
        collection.find(query, {"_id": 0})
        .sort([(sort, direction), ("upload_id", ASCENDING)])
        .skip((page - 1) * per_page)
        .limit(per_page)
    )
    return list(cursor), total


def imports_summary(db, date_from=None, date_to=None):
    """Résumé des imports (éventuellement sur une période d'envoi : `date_from` inclusive, `date_to` exclusive)."""
    match = {}
    if date_from is not None or date_to is not None:
        window = {}
        if date_from is not None:
            window["$gte"] = date_from
        if date_to is not None:
            window["$lt"] = date_to
        match["uploaded_at"] = window
    groups = db[COLLECTION].aggregate([
        {"$match": match},
        {"$group": {"_id": "$status", "count": {"$sum": 1}, "logs": {"$sum": "$log_count"}, "rejected": {"$sum": "$rejected_count"}}},
    ])
    by_status = {status: 0 for status in STATUSES}
    total = logs = rejected = 0
    for group in groups:
        by_status[group["_id"]] = group["count"]
        total += group["count"]
        logs += group["logs"]
        rejected += group["rejected"]
    return {"total": total, "by_status": by_status, "logs_indexed": logs, "lines_rejected": rejected}


def list_active_ids(db, limit):
    """Identifiants des imports non terminés (PENDING ou PROCESSING), les plus récents d'abord."""
    cursor = db[COLLECTION].find(
        {"status": {"$in": list(ACTIVE_STATUSES)}}, {"_id": 0, "upload_id": 1}
    ).sort("uploaded_at", DESCENDING).limit(limit)
    return [doc["upload_id"] for doc in cursor]


def update_status(db, upload_id, status, *, log_count=None, rejected_count=None, errors=None):
    """Met à jour le statut (et, si fournis, les compteurs et les erreurs). Renvoie la fiche, ou None si inconnue."""
    if status not in STATUSES:
        raise ValueError(f"Statut inconnu : {status!r}")
    changes = {
        "status": status,
        "completed_at": _now() if status in FINAL_STATUSES else None,
    }
    if log_count is not None:
        changes["log_count"] = log_count
    if rejected_count is not None:
        changes["rejected_count"] = rejected_count
    if errors is not None:
        changes["errors"] = list(errors)[:MAX_STORED_ERRORS]
    return db[COLLECTION].find_one_and_update(
        {"upload_id": upload_id},
        {"$set": changes},
        projection={"_id": 0},
        return_document=ReturnDocument.AFTER,
    )
