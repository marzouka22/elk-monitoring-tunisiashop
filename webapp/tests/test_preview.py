import json

import pytest

import preview as p
import validation as v

HEADER = ",".join(v.CSV_COLUMNS)
TXT_LINE = (
    '2026-12-04T10:00:00Z [INFO] catalog status=200 time=42ms city=Tunis method=- user=U1001 '
    'order=- amount=0.0 ip=41.226.10.5 upload=UP-1 msg="Consultation du catalogue"'
)


def csv_row(n):
    return f"2026-12-04T10:00:{n % 60:02d}Z,INFO,catalog,200,{n},Tunis,-,U{n},-,0.0,41.226.10.5,UP-1,Ligne {n}"


def write(tmp_path, name, content):
    path = tmp_path / name
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return path


def preview(tmp_path, name, content, **kwargs):
    return p.build_preview(write(tmp_path, name, content), name, **kwargs)


# --- CSV ---------------------------------------------------------------------

def test_csv_shows_the_first_10_data_rows_with_file_line_numbers(tmp_path):
    rows = "\n".join(csv_row(n) for n in range(1, 13))
    data = preview(tmp_path, "a.csv", f"{HEADER}\n{rows}\n")
    assert data["file_type"] == "csv"
    assert data["columns"] == v.CSV_COLUMNS
    assert data["rows_shown"] == 10 and len(data["rows"]) == 10
    assert data["has_more"] is True
    assert data["rows"][0]["line"] == 2
    assert data["rows"][-1]["line"] == 11
    assert data["rows"][0]["values"]["service"] == "catalog"
    assert data["rows"][0]["values"]["message"] == "Ligne 1"


def test_csv_with_fewer_than_10_rows_has_no_more(tmp_path):
    data = preview(tmp_path, "a.csv", f"{HEADER}\n{csv_row(1)}\n{csv_row(2)}\n")
    assert data["rows_shown"] == 2
    assert data["has_more"] is False


def test_csv_exactly_10_rows_has_no_more(tmp_path):
    rows = "\n".join(csv_row(n) for n in range(10))
    assert preview(tmp_path, "a.csv", f"{HEADER}\n{rows}\n")["has_more"] is False


def test_csv_header_only_gives_no_rows(tmp_path):
    data = preview(tmp_path, "a.csv", f"{HEADER}\n")
    assert data["rows"] == [] and data["has_more"] is False


def test_csv_bad_row_is_returned_raw_instead_of_failing(tmp_path):
    data = preview(tmp_path, "a.csv", f"{HEADER}\n{csv_row(1)}\na,b\n{csv_row(2)}\n")
    assert data["rows"][1]["values"] is None
    assert data["rows"][1]["raw"] == "a,b"
    assert data["rows"][1]["line"] == 3
    assert data["rows"][2]["values"] is not None


def test_csv_with_bom_crlf_and_blank_lines_keeps_physical_line_numbers(tmp_path):
    content = b"\xef\xbb\xbf" + f"{HEADER}\r\n\r\n{csv_row(1)}\r\n\r\n{csv_row(2)}\r\n".encode("utf-8")
    data = preview(tmp_path, "a.csv", content)
    assert data["columns"][0] == "timestamp"
    assert [r["line"] for r in data["rows"]] == [3, 5]
    assert data["rows"][0]["values"]["message"] == "Ligne 1"


# --- JSON --------------------------------------------------------------------

def test_json_shows_first_10_objects_and_the_union_of_keys(tmp_path):
    lines = [json.dumps({"level": "INFO", "n": n}) for n in range(10)]
    lines.append(json.dumps({"level": "ERROR", "extra": 1}))
    data = preview(tmp_path, "a.json", "\n".join(lines) + "\n")
    assert data["rows_shown"] == 10 and data["has_more"] is True
    assert data["columns"] == ["level", "n"]
    assert data["rows"][3]["values"] == {"level": "INFO", "n": 3}


