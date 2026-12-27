"""Store dropped files under DATA_DIR/drops with a size cap and a sanitised name."""

from __future__ import annotations

import contextlib
import re
import uuid
from pathlib import Path

MAX_DROP_BYTES = 10 * 1024 * 1024  # 10 MiB per file
MAX_NAME_CHARS = 100
_BAD = re.compile(r"[^A-Za-z0-9._-]+")
_ID_PREFIX = re.compile(r"^[0-9a-f]{12}-")  # what save_drop() puts before the name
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


def has_usable_name(raw: str | None) -> bool:
    """False when nothing before the extension would survive safe_name()."""
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem = name.rpartition(".")[0] or name
    return re.search(r"[A-Za-z0-9]", stem) is not None


def save_drop(data_dir: Path, filename: str | None, data: bytes, max_bytes: int = MAX_DROP_BYTES) -> dict:
    if not data:
        raise DropError("Empty upload")
    if len(data) > max_bytes:
        raise DropError("File is larger than the " + str(max_bytes) + " byte limit", status=413)
    if not has_usable_name(filename):
        raise DropError("The file name has no English letters or digits to keep. Rename the file and try again.")
    folder = Path(data_dir) / "drops"
    name = safe_name(filename)
    stored = uuid.uuid4().hex[:12] + "-" + name  # unique: never overwrites
    target = folder / stored
    if target.resolve().parent != folder.resolve():
        raise DropError("Unsafe file name")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    except OSError as exc:  # full disk, read-only folder: keep no half-written file
        with contextlib.suppress(OSError):
            target.unlink(missing_ok=True)
        raise DropError("The file could not be written to disk", status=507) from exc
    return {"id": stored, "name": name, "bytes": len(data)}


def list_drops(data_dir: Path) -> list[dict]:
    """Every dropped file, newest first."""
    folder = Path(data_dir) / "drops"
    if not folder.is_dir():
        return []
    files = [
        {
            "id": p.name,
            "name": _ID_PREFIX.sub("", p.name),
            "bytes": p.stat().st_size,
            "dropped_at": p.stat().st_mtime,
        }
        for p in sorted(folder.iterdir())
        if p.is_file() and not p.is_symlink()
    ]
    return sorted(files, key=lambda f: f["dropped_at"], reverse=True)
