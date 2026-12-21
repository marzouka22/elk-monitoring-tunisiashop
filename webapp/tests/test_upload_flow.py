import io
import os
import time
import uuid

import pytest
from pymongo import MongoClient
from pymongo.errors import PyMongoError, ServerSelectionTimeoutError

import staging
import upload_routes
import uploads_store
from app import create_app

HEADER = "timestamp,level,service,status_code,response_time_ms,city,payment_method,user_id,order_id,amount_tnd,ip,upload_id,message"
CSV_ROW = "2026-12-04T10:00:00Z,INFO,catalog,200,42,Tunis,-,U1001,-,0.0,41.226.10.5,UP-1,Consultation du catalogue"
CSV_CONTENT = f"{HEADER}\n{CSV_ROW}\n{CSV_ROW}\n"
TXT_LINE = (
    '2026-12-04T10:00:00Z [INFO] catalog status=200 time=42ms city=Tunis method=- user=U1001 '
    'order=- amount=0.0 ip=41.226.10.5 upload=UP-1 msg="Consultation du catalogue"'
)


def healthy_checks():
    return {name: (lambda: None) for name in ("mongodb", "redis", "elasticsearch")}


# --- Fixtures ----------------------------------------------------------------

@pytest.fixture(scope="session")
def mongo_client():
    """Client MongoDB partagé. Si MongoDB est injoignable, les tests qui en ont besoin sont ignorés."""
    uri = os.getenv("MONGO_URI", "mongodb://mongodb:27017/logops")
    client = MongoClient(uri, serverSelectionTimeoutMS=1500)
    try:
        client.admin.command("ping")
    except PyMongoError:
        client.close()
        pytest.skip("MongoDB injoignable : test de la confirmation ignoré")
    yield client
    client.close()


@pytest.fixture
def db(mongo_client):
    database = mongo_client[f"logops_test_{uuid.uuid4().hex[:8]}"]
    uploads_store.ensure_indexes(database)
    yield database
    mongo_client.drop_database(database.name)


@pytest.fixture
def dirs(tmp_path):
    return {"staging": tmp_path / "staging", "uploads": tmp_path / "uploads"}


def make_client(dirs, db=None, **overrides):
    config = {"STAGING_DIR": str(dirs["staging"]), "UPLOADS_DIR": str(dirs["uploads"])}
    config.update(overrides)
    app = create_app(checks=healthy_checks(), config=config)
    app.extensions["db"] = db
    return app.test_client()


@pytest.fixture
def client(dirs):
    return make_client(dirs)


@pytest.fixture
def client_with_db(dirs, db):
    return make_client(dirs, db=db)


def send(client, content, name="logs.csv"):
    data = content if isinstance(content, bytes) else content.encode("utf-8")
    return client.post("/upload", data={"file": (io.BytesIO(data), name)}, content_type="multipart/form-data")


def staged_ids(dirs):
    return sorted(os.listdir(dirs["staging"])) if dirs["staging"].exists() else []


def uploaded_files(dirs):
    return sorted(os.listdir(dirs["uploads"])) if dirs["uploads"].exists() else []


# --- POST /upload ----------------------------------------------------------------

def test_valid_csv_is_staged_with_preview_and_nothing_is_imported(client, dirs):
    response = send(client, CSV_CONTENT)
    data = response.get_json()
    assert response.status_code == 201
    assert staging.is_valid_upload_id(data["upload_id"])
    assert data["filename"] == "logs.csv"
    assert data["file_type"] == "csv"
    assert data["lines_total"] == 2
    assert data["size_bytes"] == len(CSV_CONTENT.encode("utf-8"))
    assert data["state"] == "AWAITING_CONFIRMATION"
    assert data["preview"]["rows_shown"] == 2
    assert data["preview"]["rows"][0]["values"]["city"] == "Tunis"
    assert staged_ids(dirs) == [data["upload_id"]]
    assert uploaded_files(dirs) == []  # rien n'est dans le dossier surveillé par Logstash


def test_valid_json_and_txt_are_accepted(client):
    assert send(client, '{"level": "INFO"}\n', "a.json").get_json()["file_type"] == "json"
    assert send(client, TXT_LINE + "\n", "a.txt").get_json()["file_type"] == "txt"


def test_invalid_csv_is_refused_with_line_numbers_and_nothing_is_kept(client, dirs):
    response = send(client, f"{HEADER}\n{CSV_ROW}\nx,y\n")
    data = response.get_json()
    assert response.status_code == 422
    assert data["valid"] is False
    assert data["errors"][0]["code"] == "csv_colonnes" and data["errors"][0]["line"] == 3
    assert staged_ids(dirs) == []


def test_unknown_extension_is_refused(client, dirs):
    response = send(client, "abc", "virus.exe")
    assert response.status_code == 422
    assert response.get_json()["errors"][0]["code"] == "extension_invalide"
    assert staged_ids(dirs) == []


