"""Suivi de l'ingestion d'un import (ELK-28).

Le statut n'est pas poussé par Logstash : il est recalculé à la lecture en comparant les compteurs
Elasticsearch (logs indexés et lignes rejetées, par `upload_id`) au nombre de lignes du fichier (`lines_total`).

- tout est arrivé (indexés + rejetés >= lignes du fichier) : INDEXED si au moins une ligne est indexée, sinon ERROR ;
- une partie est arrivée : PROCESSING ;
- rien n'est arrivé : PENDING (Logstash n'a peut-être pas encore traité le fichier) ;
- blocage : une ligne peut disparaître sans laisser de trace (Elasticsearch refuse un document et Logstash
  l'abandonne). Si les compteurs ne bougent plus depuis `stall_seconds`, l'import est terminé quand même,
  et les lignes manquantes comptent comme rejetées.

Un import terminé (INDEXED ou ERROR) n'est plus jamais modifié.
"""
import logging
from datetime import datetime, timezone

import uploads_store as store

logger = logging.getLogger("logops.ingestion")


def _utcnow():
    return datetime.now(timezone.utc)


def _aware(value):
    """MongoDB renvoie des dates naïves (UTC) : on les rend explicitement UTC pour pouvoir les comparer."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def evaluate(record, indexed, rejected, now, stall_seconds):
    """Renvoie les modifications à enregistrer sur la fiche d'un import non terminé (dict vide s'il n'y en a pas)."""
    total = record.get("lines_total", 0)
    seen = indexed + rejected
    complete = total > 0 and seen >= total

    changes = {}
    progress_at = _aware(record.get("progress_at")) or _aware(record.get("uploaded_at")) or now
    if seen != record.get("progress_count", 0):
        changes["progress_count"] = seen
        changes["progress_at"] = now
        progress_at = now
    stalled = seen > 0 and not complete and (now - progress_at).total_seconds() >= stall_seconds

    if complete or stalled:
        rejected_final = max(rejected, total - indexed, 0)
        errors = []
        if indexed < 1:
            errors.append({"line": None, "message": f"Aucune ligne n'a pu être indexée ({rejected_final} ligne(s) rejetée(s))"})
        if not complete and total - seen > 0:
            errors.append({"line": None, "message": f"{total - seen} ligne(s) n'ont pas été indexées (non reçues par Elasticsearch)"})
        changes.update(
            status=store.INDEXED if indexed >= 1 else store.ERROR,
            log_count=indexed,
            rejected_count=rejected_final,
            errors=errors,
            completed_at=now,
        )
    elif seen > 0:
        changes.update(status=store.PROCESSING, log_count=indexed, rejected_count=rejected)
    return changes


def _count(es, index, upload_id):
    return int(es.count(index=index, query={"term": {"upload_id": upload_id}})["count"])


def refresh_upload(db, es, upload_id, *, logs_index, errors_index, stall_seconds, now=None):
    """Renvoie (fiche à jour, périmée). `périmée` vaut True si Elasticsearch n'a pas pu être interrogé.

    Un import terminé est servi depuis MongoDB, sans appel à Elasticsearch.
    """
    record = store.get_upload(db, upload_id)
    if record is None or record["status"] in store.FINAL_STATUSES:
        return record, False
    if es is None:
        return record, True
    try:
        indexed = _count(es, logs_index, upload_id)
        rejected = _count(es, errors_index, upload_id)
    except Exception as exc:
        logger.warning("Compteurs Elasticsearch indisponibles pour %s (%s)", upload_id, type(exc).__name__)
        return record, True
    changes = evaluate(record, indexed, rejected, now or _utcnow(), stall_seconds)
    if not changes:
        return record, False
    updated = store.update_if_active(db, upload_id, changes)
    # None : un autre worker vient de terminer cet import, on relit la fiche.
    return (updated or store.get_upload(db, upload_id)), False


def _iso(value):
    value = _aware(value)
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z") if value else None


def public_view(record):
    """Représentation JSON d'une fiche (sans champs internes, dates en ISO 8601 UTC)."""
    total = record.get("lines_total", 0)
    if record["status"] in store.FINAL_STATUSES:
        percent = 100
    elif total > 0:
        percent = min(100, round(100 * record.get("progress_count", 0) / total))
    else:
        percent = 0
    return {
        "upload_id": record["upload_id"],
        "filename": record["filename"],
        "file_type": record["file_type"],
        "size_bytes": record["size_bytes"],
        "status": record["status"],
        "lines_total": total,
        "log_count": record.get("log_count", 0),
        "rejected_count": record.get("rejected_count", 0),
        "progress_percent": percent,
        "errors": record.get("errors", []),
        "uploaded_at": _iso(record.get("uploaded_at")),
        "completed_at": _iso(record.get("completed_at")),
    }
