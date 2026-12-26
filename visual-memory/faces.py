"""Face detection and recognition on CPU: SCRFD (det_10g) + ArcFace (w600k_r50), ONNX.

No GPU and no insightface package: onnxruntime runs the two InsightFace buffalo_l
models, the five landmarks drive a similarity alignment to the ArcFace 112x112
template, and the 512-d embedding is matched by cosine similarity.
"""
from __future__ import annotations

import hashlib
import tempfile
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image

BUFFALO_URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
MODEL_FILES = ("det_10g.onnx", "w600k_r50.onnx")
MODEL_SHA256: dict[str, str] = {
    "det_10g.onnx": "5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91",
    "w600k_r50.onnx": "4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43",
}
MODEL_NAME = "buffalo_l"
_STRIDES = (8, 16, 32)
_ANCHORS = 2
_INPUT = 640
_DET_THRESHOLD = 0.5
_NMS_IOU = 0.4
_MAX_FACES = 20
_ARCFACE_DST = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float64,
)
_ENGINES: dict[str, "FaceEngine"] = {}


# ── models ──────────────────────────────────────────────────────────────────

def models_ready(models_dir: str | Path) -> bool:
    d = Path(models_dir)
    return all((d / name).is_file() for name in MODEL_FILES)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch_models(models_dir: str | Path, log=print) -> str:
    """Download buffalo_l and keep det_10g.onnx + w600k_r50.onnx; verifies sha256."""
    d = Path(models_dir)
    d.mkdir(parents=True, exist_ok=True)
    if models_ready(d):
        for name in MODEL_FILES:
            if _sha256(d / name) != MODEL_SHA256[name]:
                break
        else:
            return f"Face models already present in {d}"
    log(f"Downloading {BUFFALO_URL} ...")
    with tempfile.TemporaryDirectory(prefix="visual-memory-") as tmp:
        zip_path = Path(tmp) / "buffalo_l.zip"
        with urllib.request.urlopen(BUFFALO_URL, timeout=120) as src, open(zip_path, "wb") as dst:
            while True:
                block = src.read(1 << 20)
                if not block:
                    break
                dst.write(block)
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            for target in MODEL_FILES:
                member = next((n for n in names if n.rsplit("/", 1)[-1] == target), None)
                if member is None:
                    raise ValueError(f"{target} not found in the buffalo_l archive")
                out = d / target
                with zf.open(member) as src, open(out, "wb") as dst:
                    while True:
                        block = src.read(1 << 20)
                        if not block:
                            break
                        dst.write(block)
                got = _sha256(out)
                if got != MODEL_SHA256[target]:
                    out.unlink(missing_ok=True)
                    raise ValueError(f"{target}: sha256 mismatch (got {got})")
    return f"Face models ready in {d}: {', '.join(MODEL_FILES)}"


def get_engine(models_dir: str | Path) -> "FaceEngine | None":
    """Cached engine for a models directory; None when the models are missing or unusable."""
    key = str(Path(models_dir).resolve())
    if key in _ENGINES:
        return _ENGINES[key]
    if not models_ready(models_dir):
        return None
    try:
        engine = FaceEngine(Path(models_dir))
    except Exception:
        return None
    _ENGINES[key] = engine
    return engine


# ── geometry ────────────────────────────────────────────────────────────────

def _distance2bbox(points: np.ndarray, distance: np.ndarray) -> np.ndarray:
    x1 = points[:, 0] - distance[:, 0]
    y1 = points[:, 1] - distance[:, 1]
    x2 = points[:, 0] + distance[:, 2]
    y2 = points[:, 1] + distance[:, 3]
    return np.stack([x1, y1, x2, y2], axis=-1)


def _distance2kps(points: np.ndarray, distance: np.ndarray) -> np.ndarray:
    out = []
    for i in range(0, distance.shape[1], 2):
        out.append(points[:, 0] + distance[:, i])
        out.append(points[:, 1] + distance[:, i + 1])
    return np.stack(out, axis=-1)


def _nms(boxes: np.ndarray, scores: np.ndarray, iou_thr: float) -> list[int]:
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        yy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        yy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        w = np.maximum(0.0, xx2 - xx1)
        h = np.maximum(0.0, yy2 - yy1)
        inter = w * h
        area_i = (boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1])
        area_r = (boxes[rest, 2] - boxes[rest, 0]) * (boxes[rest, 3] - boxes[rest, 1])
        iou = inter / np.maximum(1e-9, area_i + area_r - inter)
        order = rest[iou <= iou_thr]
    return keep


