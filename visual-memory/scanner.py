"""Scan configured directories for new images and remember them."""
from __future__ import annotations

import logging
import os
from pathlib import Path

from . import core, library, runtime

logger = logging.getLogger(__name__)
MAX_FILES_PER_TICK = 100


def _iter_candidates(directory: Path, recursive: bool) -> list[Path]:
    if not directory.is_dir():
        return []
    if recursive:
        walker = directory.rglob("*")
    else:
        walker = directory.iterdir()
    out = []
    for path in walker:
        try:
            if not path.is_file():
                continue
            name = path.name
            if name.startswith(".") or name.endswith(".thumb.jpg") or name.endswith(".thumb.png"):
                continue
            if path.suffix.lower() not in library.IMAGE_SUFFIXES:
                continue
            out.append(path)
        except OSError:
            continue
    return out


def scan_once(services, limit: int = MAX_FILES_PER_TICK) -> int:
    """Remember new image files under the `scan_dirs` setting. Returns how many were added."""
    settings = runtime.settings_of(services)
    dirs = settings.scan_dirs
    if not dirs:
        return 0
    conn = runtime.db(services)
    added = 0
    try:
        for raw in dirs:
            if added >= limit:
                break
            directory = Path(os.path.expanduser(raw))
            for path in sorted(_iter_candidates(directory, settings.scan_recursive)):
                if added >= limit:
                    break
                try:
                    stat = path.stat()
                except OSError:
                    continue
                key = str(path)
                row = conn.execute("SELECT mtime_ns, size FROM scanned WHERE path=?", (key,)).fetchone()
                if row is not None and int(row["mtime_ns"]) == int(stat.st_mtime_ns) and int(row["size"]) == stat.st_size:
                    continue
                try:
                    record = core.remember_image(services, str(path), source="scan")
                    if not record.get("duplicate"):
                        added += 1
                except Exception as exc:
                    logger.debug("visual-memory: skipped %s: %s", key, exc)
                finally:
                    conn.execute(
                        "INSERT INTO scanned(path, mtime_ns, size) VALUES (?, ?, ?)"
                        " ON CONFLICT(path) DO UPDATE SET mtime_ns=excluded.mtime_ns, size=excluded.size",
                        (key, int(stat.st_mtime_ns), int(stat.st_size)),
                    )
                    conn.commit()
    finally:
        conn.close()
    return added
