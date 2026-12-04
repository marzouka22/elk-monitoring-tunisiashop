import json
import subprocess
import sys
from pathlib import Path

import validation as v

HEADER = ",".join(v.CSV_COLUMNS)
GOOD_ROW = "2026-12-04T10:00:00Z,INFO,catalog,200,42,Tunis,-,U1001,-,0.0,41.226.10.5,UP-1,Consultation du catalogue"
GOOD_JSON = json.dumps({"timestamp": "2026-12-04T10:00:00Z", "level": "INFO", "service": "catalog"})
GOOD_TXT = (
    '2026-12-04T10:00:00Z [INFO] catalog status=200 time=42ms city=Tunis method=- user=U1001 '
    'order=- amount=0.0 ip=41.226.10.5 upload=UP-1 msg="Consultation du catalogue"'
)


def write(tmp_path, name, content):
    path = tmp_path / name
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return path


def check(tmp_path, name, content, **kwargs):
    path = write(tmp_path, name, content)
    return v.validate_file(path, name, **kwargs)


def codes(result):
    return [e["code"] for e in result.errors]


# --- Extension, taille, fichier vide ---------------------------------------

def test_unknown_extension_is_refused_with_explicit_message(tmp_path):
    result = check(tmp_path, "virus.exe", "abc")
    assert not result.valid
    assert codes(result) == ["extension_invalide"]
    assert ".exe" in result.errors[0]["message"]
    assert ".csv" in result.errors[0]["message"]


def test_file_without_extension_is_refused(tmp_path):
    assert codes(check(tmp_path, "logs", "abc")) == ["extension_invalide"]


def test_extension_check_ignores_case(tmp_path):
    result = check(tmp_path, "LOGS.CSV", f"{HEADER}\n{GOOD_ROW}\n")
    assert result.valid and result.file_type == "csv"


def test_all_three_formats_are_accepted(tmp_path):
    assert check(tmp_path, "a.csv", f"{HEADER}\n{GOOD_ROW}\n").valid
    assert check(tmp_path, "a.json", GOOD_JSON + "\n").valid
    assert check(tmp_path, "a.txt", GOOD_TXT + "\n").valid


def test_empty_file_is_refused(tmp_path):
    assert codes(check(tmp_path, "a.txt", "")) == ["fichier_vide"]


def test_file_over_the_limit_is_refused(tmp_path):
    result = check(tmp_path, "a.txt", "x" * 101, max_bytes=100)
    assert codes(result) == ["fichier_trop_gros"]
    assert "volumineux" in result.errors[0]["message"]


def test_file_exactly_at_the_limit_is_accepted(tmp_path):
    assert check(tmp_path, "a.txt", "x" * 100, max_bytes=100).valid


def test_default_limit_is_100_mb():
    from config import Config

    assert Config.MAX_UPLOAD_MB == 100


# --- Encodage ----------------------------------------------------------------

def test_non_utf8_file_is_refused_with_line_number(tmp_path):
    result = check(tmp_path, "a.txt", b"ligne ok\nligne \xff\xfe cass\xe9e\n")
    assert codes(result) == ["encodage_invalide"]
    assert result.errors[0]["line"] == 2


def test_binary_content_is_refused(tmp_path):
    result = check(tmp_path, "a.txt", b"debut\x00fin\n")
    assert codes(result) == ["encodage_invalide"]
    assert "binaire" in result.errors[0]["message"]


def test_utf8_bom_and_windows_line_endings_are_tolerated(tmp_path):
    content = b"\xef\xbb\xbf" + f"{HEADER}\r\n{GOOD_ROW}\r\n".encode("utf-8")
    result = check(tmp_path, "a.csv", content)
    assert result.valid and result.lines_total == 1


# --- CSV ---------------------------------------------------------------------

def test_valid_csv_counts_data_lines_only(tmp_path):
    result = check(tmp_path, "a.csv", f"{HEADER}\n{GOOD_ROW}\n\n{GOOD_ROW}\n\n")
    assert result.valid
    assert result.lines_total == 2


def test_csv_with_wrong_header_is_refused_and_lists_expected_columns(tmp_path):
    result = check(tmp_path, "a.csv", "a,b,c\n1,2,3\n")
    assert codes(result) == ["csv_entete"]
    assert result.errors[0]["line"] == 1
    assert "timestamp" in result.errors[0]["message"]
    assert "message" in result.errors[0]["message"]


