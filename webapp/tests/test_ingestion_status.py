from datetime import datetime, timedelta, timezone

import pytest

import ingestion_status as ing
import uploads_store as store
from app import create_app

NOW = datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc)
UPLOAD_ID = "UP-20261205-094308-5bf3"
KWARGS = dict(logs_index="logs-ecommerce-2*", errors_index="logs-ecommerce-errors-*", stall_seconds=30)


class FakeEs:
    """Faux Elasticsearch : un compteur par index, et la liste des appels reçus."""

    def __init__(self, indexed=0, rejected=0, error=None):
        self.counts = {"logs-ecommerce-2*": indexed, "logs-ecommerce-errors-*": rejected}
        self.error = error
        self.calls = []

    def count(self, index, query):
        self.calls.append((index, query))
        if self.error:
            raise self.error
        return {"count": self.counts[index]}


def record(total=200, progress_count=0, progress_ago=0, **extra):
    base = {
        "upload_id": UPLOAD_ID, "filename": "a.csv", "file_type": "csv", "size_bytes": 10,
        "status": store.PENDING, "lines_total": total, "log_count": 0, "rejected_count": 0,
        "errors": [], "completed_at": None, "uploaded_at": NOW - timedelta(minutes=5),
        "progress_count": progress_count, "progress_at": NOW - timedelta(seconds=progress_ago),
    }
    base.update(extra)
    return base


def evaluate(rec, indexed, rejected, stall=30):
    return ing.evaluate(rec, indexed, rejected, NOW, stall)


# --- Règles de décision (sans MongoDB) ---------------------------------------------

def test_everything_indexed_gives_indexed():
    changes = evaluate(record(200), 200, 0)
    assert changes["status"] == "INDEXED"
    assert changes["log_count"] == 200 and changes["rejected_count"] == 0
    assert changes["completed_at"] == NOW and changes["errors"] == []


def test_some_rejected_lines_still_give_indexed_with_their_count():
    changes = evaluate(record(205), 200, 5)
    assert changes["status"] == "INDEXED"
    assert changes["log_count"] == 200 and changes["rejected_count"] == 5


def test_partial_arrival_gives_processing_with_progress():
    changes = evaluate(record(200), 100, 0)
    assert changes["status"] == "PROCESSING"
    assert changes["log_count"] == 100 and changes["progress_count"] == 100
    assert "completed_at" not in changes


def test_nothing_arrived_changes_nothing():
    assert evaluate(record(200, progress_ago=3600), 0, 0) == {}


def test_all_lines_rejected_gives_error():
    changes = evaluate(record(10), 0, 10)
    assert changes["status"] == "ERROR"
    assert changes["log_count"] == 0 and changes["rejected_count"] == 10
    assert "Aucune ligne" in changes["errors"][0]["message"]


def test_stalled_import_is_finished_and_missing_lines_count_as_rejected():
    changes = evaluate(record(200, progress_count=150, progress_ago=31), 150, 0)
    assert changes["status"] == "INDEXED"
    assert changes["log_count"] == 150 and changes["rejected_count"] == 50
    assert "50 ligne(s)" in changes["errors"][0]["message"]


def test_not_yet_stalled_import_stays_processing():
    changes = evaluate(record(200, progress_count=150, progress_ago=10), 150, 0)
    assert changes["status"] == "PROCESSING"


def test_progress_restarts_the_stall_timer():
    changes = evaluate(record(200, progress_count=100, progress_ago=60), 120, 0)
    assert changes["status"] == "PROCESSING"
    assert changes["progress_count"] == 120 and changes["progress_at"] == NOW


def test_stalled_with_only_rejected_lines_gives_error():
    changes = evaluate(record(10, progress_count=3, progress_ago=40), 0, 3)
    assert changes["status"] == "ERROR" and changes["rejected_count"] == 10