def _align(rgb: np.ndarray, kps: np.ndarray) -> np.ndarray:
    """Warp the face to the 112x112 ArcFace template from its five landmarks."""
    src = np.asarray(kps, dtype=np.float64).reshape(5, 2)
    zs = src[:, 0] + 1j * src[:, 1]
    zd = _ARCFACE_DST[:, 0] + 1j * _ARCFACE_DST[:, 1]
    zs0 = zs - zs.mean()
    zd0 = zd - zd.mean()
    denom = float((np.abs(zs0) ** 2).sum())
    if denom <= 1e-12:
        return np.asarray(Image.fromarray(rgb).resize((112, 112), Image.BILINEAR))
    w = complex((zd0 * zs0.conj()).sum() / denom)
    if abs(w) <= 1e-12:
        return np.asarray(Image.fromarray(rgb).resize((112, 112), Image.BILINEAR))
    t = zd.mean() - w * zs.mean()
    u = 1.0 / w
    c = -u * t
    coeffs = (u.real, -u.imag, c.real, u.imag, u.real, c.imag)
    out = Image.fromarray(rgb).transform((112, 112), Image.AFFINE, coeffs, resample=Image.BILINEAR)
    return np.asarray(out)


# ── engine ──────────────────────────────────────────────────────────────────

class FaceEngine:
    """SCRFD detection + ArcFace embedding with onnxruntime (CPU)."""

    def __init__(self, models_dir: Path) -> None:
        import onnxruntime as ort

        self._det = ort.InferenceSession(str(models_dir / "det_10g.onnx"), providers=["CPUExecutionProvider"])
        self._rec = ort.InferenceSession(str(models_dir / "w600k_r50.onnx"), providers=["CPUExecutionProvider"])
        self._det_input = self._det.get_inputs()[0].name
        self._rec_input = self._rec.get_inputs()[0].name
        self._out_specs: list[tuple[str, int]] = []
        for out in self._det.get_outputs():
            last = _last_dim(out.shape)
            self._out_specs.append((out.name, last))

    def detect(self, rgb: np.ndarray, threshold: float = _DET_THRESHOLD) -> list[dict]:
        """List of {bbox, kps, score} in original-image pixel coordinates.

        A face that fills the frame (a tight crop) has no margin and scores just under the
        threshold; when the first pass finds nothing, retry once on a padded copy and map
        the boxes back.
        """
        dets = self._detect_once(rgb, threshold)
        if dets:
            return dets
        h, w = rgb.shape[:2]
        if h == 0 or w == 0:
            return []
        pad = max(16, int(0.4 * max(h, w)))
        fill = np.median(rgb.reshape(-1, 3), axis=0).astype(np.uint8)
        padded = np.empty((h + 2 * pad, w + 2 * pad, 3), dtype=np.uint8)
        padded[:] = fill
        padded[pad:pad + h, pad:pad + w] = rgb
        out = []
        for det in self._detect_once(padded, threshold):
            b = det["bbox"]
            out.append(
                {
                    "bbox": [
                        round(max(0.0, b[0] - pad), 1),
                        round(max(0.0, b[1] - pad), 1),
                        round(min(float(w), b[2] - pad), 1),
                        round(min(float(h), b[3] - pad), 1),
                    ],
                    "kps": np.asarray(det["kps"], dtype=np.float32) - float(pad),
                    "score": det["score"],
                }
            )
        return out

    def _detect_once(self, rgb: np.ndarray, threshold: float = _DET_THRESHOLD) -> list[dict]:
        """One SCRFD pass: {bbox, kps, score} in the given image's pixel coordinates."""
        h, w = rgb.shape[:2]
        if h == 0 or w == 0:
            return []
        im_ratio = h / float(w)
        if im_ratio > 1.0:
            new_h = _INPUT
            new_w = max(1, int(round(_INPUT / im_ratio)))
        else:
            new_w = _INPUT
            new_h = max(1, int(round(_INPUT * im_ratio)))
        sx = new_w / float(w)
        sy = new_h / float(h)
        resized = np.asarray(Image.fromarray(rgb).resize((new_w, new_h), Image.BILINEAR))
        canvas = np.zeros((_INPUT, _INPUT, 3), dtype=np.uint8)
        canvas[:new_h, :new_w] = resized
        blob = ((canvas.astype(np.float32) - 127.5) / 128.0).transpose(2, 0, 1)[np.newaxis, ...]
        outputs = self._det.run(None, {self._det_input: blob})
        groups: dict[int, dict[str, np.ndarray]] = {}
        for (name, last), out in zip(self._out_specs, outputs):
            stride = _stride_for_output(out, last)
            if stride is None:
                continue
            slot = groups.setdefault(stride, {})
            if last == 1:
                slot["score"] = np.asarray(out).reshape(-1)
            elif last == 4:
                slot["bbox"] = np.asarray(out).reshape(-1, 4)
            elif last == 10:
                slot["kps"] = np.asarray(out).reshape(-1, 10)
        all_boxes, all_scores, all_kps = [], [], []
        for stride in _STRIDES:
            slot = groups.get(stride)
            if not slot or not {"score", "bbox", "kps"} <= slot.keys():
                continue
            scores = slot["score"]
            bbox_preds = slot["bbox"] * stride
            kps_preds = slot["kps"] * stride
            n = scores.shape[0]
            fw = fh = _INPUT // stride
            centers = np.stack(np.mgrid[:fh, :fw][::-1], axis=-1).astype(np.float32)
            centers = (centers * stride).reshape(-1, 2)
            if centers.shape[0] * _ANCHORS != n:
                continue
            if _ANCHORS > 1:
                centers = np.stack([centers] * _ANCHORS, axis=1).reshape(-1, 2)
            pos = np.where(scores >= threshold)[0]
            if pos.size == 0:
                continue
            boxes = _distance2bbox(centers, bbox_preds)[pos]
            kpss = _distance2kps(centers, kps_preds)[pos]
            sc = scores[pos]
            boxes[:, [0, 2]] = boxes[:, [0, 2]] / sx
            boxes[:, [1, 3]] = boxes[:, [1, 3]] / sy
            kpss[:, 0::2] = kpss[:, 0::2] / sx
            kpss[:, 1::2] = kpss[:, 1::2] / sy
            boxes[:, [0, 2]] = np.clip(boxes[:, [0, 2]], 0, w)
            boxes[:, [1, 3]] = np.clip(boxes[:, [1, 3]], 0, h)
            all_boxes.append(boxes)
            all_scores.append(sc)
            all_kps.append(kpss)
        if not all_boxes:
            return []
        boxes = np.concatenate(all_boxes, axis=0)
        scores = np.concatenate(all_scores, axis=0)
        kpss = np.concatenate(all_kps, axis=0)
        keep = _nms(boxes, scores, _NMS_IOU)[:_MAX_FACES]
        return [
            {"bbox": [round(float(v), 1) for v in boxes[i]], "kps": kpss[i].astype(np.float32), "score": float(scores[i])}
            for i in keep
        ]

    def embed(self, rgb: np.ndarray, kps: np.ndarray) -> np.ndarray:
        """512-d L2-normalised ArcFace embedding of the aligned face."""
        aligned = _align(rgb, kps)
        blob = ((aligned.astype(np.float32) - 127.5) / 127.5).transpose(2, 0, 1)[np.newaxis, ...]
        out = self._rec.run(None, {self._rec_input: blob})[0]
        vec = np.asarray(out).reshape(-1).astype(np.float32)
        norm = float(np.linalg.norm(vec))
        if norm > 1e-12:
            vec = vec / norm
        return vec

    def analyze(self, rgb: np.ndarray, threshold: float = _DET_THRESHOLD) -> list[dict]:
        """Detect every face and embed it. Each result: bbox, score, embedding, kps."""
        results = []
        for det in self.detect(rgb, threshold):
            embedding = self.embed(rgb, det["kps"])
            results.append(
                {
                    "bbox": det["bbox"],
                    "score": det["score"],
                    "embedding": embedding,
                    "kps": det["kps"].tolist(),
                }
            )
        return results


