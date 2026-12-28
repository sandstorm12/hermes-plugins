"""Per-profile paths and settings for auditory memory."""
from __future__ import annotations

import contextvars
import sqlite3
import threading
from pathlib import Path

from . import store

_TURN_CONTEXTS: dict[str, contextvars.Context] = {}
_CONTEXT_LOCK = threading.Lock()


def home_key(services: object) -> str:
    """A stable key for one profile's data directory (the same for tools, hooks and the worker)."""
    return str(Path(services.data_dir))  # type: ignore[attr-defined]


def set_turn_context(home: str, ctx: contextvars.Context | None) -> None:
    """Keep a copy of one profile's latest turn contextvars (its secret scope lives there)."""
    with _CONTEXT_LOCK:
        if ctx is None:
            _TURN_CONTEXTS.pop(home, None)
        else:
            _TURN_CONTEXTS[home] = ctx


def has_turn_context(home: str) -> bool:
    with _CONTEXT_LOCK:
        return home in _TURN_CONTEXTS


def run_in_turn_context(home: str, fn, *args, **kwargs):
    """Run a blocking call (e.g. services.llm.structured) under a fresh copy of that profile's
    turn context, so its secret scope travels with it. A Context cannot be entered twice at once,
    hence a copy per call; None when no turn has run for this profile yet."""
    with _CONTEXT_LOCK:
        ctx = _TURN_CONTEXTS.get(home)
    if ctx is None:
        return None
    return ctx.copy().run(fn, *args, **kwargs)


DEFAULTS: dict[str, object] = {
    "scan_dirs": [],
    "scan_recursive": True,
    "transcribe": True,
    "whisper_model": "base",
    "whisper_language": "",
    "speaker_recognition": True,
    "speaker_threshold": 0.5,
    "match_threshold": 0.3,
    "store_unknown_speakers": True,
    "sound_tags": True,
    "sound_min_prob": 0.3,
    "auto_tag": True,
    "tag_max_per_min": 2.0,
    "embeddings": False,
    "embed_url": "http://127.0.0.1:11434/v1/embeddings",
    "embed_model": "bge-m3",
    "embed_min_score": 0.35,
}


def capture_dirs(services: object) -> list[str]:
    """Directories the scanner reads: the scan_dirs setting plus the profile's own inbound audio
    cache (Telegram voice notes and other audio attachments land in cache/audio)."""
    out: list[str] = []
    try:
        out.extend(settings_of(services).scan_dirs)
    except Exception:
        pass
    try:
        home = Path(services.profile_home)  # type: ignore[attr-defined]
        out.append(str(home / "cache" / "audio"))
    except Exception:
        pass
    seen: set[str] = set()
    unique = []
    for d in out:
        if d and d not in seen:
            seen.add(d)
            unique.append(d)
    return unique


class Settings:
    """Typed reads of `plugins.entries.auditory-memory.settings` (with defaults)."""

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
    def transcribe(self) -> bool:
        return bool(self._get("transcribe"))

    @property
    def whisper_model(self) -> str:
        return str(self._get("whisper_model") or "base").strip() or "base"

    @property
    def whisper_language(self) -> str:
        return str(self._get("whisper_language") or "").strip()

    @property
    def speaker_recognition(self) -> bool:
        return bool(self._get("speaker_recognition"))

    @property
    def speaker_threshold(self) -> float:
        try:
            return float(self._get("speaker_threshold"))
        except (TypeError, ValueError):
            return 0.5

    @property
    def match_threshold(self) -> float:
        try:
            return float(self._get("match_threshold"))
        except (TypeError, ValueError):
            return 0.3

    @property
    def store_unknown_speakers(self) -> bool:
        return bool(self._get("store_unknown_speakers"))

    @property
    def sound_tags(self) -> bool:
        return bool(self._get("sound_tags"))

    @property
    def sound_min_prob(self) -> float:
        try:
            return max(0.0, min(1.0, float(self._get("sound_min_prob"))))
        except (TypeError, ValueError):
            return 0.3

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
    def embeddings(self) -> bool:
        return bool(self._get("embeddings"))

    @property
    def embed_url(self) -> str:
        value = str(self._get("embed_url") or "").strip()
        return value or "http://127.0.0.1:11434/v1/embeddings"

    @property
    def embed_model(self) -> str:
        return str(self._get("embed_model") or "bge-m3").strip() or "bge-m3"

    @property
    def embed_min_score(self) -> float:
        try:
            return float(self._get("embed_min_score"))
        except (TypeError, ValueError):
            return 0.35


def settings_of(services: object) -> Settings:
    return Settings(services.settings)  # type: ignore[attr-defined]


def data_dir(services: object) -> Path:
    """The plugin's profile-local data directory; creates its subdirectories."""
    root = Path(services.data_dir)  # type: ignore[attr-defined]
    for sub in ("library", "models"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def db(services: object) -> sqlite3.Connection:
    return store.connect(data_dir(services) / "auditory.db")


def abs_path(services: object, rel: str) -> Path:
    return Path(services.data_dir) / rel  # type: ignore[attr-defined]