def test_json_invalid_line_is_returned_raw(tmp_path):
    data = preview(tmp_path, "a.json", '{"level": "INFO"}\n{"level": "IN\n42\n')
    assert data["rows"][0]["values"] == {"level": "INFO"}
    assert data["rows"][1]["values"] is None and data["rows"][1]["raw"].startswith('{"level"')
    assert data["rows"][2]["values"] is None and data["rows"][2]["raw"] == "42"


def test_json_nested_values_are_shown_as_text(tmp_path):
    data = preview(tmp_path, "a.json", json.dumps({"meta": {"a": [1, 2]}}) + "\n")
    assert data["rows"][0]["values"]["meta"] == '{"a": [1, 2]}'


# --- TXT ---------------------------------------------------------------------

def test_txt_line_is_split_like_the_logstash_grok(tmp_path):
    data = preview(tmp_path, "a.txt", TXT_LINE + "\n")
    values = data["rows"][0]["values"]
    assert data["columns"] == p.TXT_FIELDS
    assert values["timestamp"] == "2026-12-04T10:00:00Z"
    assert values["level"] == "INFO"
    assert values["service"] == "catalog"
    assert values["status_code"] == "200"
    assert values["response_time_ms"] == "42"
    assert values["city"] == "Tunis"
    assert values["ip"] == "41.226.10.5"
    assert values["message"] == "Consultation du catalogue"


def test_txt_with_spaces_accents_and_payment_method(tmp_path):
    line = (
        '2026-12-04T10:00:00Z [ERROR] payment status=500 time=1164ms city=Ben Arous '
        'method=paiement_livraison user=U1005 order=ORD-627398 amount=78.628 ip=196.203.94.30 '
        'upload=UP-1 msg="Erreur passerelle de paiement, échec"'
    )
    values = preview(tmp_path, "a.txt", line + "\n")["rows"][0]["values"]
    assert values["city"] == "Ben Arous"
    assert values["payment_method"] == "paiement_livraison"
    assert values["order_id"] == "ORD-627398"
    assert values["amount_tnd"] == "78.628"
    assert values["message"] == "Erreur passerelle de paiement, échec"


def test_txt_line_logstash_would_reject_is_flagged_with_its_raw_text(tmp_path):
    data = preview(tmp_path, "a.txt", f"{TXT_LINE}\nLIGNE CORROMPUE : format inattendu\n")
    assert data["rows"][0]["values"] is not None
    assert data["rows"][1]["values"] is None
    assert data["rows"][1]["raw"] == "LIGNE CORROMPUE : format inattendu"
    assert data["rows"][1]["line"] == 2


def test_txt_with_windows_line_endings_is_recognized(tmp_path):
    data = preview(tmp_path, "a.txt", (TXT_LINE + "\r\n").encode("utf-8"))
    assert data["rows"][0]["values"] is not None


# --- Général -----------------------------------------------------------------

def test_long_values_are_truncated(tmp_path):
    data = preview(tmp_path, "a.json", json.dumps({"message": "x" * 500}) + "\n")
    value = data["rows"][0]["values"]["message"]
    assert len(value) == p.MAX_VALUE_LENGTH + 1 and value.endswith("…")


def test_long_raw_lines_are_truncated(tmp_path):
    data = preview(tmp_path, "a.txt", "y" * 500 + "\n")
    assert len(data["rows"][0]["raw"]) == p.MAX_VALUE_LENGTH + 1


def test_unsupported_extension_raises(tmp_path):
    with pytest.raises(ValueError):
        preview(tmp_path, "a.exe", "abc")


def test_limit_can_be_changed(tmp_path):
    rows = "\n".join(csv_row(n) for n in range(5))
    data = preview(tmp_path, "a.csv", f"{HEADER}\n{rows}\n", limit=3)
    assert data["rows_shown"] == 3 and data["has_more"] is True and data["limit"] == 3


def test_result_is_json_serializable(tmp_path):
    json.dumps(preview(tmp_path, "a.txt", TXT_LINE + "\nautre\n"), ensure_ascii=False)
