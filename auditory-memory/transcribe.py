"""Local speech-to-text with faster-whisper (CTranslate2, CPU, int8).

The model comes from Hugging Face (Systran/faster-whisper-<size>); `auditory-memory
fetch-models` downloads it once into the plugin's data directory.
"""
from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

_MODELS: dict[tuple[str, str], object] = {}


def whisper_root(models_dir: str | Path) -> Path:
    root = Path(models_dir) / "whisper"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _repo_id(name: str) -> str:
    try:
        from faster_whisper.utils import _MODELS as known
    except Exception:
        known = {}
    if "/" in name:
        return name
    return str(known.get(name) or "")


def models_ready(models_dir: str | Path, name: str) -> bool:
    """True when this whisper model has been downloaded into the plugin's data directory."""
    repo = _repo_id(name)
    if not repo:
        return False
    folder = Path(models_dir) / "whisper" / ("models--" + repo.replace("/", "--")) / "snapshots"
    return any(folder.glob("*/model.bin"))


def fetch_model(models_dir: str | Path, name: str, log=print) -> str:
    """Download the faster-whisper model (Hugging Face) into models/whisper/."""
    root = whisper_root(models_dir)
    if models_ready(models_dir, name):
        return f"whisper model {name} already present in {root}"
    if not _repo_id(name):
        raise ValueError(f"unknown faster-whisper model: {name}")
    log(f"Downloading faster-whisper {name} (Hugging Face) ...")
    from faster_whisper import WhisperModel

    WhisperModel(name, device="cpu", compute_type="int8", download_root=str(root))
    if not models_ready(models_dir, name):
        raise RuntimeError(f"the whisper model {name} did not download")
    return f"whisper model ready: {name}"


def get_model(models_dir: str | Path, name: str):
    """Cached WhisperModel for a downloaded model; raises RuntimeError when it is missing."""
    key = (str(Path(whisper_root(models_dir)).resolve()), name)
    model = _MODELS.get(key)
    if model is not None:
        return model
    if not models_ready(models_dir, name):
        raise RuntimeError(
            f"whisper model {name!r} is not downloaded — run: auditory-memory fetch-models"
        )
    from faster_whisper import WhisperModel

    model = WhisperModel(name, device="cpu", compute_type="int8",
                         download_root=str(whisper_root(models_dir)), local_files_only=True)
    _MODELS[key] = model
    return model


def transcribe(models_dir: str | Path, name: str, audio, language: str = "") -> dict:
    """Transcribe 16 kHz mono float32 samples with the downloaded model.

    Returns {language, language_probability, segments: [{start, end, text}]} with silence
    dropped by Silero VAD and the usual whisper no-speech hallucination filter applied.
    """
    model = get_model(models_dir, name)
    segments, info = model.transcribe(
        audio,
        language=language or None,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        beam_size=5,
        condition_on_previous_text=False,
        no_speech_threshold=0.6,
        log_prob_threshold=-1.0,
    )
    out: list[dict] = []
    for seg in segments:
        text = " ".join(str(seg.text or "").split())
        if not text:
            continue
        if float(seg.no_speech_prob) > 0.6 and float(seg.avg_logprob) < -1.0:
            continue
        out.append({
            "start": round(float(seg.start), 2),
            "end": round(float(seg.end), 2),
            "text": text,
        })
    return {
        "language": str(getattr(info, "language", "") or ""),
        "language_probability": round(float(getattr(info, "language_probability", 0.0) or 0.0), 3),
        "segments": out,
    }
