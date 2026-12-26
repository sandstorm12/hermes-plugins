"""Image files: hashing, EXIF, copies into the library, thumbnails, JPEG for tagging."""
from __future__ import annotations

import hashlib
import io
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image, ImageOps

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
_FORMAT_SUFFIX = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
    "GIF": ".gif",
    "BMP": ".bmp",
    "TIFF": ".tif",
}


def sha256_file(path: str | Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _gps_coords(exif: Image.Exif) -> tuple[float | None, float | None]:
    try:
        gps = exif.get_ifd(0x8825)  # GPSInfo
        if not gps:
            return None, None
        lat_ref = str(gps.get(1, "N")).upper()
        lon_ref = str(gps.get(3, "E")).upper()
        lat = _dms(gps.get(2))
        lon = _dms(gps.get(4))
        if lat is None or lon is None:
            return None, None
        if lat_ref.startswith("S"):
            lat = -lat
        if lon_ref.startswith("W"):
            lon = -lon
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None, None
        return lat, lon
    except Exception:
        return None, None


def _dms(value: object) -> float | None:
    try:
        parts = list(value)  # type: ignore[arg-type]
        if len(parts) != 3:
            return None
        deg, minutes, seconds = (float(p) for p in parts)
        return deg + minutes / 60.0 + seconds / 3600.0
    except Exception:
        return None


def _exif_offset(value: object) -> timezone | None:
    """An EXIF offset string like '+05:30' / '-07:00' as a timezone."""
    try:
        text = str(value or "").strip()
        if len(text) == 6 and text[0] in "+-" and text[3] == ":":
            sign = 1 if text[0] == "+" else -1
            return timezone(sign * timedelta(hours=int(text[1:3]), minutes=int(text[4:6])))
    except (ValueError, TypeError):
        pass
    return None


def inspect(path: str | Path) -> dict:
    """Validate and describe an image: size, format suffix, EXIF time and GPS.

    Raises ValueError when the file is not an image Pillow can open.
    """
    try:
        with Image.open(path) as im:
            fmt = (im.format or "").upper()
            im = ImageOps.exif_transpose(im)
            width, height = im.size
            exif = im.getexif()
    except Exception as exc:  # PIL raises several types
        raise ValueError(f"not an image: {path} ({exc})") from exc
    taken = None
    raw = exif.get(36867) or exif.get(306)  # DateTimeOriginal, DateTime
    if raw:
        try:
            naive = datetime.strptime(str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S")
        except ValueError:
            naive = None
        if naive is not None:
            offset = _exif_offset(exif.get(36881) or exif.get(36880))  # OffsetTimeOriginal, OffsetTime
            taken = (naive.replace(tzinfo=offset) if offset else naive).timestamp()
    lat, lon = _gps_coords(exif)
    suffix = _FORMAT_SUFFIX.get(fmt)
    if suffix is None:
        suffix = Path(path).suffix.lower()
        if suffix not in IMAGE_SUFFIXES:
            suffix = ".jpg" if fmt else ".img"
    return {"width": width, "height": height, "taken_at": taken, "lat": lat, "lon": lon, "ext": suffix}


def copy_into(data_dir: str | Path, source: str | Path, sha: str, ext: str) -> str:
    """Copy the original into library/<sha16><ext>; returns the path relative to data_dir."""
    rel = f"library/{sha[:16]}{ext}"
    dst = Path(data_dir) / rel
    if not dst.exists():
        shutil.copyfile(source, dst)
    return rel


def make_thumb(data_dir: str | Path, stored_path: str | Path, sha: str, max_px: int = 320) -> str:
    """Write thumbs/<sha16>.jpg (bounded box) and return its path relative to data_dir."""
    rel = f"thumbs/{sha[:16]}.jpg"
    dst = Path(data_dir) / rel
    with Image.open(stored_path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((max_px, max_px))
        dst.parent.mkdir(parents=True, exist_ok=True)
        im.save(dst, "JPEG", quality=85)
    return rel


def jpeg_bytes(path: str | Path, max_px: int = 768, quality: int = 85) -> bytes:
    """Downscaled JPEG bytes to send to the model."""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((max_px, max_px))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=quality)
        return buf.getvalue()


def rgb_array(path: str | Path) -> "object":
    """The image as an RGB numpy array (EXIF orientation applied)."""
    import numpy as np

    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        return np.asarray(im)
