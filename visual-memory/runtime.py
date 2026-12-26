"""Per-profile paths and settings for visual memory."""
from __future__ import annotations

import contextvars
import sqlite3
import threading
from pathlib import Path

from . import store

_TURN_CONTEXT: contextvars.Context | None = None
_CONTEXT_LOCK = threading.Lock()


def set_turn_context(ctx: contextvars.Context | None) -> None:
    """Keep a copy of the turn's contextvars (the profile secret scope lives there) for the worker."""
    global _TURN_CONTEXT
    with _CONTEXT_LOCK:
        _TURN_CONTEXT = ctx


def get_turn_context() -> contextvars.Context | None:
    with _CONTEXT_LOCK:
        return _TURN_CONTEXT

DEFAULTS: dict[str, object] = {
    "scan_dirs": [],
    "scan_recursive": True,
    "face_recognition": True,
    "face_threshold": 0.45,
    "store_unknown_faces": True,
    "auto_tag": True,
    "tag_max_per_min": 2.0,
    "tag_image_max_px": 768,
    "geo": True,
}


class Settings:
    """Typed reads of `plugins.entries.visual-memory.settings` (with defaults)."""

    def __init__(self, raw: object) -> None:
        self._raw = raw

    def _get(self, key: str) -> object:
        value = self._raw.get(key, DEFAULTS[key])  # type: ignore[union-attr]
        return DEFAULTS[key] if value is None else value

    @property
    def scan_dirs(self) -> list[str]:
        value = self._get("scan_dirs")
        if isinstance(value, (list, tuple)):
            return [str(v) for v in value if str(v).strip()]
        if isinstance(value, str) and value.strip():
            return [value]
        return []

    @property
    def scan_recursive(self) -> bool:
        return bool(self._get("scan_recursive"))

    @property
    def face_recognition(self) -> bool:
        return bool(self._get("face_recognition"))

    @property
    def face_threshold(self) -> float:
        try:
            return float(self._get("face_threshold"))
        except (TypeError, ValueError):
            return 0.45

    @property
    def store_unknown_faces(self) -> bool:
        return bool(self._get("store_unknown_faces"))

    @property
    def auto_tag(self) -> bool:
        return bool(self._get("auto_tag"))

    @property
    def tag_max_per_min(self) -> float:
        try:
            return max(0.1, float(self._get("tag_max_per_min")))
        except (TypeError, ValueError):
            return 2.0

    @property
    def tag_image_max_px(self) -> int:
        try:
            return max(64, int(self._get("tag_image_max_px")))
        except (TypeError, ValueError):
            return 768

    @property
    def geo(self) -> bool:
        return bool(self._get("geo"))


def settings_of(services: object) -> Settings:
    return Settings(services.settings)  # type: ignore[attr-defined]


def data_dir(services: object) -> Path:
    """The plugin's profile-local data directory; creates its subdirectories."""
    root = Path(services.data_dir)  # type: ignore[attr-defined]
    for sub in ("library", "thumbs", "models"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def db(services: object) -> sqlite3.Connection:
    return store.connect(data_dir(services) / "visual.db")


def abs_path(services: object, rel: str) -> Path:
    return Path(services.data_dir) / rel  # type: ignore[attr-defined]