def test_stalled_missing_lines_use_the_larger_rejection_count():
    changes = evaluate(record(100, progress_count=95, progress_ago=40), 90, 5)
    assert changes["status"] == "INDEXED"
    assert changes["rejected_count"] == 10  # 100 - 90, qui inclut les 5 rejets comptés


def test_duplicates_do_not_make_negative_rejections():
    changes = evaluate(record(200), 400, 0)
    assert changes["status"] == "INDEXED" and changes["rejected_count"] == 0


def test_record_without_progress_fields_is_handled():
    old = record(200)
    del old["progress_count"], old["progress_at"]
    assert evaluate(old, 200, 0)["status"] == "INDEXED"


def test_naive_dates_from_mongodb_are_compared_correctly():
    naive = record(200, progress_count=150, progress_ago=31)
    naive["progress_at"] = naive["progress_at"].replace(tzinfo=None)
    assert evaluate(naive, 150, 0)["status"] == "INDEXED"


# --- Rafraîchissement d'une fiche (MongoDB) --------------------------------------------

def make_record(db, total=200, **kwargs):
    return store.create_upload(db, upload_id=UPLOAD_ID, filename="a.csv", file_type="csv", size_bytes=10, lines_total=total, **kwargs)


def test_create_upload_initialises_the_progress_fields(db):
    doc = make_record(db)
    assert doc["progress_count"] == 0 and doc["progress_at"] == doc["uploaded_at"]


def test_refresh_finishes_the_import_and_stores_the_result(db):
    make_record(db)
    es = FakeEs(indexed=200)
    rec, stale = ing.refresh_upload(db, es, UPLOAD_ID, now=NOW, **KWARGS)
    assert stale is False and rec["status"] == "INDEXED" and rec["log_count"] == 200
    assert store.get_upload(db, UPLOAD_ID)["status"] == "INDEXED"
    assert es.calls[0][1] == {"term": {"upload_id": UPLOAD_ID}}


def test_a_finished_import_is_served_without_calling_elasticsearch(db):
    make_record(db)
    ing.refresh_upload(db, FakeEs(indexed=200), UPLOAD_ID, now=NOW, **KWARGS)
    es = FakeEs(indexed=1)
    rec, stale = ing.refresh_upload(db, es, UPLOAD_ID, now=NOW, **KWARGS)
    assert es.calls == [] and rec["log_count"] == 200 and stale is False


def test_refresh_goes_through_processing(db):
    make_record(db)
    rec, _ = ing.refresh_upload(db, FakeEs(indexed=80), UPLOAD_ID, now=NOW, **KWARGS)
    assert rec["status"] == "PROCESSING" and rec["log_count"] == 80
    rec, _ = ing.refresh_upload(db, FakeEs(indexed=200), UPLOAD_ID, now=NOW + timedelta(seconds=2), **KWARGS)
    assert rec["status"] == "INDEXED"


def test_stall_is_detected_across_refreshes(db):
    make_record(db)
    ing.refresh_upload(db, FakeEs(indexed=150), UPLOAD_ID, now=NOW, **KWARGS)
    rec, _ = ing.refresh_upload(db, FakeEs(indexed=150), UPLOAD_ID, now=NOW + timedelta(seconds=20), **KWARGS)
    assert rec["status"] == "PROCESSING"
    rec, _ = ing.refresh_upload(db, FakeEs(indexed=150), UPLOAD_ID, now=NOW + timedelta(seconds=35), **KWARGS)
    assert rec["status"] == "INDEXED" and rec["rejected_count"] == 50


def test_nothing_arrived_stays_pending(db):
    make_record(db)
    rec, stale = ing.refresh_upload(db, FakeEs(), UPLOAD_ID, now=NOW + timedelta(hours=2), **KWARGS)
    assert rec["status"] == "PENDING" and stale is False


def test_elasticsearch_down_returns_the_stored_record_as_stale(db):
    make_record(db)
    rec, stale = ing.refresh_upload(db, FakeEs(error=ConnectionError("down")), UPLOAD_ID, now=NOW, **KWARGS)
    assert stale is True and rec["status"] == "PENDING"
    rec, stale = ing.refresh_upload(db, None, UPLOAD_ID, now=NOW, **KWARGS)
    assert stale is True


