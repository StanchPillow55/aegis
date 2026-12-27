"""Generic file drop: size cap, safe names, no overwrite."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi.testclient import TestClient

from backend.config import get_settings
from backend.drop import MAX_DROP_BYTES, list_drops, safe_name, save_drop
from backend.main import app

client = TestClient(app)


def test_safe_name_strips_paths_and_odd_chars():
    assert safe_name("../../etc/passwd") == "passwd"
    assert safe_name("C:\\x\\y\\a b?.txt") == "a_b_.txt"
    assert safe_name("..") == "file"
    assert safe_name(None) == "file"
    assert safe_name("nul.txt") == "_nul.txt"
    assert len(safe_name("a" * 500 + ".pdf")) <= 100


def test_save_stays_inside_drops_and_never_overwrites(tmp_path):
    a = save_drop(tmp_path, "../../evil.sh", b"x")
    b = save_drop(tmp_path, "../../evil.sh", b"y")
    assert a["id"] != b["id"]
    assert (tmp_path / "drops" / a["id"]).read_bytes() == b"x"
    assert not (tmp_path.parent / "evil.sh").exists()


def test_api_accepts_any_type_and_lists():
    r = client.post("/api/drop", files={"file": ("../notes.bin", b"\x00\x01", "application/x-foo")})
    assert r.status_code == 200 and r.json()["name"] == "notes.bin"
    stored = Path(get_settings().data_dir) / "drops" / r.json()["id"]
    assert stored.read_bytes() == b"\x00\x01"
    ids = [f["id"] for f in client.get("/api/drop").json()["files"]]
    assert r.json()["id"] in ids


def test_api_rejects_empty_and_oversize():
    assert client.post("/api/drop", files={"file": ("a.txt", b"")}).status_code == 400
    big = b"0" * (MAX_DROP_BYTES + 1)
    assert client.post("/api/drop", files={"file": ("a.txt", big)}).status_code == 413


def test_a_name_with_nothing_to_keep_is_refused():
    for name in ("???.txt", "..", "写真.jpg", "---"):
        r = client.post("/api/drop", files={"file": (name, b"x")})
        assert r.status_code == 400 and "Rename the file" in r.json()["detail"], name
    for name, kept in ((".gitignore", "gitignore"), ("a b?.txt", "a_b_.txt"), ("7.写真", "7")):
        r = client.post("/api/drop", files={"file": (name, b"x")})
        assert r.status_code == 200 and r.json()["name"] == kept, name


def test_list_shows_the_plain_name_and_the_newest_first(tmp_path):
    old = save_drop(tmp_path, "old.txt", b"1")
    new = save_drop(tmp_path, "new.txt", b"22")
    os.utime(tmp_path / "drops" / old["id"], (1000, 1000))
    os.utime(tmp_path / "drops" / new["id"], (2000, 2000))
    (tmp_path / "drops" / "by-hand.txt").write_bytes(b"333")
    os.utime(tmp_path / "drops" / "by-hand.txt", (1500, 1500))
    assert [(f["name"], f["bytes"], f["dropped_at"]) for f in list_drops(tmp_path)] == [
        ("new.txt", 2, 2000),
        ("by-hand.txt", 3, 1500),
        ("old.txt", 1, 1000),
    ]


def test_page_has_the_file_drop():
    html = client.get("/").text
    for part in ("drop-file", "drop-btn", "drop-hint", "drop-list", "drop-limit"):
        assert f'id="{part}"' in html
    js = client.get("/static/app.js").text
    assert 'fetch("/api/drop"' in js and "refreshDrops();" in js


def test_a_failed_write_leaves_nothing_behind(monkeypatch):
    def half(path, data):
        with open(path, "wb") as out:
            out.write(data[:3])
        raise OSError(28, "No space left on device")

    before = client.get("/api/drop").json()["files"]
    monkeypatch.setattr(Path, "write_bytes", half)
    r = client.post("/api/drop", files={"file": ("a.txt", b"made up")})
    assert r.status_code == 507 and "could not be written" in r.json()["detail"]
    assert client.get("/api/drop").json()["files"] == before
