import normalize


def run(tmp_path, content):
    path = tmp_path / "f.txt"
    path.write_bytes(content)
    written = normalize.normalize_file(str(path))
    return written, path.read_bytes()


def test_bom_is_removed(tmp_path):
    written, data = run(tmp_path, b"\xef\xbb\xbfa,b\n1,2\n")
    assert data == b"a,b\n1,2\n" and written == 2


def test_windows_line_endings_become_unix(tmp_path):
    assert run(tmp_path, b"a\r\nb\r\n")[1] == b"a\nb\n"


def test_blank_lines_are_removed(tmp_path):
    assert run(tmp_path, b"a\n\n  \n\nb\n\n")[1] == b"a\nb\n"


def test_missing_final_newline_is_added(tmp_path):
    assert run(tmp_path, b"a\nb")[1] == b"a\nb\n"


def test_utf8_content_is_kept(tmp_path):
    content = "Paiement accepté à Tunis\n".encode("utf-8")
    assert run(tmp_path, content)[1] == content


def test_normalizing_twice_changes_nothing(tmp_path):
    _written, once = run(tmp_path, b"\xef\xbb\xbfa\r\n\r\nb\r\n")
    assert run(tmp_path, once)[1] == once


def test_no_temporary_file_is_left_behind(tmp_path):
    run(tmp_path, b"a\n")
    assert [p.name for p in tmp_path.iterdir()] == ["f.txt"]