def test_unknown_upload_gives_none(db):
    assert ing.refresh_upload(db, FakeEs(), "UP-20261205-000000-0000", now=NOW, **KWARGS) == (None, False)


def test_a_finished_import_is_never_overwritten(db):
    make_record(db)
    ing.refresh_upload(db, FakeEs(indexed=200), UPLOAD_ID, now=NOW, **KWARGS)
    assert store.update_if_active(db, UPLOAD_ID, {"status": "ERROR", "log_count": 0}) is None
    assert store.get_upload(db, UPLOAD_ID)["status"] == "INDEXED"
    assert store.get_upload(db, UPLOAD_ID)["log_count"] == 200


def test_update_if_active_updates_an_active_import_and_caps_errors(db):
    make_record(db)
    errors = [{"line": None, "message": "x"}] * 50
    doc = store.update_if_active(db, UPLOAD_ID, {"status": "PROCESSING", "errors": errors})
    assert doc["status"] == "PROCESSING" and len(doc["errors"]) == store.MAX_STORED_ERRORS
    assert store.update_if_active(db, "UP-20261205-000000-0000", {"status": "PROCESSING"}) is None


# --- Route GET /upload/<id>/status ------------------------------------------------------------

def healthy_checks():
    return {name: (lambda: None) for name in ("mongodb", "redis", "elasticsearch")}


def make_client(db, es):
    app = create_app(checks=healthy_checks())
    app.extensions["db"] = db
    app.extensions["clients"] = {"elasticsearch": es}
    return app.test_client()


def test_status_route_follows_the_import_to_the_end(db):
    make_record(db)
    client = make_client(db, FakeEs())
    first = client.get(f"/upload/{UPLOAD_ID}/status").get_json()
    assert first["status"] == "PENDING" and first["progress_percent"] == 0 and first["completed_at"] is None
    client = make_client(db, FakeEs(indexed=100))
    middle = client.get(f"/upload/{UPLOAD_ID}/status").get_json()
    assert middle["status"] == "PROCESSING" and middle["progress_percent"] == 50
    client = make_client(db, FakeEs(indexed=195, rejected=5))
    last = client.get(f"/upload/{UPLOAD_ID}/status").get_json()
    assert last["status"] == "INDEXED" and last["progress_percent"] == 100
    assert last["log_count"] == 195 and last["rejected_count"] == 5 and last["lines_total"] == 200


def test_status_route_hides_internal_fields_and_uses_iso_dates(db):
    make_record(db)
    data = make_client(db, FakeEs(indexed=200)).get(f"/upload/{UPLOAD_ID}/status").get_json()
    assert "progress_count" not in data and "progress_at" not in data and "_id" not in data
    assert data["uploaded_at"].endswith("Z") and "T" in data["uploaded_at"]
    assert data["completed_at"].endswith("Z")
    assert set(data) >= {"upload_id", "filename", "file_type", "size_bytes", "status", "lines_total",
                         "log_count", "rejected_count", "progress_percent", "errors"}


def test_status_route_with_elasticsearch_down_returns_stored_status_and_flag(db):
    make_record(db)
    response = make_client(db, FakeEs(error=ConnectionError("down"))).get(f"/upload/{UPLOAD_ID}/status")
    data = response.get_json()
    assert response.status_code == 200 and data["status"] == "PENDING" and data["counts_stale"] is True


def test_status_route_unknown_or_invalid_id_is_a_404(db):
    client = make_client(db, FakeEs())
    assert client.get("/upload/UP-20261205-000000-0000/status").status_code == 404
    assert client.get("/upload/abc/status").status_code == 404
    assert client.get("/upload/..%2Fx/status").status_code == 404


def test_status_route_without_database_is_a_503():
    assert make_client(None, FakeEs()).get(f"/upload/{UPLOAD_ID}/status").status_code == 503
