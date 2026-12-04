import os

import pytest

import staging
from app import create_app

UPLOAD_ID = "UP-20261204-120000-abcd"
HEADER = "timestamp,level,service,status_code,response_time_ms,city,payment_method,user_id,order_id,amount_tnd,ip,upload_id,message"
CSV_ROW = "2026-12-04T10:00:00Z,INFO,catalog,200,42,Tunis,-,U1001,-,0.0,41.226.10.5,UP-1,Consultation du catalogue"
TXT_LINE = (
    '2026-12-04T10:00:00Z [INFO] catalog status=200 time=42ms city=Tunis method=- user=U1001 '
    'order=- amount=0.0 ip=41.226.10.5 upload=UP-1 msg="Consultation du catalogue"'
)


def healthy_checks():
    return {name: (lambda: None) for name in ("mongodb", "redis", "elasticsearch")}


def stage(root, filename, content, upload_id=UPLOAD_ID):
    directory = root / upload_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / filename).write_text(content, encoding="utf-8")
    return directory / filename


@pytest.fixture
def root(tmp_path):
    return tmp_path / "staging"


@pytest.fixture
def client(root):
    root.mkdir()
    return create_app(checks=healthy_checks(), config={"STAGING_DIR": str(root)}).test_client()


# --- Route -------------------------------------------------------------------

def test_preview_of_a_staged_csv(client, root):
    stage(root, "logs.csv", f"{HEADER}\n{CSV_ROW}\n")
    response = client.get(f"/upload/{UPLOAD_ID}/preview")
    data = response.get_json()
    assert response.status_code == 200
    assert data["upload_id"] == UPLOAD_ID
    assert data["filename"] == "logs.csv"
    assert data["file_type"] == "csv"
    assert data["rows_shown"] == 1
    assert data["rows"][0]["values"]["city"] == "Tunis"


def test_preview_of_a_staged_json(client, root):
    stage(root, "logs.json", '{"level": "INFO", "service": "catalog"}\n')
    data = client.get(f"/upload/{UPLOAD_ID}/preview").get_json()
    assert data["file_type"] == "json"
    assert data["columns"] == ["level", "service"]


def test_preview_of_a_staged_txt(client, root):
    stage(root, "logs.txt", TXT_LINE + "\n")
    data = client.get(f"/upload/{UPLOAD_ID}/preview").get_json()
    assert data["file_type"] == "txt"
    assert data["rows"][0]["values"]["service"] == "catalog"


def test_preview_does_not_move_or_change_the_file(client, root):
    path = stage(root, "logs.csv", f"{HEADER}\n{CSV_ROW}\n")
    before = path.read_bytes()
    client.get(f"/upload/{UPLOAD_ID}/preview")
    assert path.exists() and path.read_bytes() == before


def test_unknown_upload_returns_404_with_clear_message(client):
    response = client.get(f"/upload/{UPLOAD_ID}/preview")
    assert response.status_code == 404
    assert "introuvable" in response.get_json()["error"]


def test_invalid_upload_id_returns_404(client):
    assert client.get("/upload/abc/preview").status_code == 404
    assert client.get("/upload/..%2F..%2Fetc/preview").status_code == 404


def test_unsupported_file_in_staging_returns_404(client, root):
    stage(root, "virus.exe", "abc")
    assert client.get(f"/upload/{UPLOAD_ID}/preview").status_code == 404


def test_error_message_does_not_leak_paths(client, root):
    text = client.get(f"/upload/{UPLOAD_ID}/preview").get_data(as_text=True)
    assert str(root) not in text


# --- Dossier de transit --------------------------------------------------------

def test_upload_id_format():
    assert staging.is_valid_upload_id("UP-20261204-120000-abcd")
    assert not staging.is_valid_upload_id("UP-20261204-120000-ABCD")
    assert not staging.is_valid_upload_id("../UP-20261204-120000-abcd")
    assert not staging.is_valid_upload_id("UP-20261204-120000-abcd/../x")
    assert not staging.is_valid_upload_id("")
    assert not staging.is_valid_upload_id(None)


def test_generated_upload_ids_are_accepted():
    import uploads_store

    assert all(staging.is_valid_upload_id(uploads_store.new_upload_id()) for _ in range(20))


def test_find_staged_file_returns_path_and_name(root):
    root.mkdir()
    path = stage(root, "logs.csv", "x")
    assert staging.find_staged_file(str(root), UPLOAD_ID) == (str(path), "logs.csv")


def test_find_staged_file_rejects_empty_or_ambiguous_directories(root):
    root.mkdir()
    (root / UPLOAD_ID).mkdir()
    assert staging.find_staged_file(str(root), UPLOAD_ID) is None
    stage(root, "a.csv", "x")
    stage(root, "b.csv", "y")
    assert staging.find_staged_file(str(root), UPLOAD_ID) is None


def test_find_staged_file_rejects_symbolic_links(root, tmp_path):
    root.mkdir()
    secret = tmp_path / "secret.csv"
    secret.write_text("secret")
    directory = root / UPLOAD_ID
    directory.mkdir()
    os.symlink(secret, directory / "logs.csv")
    assert staging.find_staged_file(str(root), UPLOAD_ID) is None


def test_find_staged_file_rejects_a_linked_directory(root, tmp_path):
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "logs.csv").write_text("x")
    os.symlink(outside, root / UPLOAD_ID)
    assert staging.find_staged_file(str(root), UPLOAD_ID) is None
