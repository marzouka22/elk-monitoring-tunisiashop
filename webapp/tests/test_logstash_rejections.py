"""ELK-33 : un fichier dont certaines lignes seront rejetées par Logstash ou Elasticsearch ne doit pas être refusé
par l'application (il ne bloque rien) : la validation ne contrôle que la structure, pas le sens des valeurs."""
import io
import json
import os

import pytest

import preview
import staging
import validation as v
from app import create_app

HEADER = ",".join(v.CSV_COLUMNS)
GOOD_ROW = "2026-12-04T10:00:00Z,INFO,catalog,200,42,Tunis,-,U1001,-,0.0,41.226.10.5,UP-1,Consultation du catalogue"
BAD_DATE_ROW = GOOD_ROW.replace("2026-12-04T10:00:00Z", "pas-une-date")
BAD_VALUE_ROW = GOOD_ROW.replace(",200,", ",abc,")
GOOD_JSON = {"timestamp": "2026-12-04T10:00:00Z", "level": "INFO", "service": "catalog", "status_code": 200}
GOOD_TXT = (
    '2026-12-04T10:00:00Z [INFO] catalog status=200 time=42ms city=Tunis method=- user=U1001 '
    'order=- amount=0.0 ip=41.226.10.5 upload=UP-1 msg="Consultation du catalogue"'
)


def csv_file(*rows):
    return f"{HEADER}\n" + "\n".join(rows) + "\n"


def validate(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return v.validate_file(path, name)


# --- La validation laisse passer ce que seul Logstash peut juger ---------------------------

def test_csv_with_an_unreadable_date_passes_validation(tmp_path):
    result = validate(tmp_path, "a.csv", csv_file(GOOD_ROW, BAD_DATE_ROW, GOOD_ROW))
    assert result.valid and result.lines_total == 3


def test_csv_with_a_non_numeric_status_code_passes_validation(tmp_path):
    result = validate(tmp_path, "a.csv", csv_file(GOOD_ROW, BAD_VALUE_ROW))
    assert result.valid and result.lines_total == 2


def test_json_with_an_unreadable_date_and_a_bad_value_passes_validation(tmp_path):
    lines = [
        json.dumps(GOOD_JSON),
        json.dumps({**GOOD_JSON, "timestamp": "pas-une-date"}),
        json.dumps({**GOOD_JSON, "status_code": "abc"}),
    ]
    result = validate(tmp_path, "a.json", "\n".join(lines) + "\n")
    assert result.valid and result.lines_total == 3


def test_txt_lines_that_the_grok_would_reject_pass_validation(tmp_path):
    bad_status = GOOD_TXT.replace("status=200", "status=abc")
    bad_date = GOOD_TXT.replace("2026-12-04T10:00:00Z", "pas-une-date", 1)
    result = validate(tmp_path, "a.txt", "\n".join([GOOD_TXT, bad_status, bad_date]) + "\n")
    assert result.valid and result.lines_total == 3


def test_preview_flags_the_txt_lines_that_logstash_will_reject(tmp_path):
    bad_status = GOOD_TXT.replace("status=200", "status=abc")
    bad_date = GOOD_TXT.replace("2026-12-04T10:00:00Z", "pas-une-date", 1)
    path = tmp_path / "a.txt"
    path.write_text("\n".join([GOOD_TXT, bad_status, bad_date]) + "\n", encoding="utf-8")
    rows = preview.build_preview(str(path), "a.txt")["rows"]
    assert [row["values"] is not None for row in rows] == [True, False, False]


def test_preview_of_a_csv_with_bad_values_shows_them_as_written(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text(csv_file(BAD_DATE_ROW, BAD_VALUE_ROW), encoding="utf-8")
    rows = preview.build_preview(str(path), "a.csv")["rows"]
    assert rows[0]["values"]["timestamp"] == "pas-une-date"
    assert rows[1]["values"]["status_code"] == "abc"


# --- Le fichier traverse tout le parcours d'import ---------------------------------------------

def make_client(tmp_path, db):
    config = {"STAGING_DIR": str(tmp_path / "staging"), "UPLOADS_DIR": str(tmp_path / "uploads")}
    app = create_app(checks={n: (lambda: None) for n in ("mongodb", "redis", "elasticsearch")}, config=config)
    app.extensions["db"] = db
    return app.test_client()


def test_a_file_with_semantic_errors_is_staged_confirmed_and_handed_to_logstash(tmp_path, db):
    client = make_client(tmp_path, db)
    content = csv_file(GOOD_ROW, BAD_DATE_ROW, BAD_VALUE_ROW, GOOD_ROW).encode("utf-8")
    response = client.post("/upload", data={"file": (io.BytesIO(content), "logs.csv")}, content_type="multipart/form-data")
    data = response.get_json()
    assert response.status_code == 201 and data["lines_total"] == 4
    assert [row["values"] is not None for row in data["preview"]["rows"]] == [True] * 4
    upload_id = data["upload_id"]
    assert staging.is_valid_upload_id(upload_id)

    confirmed = client.post(f"/upload/{upload_id}/confirm")
    assert confirmed.status_code == 202 and confirmed.get_json()["status"] == "PENDING"
    assert os.listdir(tmp_path / "uploads") == [f"{upload_id}.csv"]
    delivered = (tmp_path / "uploads" / f"{upload_id}.csv").read_text(encoding="utf-8")
    assert "pas-une-date" in delivered and ",abc," in delivered


def test_a_structurally_broken_file_is_still_refused_before_logstash(tmp_path, db):
    client = make_client(tmp_path, db)
    broken = csv_file(GOOD_ROW, "2026-12-04T10:00:00Z,INFO").encode("utf-8")
    response = client.post("/upload", data={"file": (io.BytesIO(broken), "logs.csv")}, content_type="multipart/form-data")
    assert response.status_code == 422
    assert response.get_json()["errors"][0]["code"] == "csv_colonnes"
    assert not (tmp_path / "uploads").exists() or os.listdir(tmp_path / "uploads") == []
