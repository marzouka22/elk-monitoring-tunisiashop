import logging
import os
import re
import uuid

import pytest
from pymongo import MongoClient
from pymongo.errors import PyMongoError

import uploads_store as store


@pytest.fixture(scope="session")
def mongo_client():
    """Client MongoDB partagé. Si MongoDB est injoignable, les tests qui en ont besoin sont ignorés."""
    uri = os.getenv("MONGO_URI", "mongodb://mongodb:27017/logops")
    client = MongoClient(uri, serverSelectionTimeoutMS=1500)
    try:
        client.admin.command("ping")
    except PyMongoError:
        client.close()
        pytest.skip("MongoDB injoignable : test de la collection uploads ignoré")
    yield client
    client.close()


@pytest.fixture
def db(mongo_client):
    """Base temporaire (jamais la base `logops`), supprimée après chaque test."""
    database = mongo_client[f"logops_test_{uuid.uuid4().hex[:8]}"]
    store.ensure_indexes(database)
    yield database
    mongo_client.drop_database(database.name)


def make_upload(db, upload_id="UP-TEST-0001", **kwargs):
    values = dict(upload_id=upload_id, filename="logs.csv", file_type="csv", size_bytes=1234, lines_total=50)
    values.update(kwargs)
    return store.create_upload(db, **values)


# --- Tests qui ne nécessitent pas MongoDB ---------------------------------

def test_new_upload_id_format():
    # L'unicité est garantie par l'index unique de MongoDB, pas par le hasard : on ne la teste pas ici
    # (50 identifiants générés dans la même seconde peuvent, rarement, se répéter).
    ids = [store.new_upload_id() for _ in range(50)]
    assert all(re.fullmatch(r"UP-\d{8}-\d{6}-[0-9a-f]{4}", i) for i in ids)


def test_create_upload_rejects_unknown_file_type():
    with pytest.raises(ValueError):
        store.create_upload(None, upload_id="x", filename="a.exe", file_type="exe", size_bytes=1)


def test_update_status_rejects_unknown_status():
    with pytest.raises(ValueError):
        store.update_status(None, "x", "DONE")


def test_ensure_indexes_safely_never_raises(caplog):
    class BrokenDb:
        def __getitem__(self, name):
            raise ConnectionError("secret://user:motdepasse@hote")

    caplog.set_level(logging.WARNING, logger="logops.uploads")
    assert store.ensure_indexes_safely(BrokenDb()) is False
    assert "motdepasse" not in caplog.text
    assert "ConnectionError" in caplog.text


# --- Tests sur une vraie base MongoDB -------------------------------------

def test_indexes_are_created(db):
    info = db[store.COLLECTION].index_information()
    assert info["upload_id_1"]["unique"] is True
    assert "uploaded_at_-1" in info
    assert "status_1" in info


def test_create_upload_sets_default_fields(db):
    doc = make_upload(db)
    assert doc["status"] == store.PENDING
    assert doc["log_count"] == 0
    assert doc["rejected_count"] == 0
    assert doc["errors"] == []
    assert doc["completed_at"] is None
    assert doc["lines_total"] == 50
    assert doc["uploaded_at"] is not None
    assert "_id" not in doc


def test_get_upload_returns_the_document_or_none(db):
    make_upload(db)
    found = store.get_upload(db, "UP-TEST-0001")
    assert found["filename"] == "logs.csv"
    assert found["file_type"] == "csv"
    assert found["size_bytes"] == 1234
    assert store.get_upload(db, "UP-INCONNU") is None


def test_duplicate_upload_id_is_rejected(db):
    make_upload(db)
    with pytest.raises(store.DuplicateKeyError):
        make_upload(db)


def test_processing_status_has_no_completion_date(db):
    make_upload(db)
    doc = store.update_status(db, "UP-TEST-0001", store.PROCESSING)
    assert doc["status"] == store.PROCESSING
    assert doc["completed_at"] is None


def test_indexed_status_records_counts_and_completion(db):
    make_upload(db)
    doc = store.update_status(db, "UP-TEST-0001", store.INDEXED, log_count=47, rejected_count=3)
    assert doc["status"] == store.INDEXED
    assert doc["log_count"] == 47
    assert doc["rejected_count"] == 3
    assert doc["completed_at"] is not None


def test_error_status_records_errors_and_completion(db):
    make_upload(db)
    errors = [{"line": 7, "message": "JSON invalide"}]
    doc = store.update_status(db, "UP-TEST-0001", store.ERROR, rejected_count=50, errors=errors)
    assert doc["status"] == store.ERROR
    assert doc["errors"] == errors
    assert doc["completed_at"] is not None


def test_stored_errors_are_capped(db):
    make_upload(db)
    errors = [{"line": n, "message": "x"} for n in range(100)]
    doc = store.update_status(db, "UP-TEST-0001", store.ERROR, rejected_count=100, errors=errors)
    assert len(doc["errors"]) == store.MAX_STORED_ERRORS
    assert doc["rejected_count"] == 100


def test_update_status_on_unknown_upload_returns_none(db):
    assert store.update_status(db, "UP-INCONNU", store.INDEXED) is None