def test_csv_with_wrong_column_count_reports_the_line_number(tmp_path):
    result = check(tmp_path, "a.csv", f"{HEADER}\n{GOOD_ROW}\n2026-12-04T10:00:00Z,INFO,catalog\n{GOOD_ROW}\n")
    assert not result.valid
    assert codes(result) == ["csv_colonnes"]
    assert result.errors[0]["line"] == 3
    assert "3 colonnes" in result.errors[0]["message"]


def test_csv_with_unclosed_quote_reports_the_line_number(tmp_path):
    result = check(tmp_path, "a.csv", f'{HEADER}\n"2026-12-04T10:00:00Z,INFO,payment\n{GOOD_ROW}\n')
    assert codes(result) == ["csv_format"]
    assert result.errors[0]["line"] == 2


def test_csv_with_header_only_has_no_data(tmp_path):
    assert codes(check(tmp_path, "a.csv", f"{HEADER}\n")) == ["aucune_donnee"]


def test_csv_quoted_comma_is_one_column(tmp_path):
    row = GOOD_ROW.rsplit(",", 1)[0] + ',"Paiement, accepté"'
    assert check(tmp_path, "a.csv", f"{HEADER}\n{row}\n").valid


# --- JSON --------------------------------------------------------------------

def test_json_with_invalid_line_reports_the_line_number(tmp_path):
    result = check(tmp_path, "a.json", f'{GOOD_JSON}\n{{"timestamp": "2026-01-01", "level": "IN\n{GOOD_JSON}\n')
    assert codes(result) == ["json_invalide"]
    assert result.errors[0]["line"] == 2
    assert result.lines_total == 3


def test_json_array_is_refused_with_a_hint(tmp_path):
    result = check(tmp_path, "a.json", f"[{GOOD_JSON}, {GOOD_JSON}]\n")
    assert codes(result) == ["json_tableau"]
    assert "un objet JSON par ligne" in result.errors[0]["message"]


def test_json_line_that_is_not_an_object_is_refused(tmp_path):
    result = check(tmp_path, "a.json", f"{GOOD_JSON}\n42\n")
    assert codes(result) == ["json_non_objet"]
    assert result.errors[0]["line"] == 2


def test_pretty_printed_json_object_is_refused(tmp_path):
    result = check(tmp_path, "a.json", '{\n  "level": "INFO"\n}\n')
    assert not result.valid
    assert result.errors[0]["line"] == 1


# --- TXT ---------------------------------------------------------------------

def test_txt_with_only_blank_lines_has_no_data(tmp_path):
    assert codes(check(tmp_path, "a.txt", "\n  \n\n")) == ["aucune_donnee"]


def test_txt_lines_not_matching_the_log_format_are_left_to_logstash(tmp_path):
    result = check(tmp_path, "a.txt", "n'importe quel texte\nautre ligne\n")
    assert result.valid and result.lines_total == 2


# --- Résultat ----------------------------------------------------------------

def test_reported_errors_are_capped_but_total_is_exact(tmp_path):
    rows = "\n".join(["a,b"] * 50)
    result = check(tmp_path, "a.csv", f"{HEADER}\n{rows}\n")
    assert result.errors_total == 50
    assert len(result.errors) == v.MAX_REPORTED_ERRORS
    assert result.to_dict()["errors_total"] == 50


def test_result_is_json_serializable_with_expected_keys(tmp_path):
    data = check(tmp_path, "a.csv", f"{HEADER}\n{GOOD_ROW}\nx,y\n").to_dict()
    json.dumps(data, ensure_ascii=False)
    assert set(data) == {"valid", "file_type", "lines_total", "errors_total", "errors"}
    assert set(data["errors"][0]) == {"code", "line", "message"}


def test_expected_csv_columns_match_the_pipeline_contract():
    assert len(v.CSV_COLUMNS) == 13
    assert v.CSV_COLUMNS[0] == "timestamp" and v.CSV_COLUMNS[-1] == "message"


def test_command_line_prints_json_and_exit_code(tmp_path):
    good = write(tmp_path, "ok.json", GOOD_JSON + "\n")
    bad = write(tmp_path, "ko.json", "pas du json\n")
    cwd = Path(__file__).resolve().parent.parent
    ok = subprocess.run([sys.executable, "-m", "validation", str(good)], cwd=cwd, capture_output=True, text=True)
    ko = subprocess.run([sys.executable, "-m", "validation", str(bad)], cwd=cwd, capture_output=True, text=True)
    assert ok.returncode == 0 and json.loads(ok.stdout)["valid"] is True
    assert ko.returncode == 1 and json.loads(ko.stdout)["errors"][0]["line"] == 1
