"""Generic file drop: size cap, safe names, no overwrite."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.config import get_settings
from backend.drop import MAX_DROP_BYTES, safe_name, save_drop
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
