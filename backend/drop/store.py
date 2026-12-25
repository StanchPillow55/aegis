"""Store dropped files under DATA_DIR/drops with a size cap and a sanitised name."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

MAX_DROP_BYTES = 10 * 1024 * 1024  # 10 MiB per file
MAX_NAME_CHARS = 100
_BAD = re.compile(r"[^A-Za-z0-9._-]+")
_RESERVED = frozenset(
    ["con", "prn", "aux", "nul"]
    + ["com" + str(i) for i in range(1, 10)]
    + ["lpt" + str(i) for i in range(1, 10)]
)


class DropError(ValueError):
    """Raised when a drop is refused; `status` is the suggested HTTP status."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def safe_name(raw: str | None) -> str:
    """Reduce a client file name to a harmless base name (never a path)."""
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = _BAD.sub("_", name).strip("._ ")
    if not name:
        return "file"
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    if stem.lower() in _RESERVED:
        stem = "_" + stem
    ext = ext[:16]
    stem = stem[: MAX_NAME_CHARS - len(ext) - 1] or "file"
    return stem + "." + ext if ext else stem


def save_drop(data_dir: Path, filename: str | None, data: bytes, max_bytes: int = MAX_DROP_BYTES) -> dict:
    if not data:
        raise DropError("Empty upload")
    if len(data) > max_bytes:
        raise DropError("File is larger than the " + str(max_bytes) + " byte limit", status=413)
    folder = Path(data_dir) / "drops"
    folder.mkdir(parents=True, exist_ok=True)
    name = safe_name(filename)
    stored = uuid.uuid4().hex[:12] + "-" + name  # unique: never overwrites
    target = folder / stored
    if target.resolve().parent != folder.resolve():
        raise DropError("Unsafe file name")
    target.write_bytes(data)
    return {"id": stored, "name": name, "bytes": len(data)}


def list_drops(data_dir: Path) -> list[dict]:
    folder = Path(data_dir) / "drops"
    if not folder.is_dir():
        return []
    return [
        {"id": p.name, "bytes": p.stat().st_size}
        for p in sorted(folder.iterdir())
        if p.is_file() and not p.is_symlink()
    ]