def _last_dim(shape: object) -> int:
    if isinstance(shape, (list, tuple)) and shape:
        last = shape[-1]
        if isinstance(last, int):
            return last
    return 0


def _stride_for_output(out: np.ndarray, last: int) -> int | None:
    """Which feature stride an output tensor belongs to (by its anchor count)."""
    if last not in (1, 4, 10):
        return None
    flat = np.asarray(out)
    if flat.ndim < 2:
        return None
    n = flat.size // last
    for stride in _STRIDES:
        expected = (_INPUT // stride) ** 2 * _ANCHORS
        if n == expected:
            return stride
    return None


# ── matching ────────────────────────────────────────────────────────────────

def embedding_to_blob(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()


def blob_to_embedding(blob: bytes | None) -> np.ndarray | None:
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


def best_match(vec: np.ndarray, refs: list[tuple[int, np.ndarray]], threshold: float) -> tuple[int, float] | None:
    """Highest cosine similarity over (person_id, embedding) references, if it clears threshold."""
    best: tuple[int, float] | None = None
    for person_id, ref in refs:
        if ref.shape != vec.shape:
            continue
        score = float(np.dot(vec, ref))
        if best is None or score > best[1]:
            best = (person_id, score)
    if best is None or best[1] < threshold:
        return None
    return best
