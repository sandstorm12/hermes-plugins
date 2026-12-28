"""Sound events on CPU: sherpa-onnx AudioSet tagging (zipformer-small, int8).

Labels every recording with AudioSet events (speech, music, laughter, bell, water, footsteps,
…) and keeps the ones above the configured probability.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tarfile
import tempfile
import urllib.request
from pathlib import Path

logger = logging.getLogger(__name__)

TAGGER_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/audio-tagging-models/"
    "sherpa-onnx-zipformer-small-audio-tagging-2024-04-15.tar.bz2"
)
TAGGER_SHA256 = "07e2fafcdcbc461f2816188d9b0bbafced12584030cf67d5652e549ef256a2c6"
TAGGER_MODEL = "model.int8.onnx"
TAGGER_LABELS = "class_labels_indices.csv"
MODEL_NAME = "zipformer-small-audioset"

_TAGGERS: dict[str, object] = {}


def tagger_path(models_dir: str | Path) -> Path:
    return Path(models_dir) / "sound" / TAGGER_MODEL


def labels_path(models_dir: str | Path) -> Path:
    return Path(models_dir) / "sound" / TAGGER_LABELS


def models_ready(models_dir: str | Path) -> bool:
    return tagger_path(models_dir).is_file() and labels_path(models_dir).is_file()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch_models(models_dir: str | Path, log=print) -> str:
    """Download the AudioSet tagging model (tar.bz2, sha256-verified; keeps the int8 model + labels)."""
    models_dir = Path(models_dir)
    dest_dir = models_dir / "sound"
    if models_ready(models_dir):
        return f"sound tagging model already present in {dest_dir}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="auditory-memory-") as tmp:
        archive = Path(tmp) / "audio-tagging.tar.bz2"
        log(f"Downloading {TAGGER_URL} ...")
        with urllib.request.urlopen(TAGGER_URL, timeout=180) as src, open(archive, "wb") as dst:
            while True:
                block = src.read(1 << 20)
                if not block:
                    break
                dst.write(block)
        got = _sha256(archive)
        if got != TAGGER_SHA256:
            raise ValueError(f"audio tagging model: sha256 mismatch (got {got})")
        wanted = {TAGGER_MODEL: tagger_path(models_dir), TAGGER_LABELS: labels_path(models_dir)}
        found: set[str] = set()
        with tarfile.open(archive, "r:bz2") as tf:
            for name in tf.getnames():
                base = name.rsplit("/", 1)[-1]
                if base in wanted and base not in found:
                    src = tf.extractfile(name)
                    if src is None:
                        continue
                    with open(wanted[base], "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    found.add(base)
        missing = [b for b in wanted if b not in found]
        if missing:
            raise ValueError(f"audio tagging archive is missing: {', '.join(missing)}")
    return f"sound tagging model ready in {dest_dir}"


def _threads() -> int:
    try:
        return max(1, min(4, os.cpu_count() or 2))
    except Exception:
        return 2


def get_tagger(models_dir: str | Path):
    key = str(Path(models_dir).resolve())
    tagger = _TAGGERS.get(key)
    if tagger is not None:
        return tagger
    import sherpa_onnx

    cfg = sherpa_onnx.AudioTaggingConfig(
        model=sherpa_onnx.AudioTaggingModelConfig(
            zipformer=sherpa_onnx.OfflineZipformerAudioTaggingModelConfig(
                model=str(tagger_path(models_dir))
            ),
            num_threads=_threads(),
            provider="cpu",
        ),
        labels=str(labels_path(models_dir)),
        top_k=8,
    )
    if not cfg.validate():
        raise RuntimeError("sound tagging model files are missing or unusable")
    tagger = sherpa_onnx.AudioTagging(cfg)
    _TAGGERS[key] = tagger
    return tagger


def tag_samples(models_dir: str | Path, samples, top_k: int = 6, min_prob: float = 0.3) -> list[dict]:
    """Top AudioSet events for 16 kHz mono float32 samples: [{label, prob}] above min_prob."""
    tagger = get_tagger(models_dir)
    stream = tagger.create_stream()
    stream.accept_waveform(sample_rate=16000, waveform=samples)
    result = tagger.compute(stream)
    out: list[dict] = []
    for event in result:
        label = str(getattr(event, "name", "") or "").strip()
        try:
            prob = float(getattr(event, "prob", 0.0))
        except (TypeError, ValueError):
            prob = 0.0
        if not label or prob < min_prob:
            continue
        out.append({"label": label, "prob": round(prob, 3)})
        if len(out) >= top_k:
            break
    return out