def test_missing_file_field_is_a_400(client):
    assert client.post("/upload", data={}, content_type="multipart/form-data").status_code == 400
    assert client.post("/upload", data={"file": (io.BytesIO(b"x"), "")}, content_type="multipart/form-data").status_code == 400


def test_file_over_the_limit_is_refused_with_422(dirs):
    client = make_client(dirs, MAX_UPLOAD_MB=0.001)
    response = send(client, "x" * 3000, "a.txt")
    assert response.status_code == 422
    assert response.get_json()["errors"][0]["code"] == "fichier_trop_gros"
    assert staged_ids(dirs) == []


def test_request_far_over_the_limit_is_refused_with_413_json(dirs):
    client = make_client(dirs, MAX_UPLOAD_MB=0.001)
    response = send(client, b"x" * (2 * 1024 * 1024), "a.txt")
    data = response.get_json()
    assert response.status_code == 413
    assert data["errors"][0]["code"] == "fichier_trop_gros"
    assert "maximum" in data["errors"][0]["message"]
    assert staged_ids(dirs) == []


def test_file_is_cleaned_before_staging(client, dirs):
    raw = b"\xef\xbb\xbf" + f"{HEADER}\r\n\r\n{CSV_ROW}\r\n\r\n{CSV_ROW}\r\n".encode("utf-8")
    data = send(client, raw).get_json()
    assert data["lines_total"] == 2
    staged = dirs["staging"] / data["upload_id"] / "data.csv"
    assert staged.read_bytes() == CSV_CONTENT.encode("utf-8")


def test_non_latin_file_name_gets_a_fallback_name(client):
    assert send(client, CSV_CONTENT, "تقرير.csv").get_json()["filename"] == "fichier.csv"


def test_file_name_is_sanitized(client):
    assert send(client, CSV_CONTENT, "rapport ventes (1).csv").get_json()["filename"] == "rapport_ventes_1.csv"
    name = send(client, CSV_CONTENT, "../../etc/passwd.csv").get_json()["filename"]
    assert "/" not in name and ".." not in name and name.endswith(".csv")


def test_a_file_named_meta_json_does_not_clash_with_the_metadata(client):
    response = send(client, '{"level": "INFO"}\n', "meta.json")
    assert response.status_code == 201
    upload_id = response.get_json()["upload_id"]
    assert client.get(f"/upload/{upload_id}/preview").status_code == 200


def test_preview_shows_the_display_name_after_upload(client):
    upload_id = send(client, CSV_CONTENT, "rapport ventes.csv").get_json()["upload_id"]
    data = client.get(f"/upload/{upload_id}/preview").get_json()
    assert data["filename"] == "rapport_ventes.csv" and data["rows_shown"] == 2


def test_abandoned_imports_are_purged_on_the_next_upload(client, dirs):
    old = send(client, CSV_CONTENT).get_json()["upload_id"]
    past = time.time() - 48 * 3600
    os.utime(dirs["staging"] / old, (past, past))
    recent = send(client, CSV_CONTENT).get_json()["upload_id"]
    third = send(client, CSV_CONTENT).get_json()["upload_id"]
    assert old not in staged_ids(dirs)
    assert recent in staged_ids(dirs) and third in staged_ids(dirs)


def test_taken_upload_id_is_regenerated(client, dirs, monkeypatch):
    taken = "UP-20261204-120000-abcd"
    (dirs["staging"] / taken).mkdir(parents=True)
    ids = iter([taken, "UP-20261204-120000-ef01"])
    monkeypatch.setattr(uploads_store, "new_upload_id", lambda: next(ids))
    assert send(client, CSV_CONTENT).get_json()["upload_id"] == "UP-20261204-120000-ef01"


# --- DELETE /upload/<id> -------------------------------------------------------------

def test_cancel_removes_the_staged_file_and_imports_nothing(client, dirs):
    upload_id = send(client, CSV_CONTENT).get_json()["upload_id"]
    response = client.delete(f"/upload/{upload_id}")
    assert response.status_code == 200 and response.get_json()["cancelled"] is True
    assert staged_ids(dirs) == []
    assert uploaded_files(dirs) == []
    assert client.get(f"/upload/{upload_id}/preview").status_code == 404


def test_cancel_unknown_or_invalid_id_is_a_404(client):
    assert client.delete("/upload/UP-20261204-120000-abcd").status_code == 404
    assert client.delete("/upload/abc").status_code == 404


# --- POST /upload/<id>/confirm -----------------------------------------------------------

def test_confirm_creates_the_record_and_moves_the_file(client_with_db, dirs, db):
    staged = send(client_with_db, CSV_CONTENT, "rapport ventes.csv").get_json()
    upload_id = staged["upload_id"]
    response = client_with_db.post(f"/upload/{upload_id}/confirm")
    data = response.get_json()
    assert response.status_code == 202
    assert data["status"] == "PENDING" and data["upload_id"] == upload_id
    assert uploaded_files(dirs) == [f"{upload_id}.csv"]
    assert (dirs["uploads"] / f"{upload_id}.csv").read_bytes() == CSV_CONTENT.encode("utf-8")
    assert staged_ids(dirs) == []
    record = uploads_store.get_upload(db, upload_id)
    assert record["status"] == uploads_store.PENDING
    assert record["filename"] == "rapport_ventes.csv"
    assert record["file_type"] == "csv"
    assert record["lines_total"] == 2
    assert record["size_bytes"] == staged["size_bytes"]
    assert record["log_count"] == 0 and record["completed_at"] is None


