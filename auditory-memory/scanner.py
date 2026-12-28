"""Scan configured directories for new audio files and remember them; drain hook-queued paths."""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path

from . import core, library, runtime

logger = logging.getLogger(__name__)
MAX_FILES_PER_TICK = 50


def _inside_root(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _iter_candidates(directory: Path, recursive: bool, skip_tts: bool = False) -> list[Path]:
    if not directory.is_dir():
        return []
    try:
        root = directory.resolve()
    except OSError:
        return []
    walker = directory.rglob("*") if recursive else directory.iterdir()
    out = []
    for path in walker:
        try:
            if not path.is_file():
                continue
            resolved = path.resolve()
            if not _inside_root(resolved, root):
                continue  # a link that leaves the scanned root is not scanned
            name = path.name
            if name.startswith("."):
                continue
            if skip_tts and name.startswith("voice_"):
                continue  # the gateway's own text-to-speech replies, not something heard
            if path.suffix.lower() not in library.AUDIO_SUFFIXES:
                continue
            out.append(resolved)
        except OSError:
            continue
    return out


def _cache_audio_dir(services) -> Path | None:
    try:
        return (Path(services.profile_home) / "cache" / "audio").resolve()  # type: ignore[attr-defined]
    except Exception:
        return None


def scan_once(services, limit: int = MAX_FILES_PER_TICK) -> int:
    """Remember new audio files under the capture dirs. Returns how many were added."""
    settings = runtime.settings_of(services)
    dirs = runtime.capture_dirs(services)
    if not dirs:
        return 0
    cache_audio = _cache_audio_dir(services)
    conn = runtime.db(services)
    added = 0
    try:
        for raw in dirs:
            if added >= limit:
                break
            directory = Path(os.path.expanduser(raw))
            skip_tts = False
            try:
                skip_tts = cache_audio is not None and directory.resolve() == cache_audio
            except OSError:
                pass
            for path in sorted(_iter_candidates(directory, settings.scan_recursive, skip_tts)):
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
                handled = False
                try:
                    record = core.remember_recording(services, key, source="scan")
                    handled = True  # stored, or a duplicate of a recording already in the library
                    if not record.get("duplicate"):
                        added += 1
                except ValueError as exc:
                    handled = True  # not audio / not permitted: never retry this file
                    logger.debug("auditory-memory: skipping %s: %s", key, exc)
                except Exception as exc:  # transient (DB busy, …): retry on a later tick
                    logger.debug("auditory-memory: will retry %s: %s", key, exc)
                if handled:
                    conn.execute(
                        "INSERT INTO scanned(path, mtime_ns, size) VALUES (?, ?, ?)"
                        " ON CONFLICT(path) DO UPDATE SET mtime_ns=excluded.mtime_ns, size=excluded.size",
                        (key, int(stat.st_mtime_ns), int(stat.st_size)),
                    )
                    conn.commit()
    finally:
        conn.close()
    return added


def enqueue_path(services, path: str, source: str = "seen") -> None:
    """Queue a local audio path (from a hook) for the worker — cheap, no file or model work here."""
    conn = runtime.db(services)
    try:
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO pending_paths(path, source, added_at) VALUES (?, ?, ?)",
                (str(path), source, time.time()),
            )
    finally:
        conn.close()


def drain_pending_paths(services, limit: int = 5) -> int:
    """Remember queued paths (up to `limit`). A permanent failure drops the row; a transient one
    leaves it for the next pass."""
    conn = runtime.db(services)
    done = 0
    try:
        rows = conn.execute(
            "SELECT path, source FROM pending_paths ORDER BY added_at LIMIT ?", (limit,)
        ).fetchall()
        for row in rows:
            path, source = row["path"], row["source"]
            drop = False
            try:
                core.remember_recording(services, path, source=source or "seen")
                done += 1
                drop = True
            except ValueError as exc:  # missing / not audio / denied: never retry
                drop = True
                logger.debug("auditory-memory: dropping queued %s: %s", path, exc)
            except Exception as exc:  # e.g. DB busy: try again next pass
                logger.debug("auditory-memory: queued %s will retry: %s", path, exc)
            if drop:
                conn.execute("DELETE FROM pending_paths WHERE path=?", (path,))
                conn.commit()
    finally:
        conn.close()
    return done
