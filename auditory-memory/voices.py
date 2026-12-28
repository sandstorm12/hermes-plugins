"""Speaker recognition on CPU: sherpa-onnx (pyannote segmentation + 3D-Speaker CAM++ embeddings).

Diarization splits a recording into speaker turns; each cluster then gets one voice embedding
and clusters that sound like the same voice are merged (cosine >= the speaker threshold).
Embeddings are matched to people by cosine similarity, like faces in visual memory.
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

MODEL_NAME = "3dspeaker-campplus-en-voxceleb"
SPEAKER_FILE = "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
SPEAKER_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/" + SPEAKER_FILE
)
SPEAKER_SHA256 = "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5"
SEGMENTATION_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/"
    "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
)
SEGMENTATION_SHA256 = "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488"
SEGMENTATION_MEMBER = "model.onnx"
SEGMENTATION_FILE = "segmentation.onnx"
_CLUSTER_THRESHOLD = 0.5   # sherpa FastClustering threshold (before the centroid merge)
_MIN_TURN_S = 0.3
_SR = 16000

_EXTRACTORS: dict[str, object] = {}
_DIARIZERS: dict[str, object] = {}


# ── models ──────────────────────────────────────────────────────────────────

def speaker_path(models_dir: str | Path) -> Path:
    return Path(models_dir) / "speaker" / SPEAKER_FILE


def segmentation_path(models_dir: str | Path) -> Path:
    return Path(models_dir) / "diarization" / SEGMENTATION_FILE


def models_ready(models_dir: str | Path) -> bool:
    return speaker_path(models_dir).is_file() and segmentation_path(models_dir).is_file()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _download(url: str, dest: Path, sha: str, log=print) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and _sha256(dest) == sha:
        return
    log(f"Downloading {url} ...")
    with tempfile.TemporaryDirectory(prefix="auditory-memory-") as tmp:
        part = Path(tmp) / dest.name
        with urllib.request.urlopen(url, timeout=180) as src, open(part, "wb") as dst:
            while True:
                block = src.read(1 << 20)
                if not block:
                    break
                dst.write(block)
        got = _sha256(part)
        if got != sha:
            raise ValueError(f"{dest.name}: sha256 mismatch (got {got})")
        shutil.move(str(part), str(dest))


def fetch_models(models_dir: str | Path, log=print) -> str:
    """Download the speaker-embedding model and the pyannote segmentation model (sha256-verified)."""
    models_dir = Path(models_dir)
    _download(SPEAKER_URL, speaker_path(models_dir), SPEAKER_SHA256, log=log)
    seg_dest = segmentation_path(models_dir)
    if not seg_dest.is_file():
        with tempfile.TemporaryDirectory(prefix="auditory-memory-") as tmp:
            archive = Path(tmp) / "segmentation.tar.bz2"
            _download(SEGMENTATION_URL, archive, SEGMENTATION_SHA256, log=log)
            member = None
            with tarfile.open(archive, "r:bz2") as tf:
                for name in tf.getnames():
                    if name.endswith("/" + SEGMENTATION_MEMBER):
                        member = name
                        break
                if member is None:
                    raise ValueError(f"{SEGMENTATION_MEMBER} not found in the segmentation archive")
                seg_dest.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    raise ValueError(f"cannot extract {member}")
                with open(seg_dest, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    return f"Speaker models ready in {models_dir}: {SPEAKER_FILE}, {SEGMENTATION_FILE}"


# ── engine ──────────────────────────────────────────────────────────────────

def _threads() -> int:
    try:
        return max(1, min(4, os.cpu_count() or 2))
    except Exception:
        return 2


def get_extractor(models_dir: str | Path):
    key = str(Path(models_dir).resolve())
    ex = _EXTRACTORS.get(key)
    if ex is not None:
        return ex
    import sherpa_onnx

    cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
        model=str(speaker_path(models_dir)), num_threads=_threads(), provider="cpu"
    )
    ex = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
    _EXTRACTORS[key] = ex
    return ex


def get_diarizer(models_dir: str | Path):
    key = str(Path(models_dir).resolve())
    sd = _DIARIZERS.get(key)
    if sd is not None:
        return sd
    import sherpa_onnx

    cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=str(segmentation_path(models_dir)), window_shift_ratio=0.1
            ),
            num_threads=_threads(),
            provider="cpu",
        ),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(speaker_path(models_dir)), num_threads=_threads(), provider="cpu"
        ),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=_CLUSTER_THRESHOLD),
        min_duration_on=0.3,
        min_duration_off=0.5,
    )
    if not cfg.validate():
        raise RuntimeError("speaker diarization model files are missing or unusable")
    sd = sherpa_onnx.OfflineSpeakerDiarization(cfg)
    _DIARIZERS[key] = sd
    return sd


def embed_samples(extractor, samples) -> "object":
    """L2-normalised voice embedding of 16 kHz mono float32 samples."""
    import numpy as np

    stream = extractor.create_stream()
    stream.accept_waveform(sample_rate=_SR, waveform=samples)
    stream.input_finished()
    vec = np.asarray(extractor.compute(stream), dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(vec))
    if norm > 1e-12:
        vec = vec / norm
    return vec


# ── diarization and per-speaker embeddings ─────────────────────────────────

def _turns(sd, samples) -> list[dict]:
    result = sd.process(samples)
    if hasattr(result, "sort_by_start_time"):
        result = result.sort_by_start_time()
    turns = []
    for seg in result:
        turns.append({
            "start": round(float(seg.start), 2),
            "end": round(float(seg.end), 2),
            "speaker": int(seg.speaker),
        })
    turns.sort(key=lambda t: (t["start"], t["end"]))
    return turns


def _cluster_embedding(extractor, samples, turns: list[dict]):
    import numpy as np

    chunks = []
    for t in turns:
        a = max(0, int(t["start"] * _SR))
        b = min(len(samples), int(t["end"] * _SR))
        if b > a:
            chunks.append(samples[a:b])
    if not chunks:
        return None
    audio = np.concatenate(chunks)
    if audio.size < int(0.25 * _SR):
        return None
    return embed_samples(extractor, np.ascontiguousarray(audio))


def diarize_and_embed(models_dir: str | Path, samples, threshold: float) -> list[dict]:
    """Speaker clusters for one recording.

    Returns clusters sorted by first appearance:
    [{speaker_index, embedding (np.float32 | None), duration, first_start, turns: [{start, end}]}]
    Clusters whose voice embeddings agree at or above *threshold* are merged into one speaker.
    """
    import numpy as np

    sd = get_diarizer(models_dir)
    extractor = get_extractor(models_dir)
    turns = _turns(sd, samples)
    if not turns:
        return []

    raw: dict[int, list[dict]] = {}
    for t in turns:
        raw.setdefault(t["speaker"], []).append(t)

    info: dict[int, dict] = {}
    for sid, tlist in raw.items():
        info[sid] = {
            "turns": tlist,
            "duration": round(sum(t["end"] - t["start"] for t in tlist), 2),
            "first_start": min(t["start"] for t in tlist),
            "embedding": _cluster_embedding(extractor, samples, tlist),
        }

    # Merge clusters that are the same voice (clustering often splits one speaker in two).
    ids = list(info.keys())
    parent = {i: i for i in ids}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            a, b = info[ids[i]]["embedding"], info[ids[j]]["embedding"]
            if a is None or b is None or a.shape != b.shape:
                continue
            if float(np.dot(a, b)) >= threshold:
                ra, rb = find(ids[i]), find(ids[j])
                if ra != rb:
                    parent[rb] = ra

    groups: dict[int, list[int]] = {}
    for i in ids:
        groups.setdefault(find(i), []).append(i)

    clusters = []
    for members in groups.values():
        mturns = sorted((t for m in members for t in info[m]["turns"]), key=lambda t: t["start"])
        embs = [info[m]["embedding"] for m in members if info[m]["embedding"] is not None]
        emb = None
        if embs:
            vec = np.sum(np.stack(embs, axis=0), axis=0).astype(np.float32)
            norm = float(np.linalg.norm(vec))
            emb = (vec / norm) if norm > 1e-12 else None
        clusters.append({
            "embedding": emb,
            "duration": round(sum(t["end"] - t["start"] for t in mturns), 2),
            "first_start": min(t["start"] for t in mturns),
            "turns": [{"start": t["start"], "end": t["end"]} for t in mturns],
        })
    clusters.sort(key=lambda c: c["first_start"])
    for index, cluster in enumerate(clusters):
        cluster["speaker_index"] = index
    return clusters


# ── matching ────────────────────────────────────────────────────────────────

def embedding_to_blob(vec) -> bytes:
    import numpy as np
    return np.asarray(vec, dtype=np.float32).tobytes()


def blob_to_embedding(blob: bytes | None):
    import numpy as np
    if not blob:
        return None
    try:
        vec = np.frombuffer(blob, dtype=np.float32)
    except ValueError:
        return None
    if vec.size == 0:
        return None
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm > 1e-12 else vec


def best_match(vec, refs: list[tuple[int, object]], threshold: float) -> tuple[int, float] | None:
    """Highest cosine similarity over (person_id, embedding) references, if it clears threshold."""
    if vec is None:
        return None
    best: tuple[int, float] | None = None
    for person_id, ref in refs:
        if ref.shape != vec.shape:
            continue
        score = float(vec.dot(ref))
        if best is None or score > best[1]:
            best = (person_id, score)
    if best is None or best[1] < threshold:
        return None
    return best