def test_confirming_twice_gives_404_and_one_record(client_with_db, db):
    upload_id = send(client_with_db, CSV_CONTENT).get_json()["upload_id"]
    assert client_with_db.post(f"/upload/{upload_id}/confirm").status_code == 202
    assert client_with_db.post(f"/upload/{upload_id}/confirm").status_code == 404
    assert db[uploads_store.COLLECTION].count_documents({"upload_id": upload_id}) == 1


def test_confirm_unknown_or_invalid_id_is_a_404(client_with_db):
    assert client_with_db.post("/upload/UP-20261204-120000-abcd/confirm").status_code == 404
    assert client_with_db.post("/upload/abc/confirm").status_code == 404


def test_cancel_after_confirmation_does_not_touch_the_imported_file(client_with_db, dirs):
    upload_id = send(client_with_db, CSV_CONTENT).get_json()["upload_id"]
    client_with_db.post(f"/upload/{upload_id}/confirm")
    assert client_with_db.delete(f"/upload/{upload_id}").status_code == 404
    assert uploaded_files(dirs) == [f"{upload_id}.csv"]


def test_confirm_with_existing_record_gives_409_and_keeps_the_file_staged(client_with_db, dirs, db):
    upload_id = send(client_with_db, CSV_CONTENT).get_json()["upload_id"]
    uploads_store.create_upload(db, upload_id=upload_id, filename="x.csv", file_type="csv", size_bytes=1)
    assert client_with_db.post(f"/upload/{upload_id}/confirm").status_code == 409
    assert staged_ids(dirs) == [upload_id] and uploaded_files(dirs) == []


def test_failed_move_removes_the_record_so_the_user_can_retry(client_with_db, dirs, db, monkeypatch):
    upload_id = send(client_with_db, CSV_CONTENT).get_json()["upload_id"]

    def boom(*_args):
        raise OSError("disque plein")

    monkeypatch.setattr(upload_routes.os, "replace", boom)
    response = client_with_db.post(f"/upload/{upload_id}/confirm")
    assert response.status_code == 500
    assert uploads_store.get_upload(db, upload_id) is None
    assert staged_ids(dirs) == [upload_id] and uploaded_files(dirs) == []
    monkeypatch.undo()
    assert client_with_db.post(f"/upload/{upload_id}/confirm").status_code == 202


# --- Confirmation sans MongoDB (aucune base nécessaire) -----------------------------------

def test_confirm_without_database_gives_503_and_keeps_the_file_staged(client, dirs):
    upload_id = send(client, CSV_CONTENT).get_json()["upload_id"]
    response = client.post(f"/upload/{upload_id}/confirm")
    assert response.status_code == 503
    assert staged_ids(dirs) == [upload_id] and uploaded_files(dirs) == []


def test_confirm_with_unreachable_mongodb_gives_503_and_keeps_the_file_staged(dirs):
    class UnreachableDb:
        def __getitem__(self, name):
            raise ServerSelectionTimeoutError("mongodb:27017 injoignable")

    client = make_client(dirs, db=UnreachableDb())
    upload_id = send(client, CSV_CONTENT).get_json()["upload_id"]
    assert client.post(f"/upload/{upload_id}/confirm").status_code == 503
    assert staged_ids(dirs) == [upload_id] and uploaded_files(dirs) == []


# --- Dossier de transit et fiches ----------------------------------------------------------

def test_create_staging_dir_refuses_an_existing_id(tmp_path):
    staging.create_staging_dir(str(tmp_path), "UP-20261204-120000-abcd")
    with pytest.raises(FileExistsError):
        staging.create_staging_dir(str(tmp_path), "UP-20261204-120000-abcd")
    with pytest.raises(ValueError):
        staging.create_staging_dir(str(tmp_path), "../evil")


def test_purge_expired_only_removes_old_imports(tmp_path):
    old = staging.create_staging_dir(str(tmp_path), "UP-20261201-120000-aaaa")
    staging.create_staging_dir(str(tmp_path), "UP-20261204-120000-bbbb")
    (tmp_path / "autre_dossier").mkdir()
    past = time.time() - 48 * 3600
    os.utime(old, (past, past))
    assert staging.purge_expired(str(tmp_path), 24 * 3600) == 1
    assert sorted(os.listdir(tmp_path)) == ["UP-20261204-120000-bbbb", "autre_dossier"]


def test_delete_upload_removes_the_record(db):
    uploads_store.create_upload(db, upload_id="UP-X", filename="a.csv", file_type="csv", size_bytes=1)
    assert uploads_store.delete_upload(db, "UP-X") is True
    assert uploads_store.delete_upload(db, "UP-X") is False
