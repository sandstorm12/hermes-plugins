"""Audio files: hashing, container probe, copies into the library, 16 kHz decode."""
from __future__ import annotations

import hashlib
import shutil
from datetime import datetime
from pathlib import Path

AUDIO_SUFFIXES = {
    ".wav", ".mp3", ".m4a", ".m4b", ".ogg", ".oga", ".opus", ".flac",
    ".aac", ".wma", ".aif", ".aiff", ".amr", ".webm",
}

_CONTAINER_EXT = (
    ("mp4", ".m4a"),
    ("mov", ".m4a"),
    ("ogg", ".ogg"),
    ("matroska", ".webm"),
    ("webm", ".webm"),
    ("mp3", ".mp3"),
    ("wav", ".wav"),
    ("flac", ".flac"),
    ("aac", ".aac"),
    ("asf", ".wma"),
    ("aiff", ".aiff"),
    ("amr", ".amr"),
)


def sha256_file(path: str | Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _parse_stamp(text: object) -> float | None:
    """A container creation_time string as epoch seconds (ISO 8601 or 'YYYY-MM-DD HH:MM:SS')."""
    if not text:
        return None
    value = str(text).strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(value[:19], fmt).timestamp()
        except ValueError:
            continue
    return None


class NotAudio(ValueError):
    """The file is not audio that PyAV can open."""


def inspect(path: str | Path) -> dict:
    """Validate and describe an audio file: duration (s), sample rate, channels, recorded time.

    Raises NotAudio (a ValueError) when the file is not audio PyAV can open.
    """
    try:
        import av
    except Exception as exc:  # the plugin's python dependencies install PyAV with faster-whisper
        raise ValueError(f"audio support is not installed: {exc}") from exc
    try:
        with av.open(str(path)) as container:
            streams = list(container.streams.audio)
            if not streams:
                raise NotAudio(f"not an audio file: {path} (no audio stream)")
            stream = streams[0]
            duration = 0.0
            if container.duration:
                duration = float(container.duration) / 1_000_000.0
            elif stream.duration and stream.time_base:
                duration = float(stream.duration * stream.time_base)
            sample_rate = int(stream.codec_context.sample_rate or 0)
            channels = int(stream.codec_context.channels or 0)
            fmt = (container.format.name or "").lower() if container.format else ""
            created = None
            for meta in (container.metadata, stream.metadata):
                for key in ("creation_time", "date", "DATE", "year"):
                    if meta and meta.get(key):
                        created = _parse_stamp(meta.get(key))
                        if created:
                            break
                if created:
                    break
    except NotAudio:
        raise
    except Exception as exc:  # PyAV raises several error types (InvalidDataError, OSError, …) for non-media files
        raise NotAudio(f"not an audio file: {path} ({exc})") from exc
    suffix = Path(path).suffix.lower()
    if suffix not in AUDIO_SUFFIXES:
        suffix = ".bin"
        for key, ext in _CONTAINER_EXT:
            if key in fmt:
                suffix = ext
                break
    if sample_rate <= 0 or duration <= 0:
        raise NotAudio(f"not an audio file with playable sound: {path}")
    return {
        "duration": round(duration, 3),
        "sample_rate": sample_rate,
        "channels": channels,
        "recorded_at": created,
        "ext": suffix,
    }


def copy_into(data_dir: str | Path, source: str | Path, sha: str, ext: str) -> str:
    """Copy the original into library/<sha16><ext>; returns the path relative to data_dir."""
    rel = f"library/{sha[:16]}{ext}"
    dst = Path(data_dir) / rel
    if not dst.exists():
        shutil.copyfile(source, dst)
    return rel


def decode_16k(path: str | Path) -> "object":
    """The recording as a mono 16 kHz float32 numpy array (PyAV decode, no ffmpeg binary needed)."""
    import numpy as np
    from faster_whisper import decode_audio

    try:
        audio = decode_audio(str(path), sampling_rate=16000)
    except Exception as exc:
        raise ValueError(f"could not decode audio: {exc}") from exc
    return np.ascontiguousarray(np.asarray(audio, dtype=np.float32).reshape(-1))
