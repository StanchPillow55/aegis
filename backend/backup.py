"""Local SQLite backup / restore for offline durability (optional polish)."""

from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable


BACKUP_GLOBS = (
    "aegis_*.sqlite3",
    "*.sqlite3",
    "geo.json",
    "geo_consent.json",
)
# Google tokens stay on this machine; sign in again after a restore.
NEVER_BACKED_UP = {"aegis_oauth.sqlite3"}
_RESTORABLE = re.compile(r"(aegis_[a-z_]+\.sqlite3|geo(_consent)?\.json)")


def _iter_backup_files(data_dir: Path) -> Iterable[Path]:
    seen: set[Path] = set()
    for pattern in BACKUP_GLOBS:
        for path in sorted(data_dir.glob(pattern)):
            if not path.is_file():
                continue
            if path in seen or path.name in NEVER_BACKED_UP:
                continue
            seen.add(path)
            yield path


def build_backup_zip(data_dir: Path | str) -> tuple[bytes, dict]:
    """Zip local SQLite + small preference files under data_dir."""
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    files: list[str] = []
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in _iter_backup_files(root):
            arc = path.name
            zf.write(path, arcname=arc)
            files.append(arc)
        meta = (
            f"created_at={datetime.now(timezone.utc).isoformat()}\n"
            f"files={len(files)}\n"
            "note=Local-only backup; restore on the same host.\n"
        )
        zf.writestr("BACKUP_META.txt", meta)
    return buf.getvalue(), {
        "files": files,
        "count": len(files),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


def restore_backup_zip(data_dir: Path | str, data: bytes) -> dict:
    """Restore sqlite/json members from a backup zip into data_dir (overwrite)."""
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    if not data:
        raise ValueError("Empty backup")
    members: dict[str, bytes] = {}
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError("Not a ZIP file") from exc
    with archive as zf:
        for info in zf.infolist():
            name = info.filename
            if name.endswith("/") or name == "BACKUP_META.txt":
                continue
            base = Path(name).name
            if not _RESTORABLE.fullmatch(base) or base in NEVER_BACKED_UP:
                continue
            content = zf.read(info)
            if base.endswith(".sqlite3") and not content.startswith(b"SQLite format 3\0"):
                raise ValueError(f"{base} is not a SQLite database; nothing was restored")
            members[base] = content
    if not members:
        raise ValueError("No Aegis databases found in backup")
    for base, content in members.items():
        (root / base).write_bytes(content)
    return {"restored": list(members), "count": len(members)}
