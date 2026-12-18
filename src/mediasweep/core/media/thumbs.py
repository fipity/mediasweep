"""Thumbnails for files Qt can't show by itself, and video facts from ffprobe. No Qt here.

- Videos: one frame (10 % in, at most 60 s) grabbed with ffmpeg.
- RAW photos (.dng, .cr2, .nef, ...): the JPEG preview the camera embedded, via exiftool.
- HEIC: decoded with Pillow through pillow-heif (bundled; see enable_heif).
- Ordinary photos, only when asked (files on a phone: reading them over USB is slow, so it
  happens off the UI thread and is cached like the rest).

Read-only for the source file: ffmpeg/exiftool only read it, and every thumbnail is
written into ~/.cache/mediasweep/thumbs, never next to the file. Cached by path,
size and mtime, so a changed file gets a new thumbnail.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess

from .. import paths
from .. import applog

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".wmv", ".mpg", ".mpeg", ".mts", ".m2ts", ".ts", ".3gp",
              ".webm", ".flv", ".vob", ".mxf", ".insv", ".lrv"}
RAW_EXTS = {".dng", ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".orf", ".rw2", ".raf",
            ".pef", ".srw", ".x3f", ".3fr", ".erf", ".kdc", ".mrw", ".iiq", ".rwl"}
HEIC_EXTS = {".heic", ".heif", ".hif"}
HEIGHT = 240
TIMEOUT = 30


def thumb_dir() -> str:
    return str(paths.ensure(paths.cache_dir() / "thumbs"))


def needs_helper(path: str) -> bool:
    """True for files only this module can make a thumbnail of."""
    ext = os.path.splitext(path)[1].lower()
    return ext in VIDEO_EXTS or ext in RAW_EXTS or ext in HEIC_EXTS


def cache_path(path: str) -> str | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = hashlib.sha1(f"{path}\0{st.st_size}\0{st.st_mtime_ns}".encode()).hexdigest()
    return os.path.join(thumb_dir(), key[:2], key + ".jpg")


def cached(path: str) -> str | None:
    """The thumbnail if it was already made (an empty file means "couldn't be made")."""
    out = cache_path(path)
    return out if out and os.path.exists(out) else None


def make(path: str) -> str | None:
    """Make (or reuse) a thumbnail; returns its path, or None if it can't be made."""
    out = cache_path(path)
    if not out:
        return None
    if os.path.exists(out):
        return out if os.path.getsize(out) else None
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".part"
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in VIDEO_EXTS:
            ok = _video_frame(path, tmp)
        elif ext in RAW_EXTS:
            ok = _raw_preview(path, tmp)
        elif ext in HEIC_EXTS:
            ok = _heic(path, tmp)
        else:
            ok = _image(path, tmp)
    except (OSError, subprocess.SubprocessError, ValueError):
        ok = False
    if ok and os.path.exists(tmp) and os.path.getsize(tmp):
        os.replace(tmp, out)
        return out
    try:
        os.remove(tmp)  # only our own temp file in the cache folder
    except OSError:
        pass
    if shutil.which("ffmpeg") or ext not in VIDEO_EXTS:
        open(out, "wb").close()  # remember the failure (not when ffmpeg is simply missing)
    return None


def _video_frame(path: str, out: str) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    dur = probe(path).get("duration") or 0
    at = min(60.0, dur * 0.1) if dur else 1.0
    for seek in (at, 0.0):
        r = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-ss", f"{seek:.2f}", "-i", path, "-frames:v", "1",
                            "-vf", f"scale=-2:{HEIGHT}", "-q:v", "5", "-f", "image2", "-y", out],
                           capture_output=True, timeout=TIMEOUT)
        if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out):
            return True
    return False


def _raw_preview(path: str, out: str) -> bool:
    exe = shutil.which("exiftool")
    if not exe:
        return False
    for tag in ("-PreviewImage", "-JpgFromRaw", "-ThumbnailImage"):
        r = subprocess.run([exe, "-b", tag, path], capture_output=True, timeout=TIMEOUT)
        if r.returncode == 0 and r.stdout[:2] == b"\xff\xd8":
            from PIL import Image

            with open(out + ".src", "wb") as f:
                f.write(r.stdout)
            try:
                with Image.open(out + ".src") as im:
                    im.thumbnail((HEIGHT * 3, HEIGHT))
                    # The embedded preview has no orientation tag of its own: use the RAW's.
                    _orient_like(path, im).convert("RGB").save(out, "JPEG", quality=85)
            finally:
                os.remove(out + ".src")
            return True
    return False


def _orient_like(raw: str, im):
    exe = shutil.which("exiftool")
    r = subprocess.run([exe, "-n", "-s3", "-Orientation", raw], capture_output=True, timeout=TIMEOUT)
    rot = {3: 180, 6: 270, 8: 90}.get(int(r.stdout.strip() or 1) if r.stdout.strip().isdigit() else 1)
    return im.rotate(rot, expand=True) if rot else im


_heif: bool | None = None


def enable_heif() -> bool:
    """Teach Pillow to open HEIC/HEIF (iPhone photos). Done once; False if pillow-heif can't load."""
    global _heif
    if _heif is None:
        try:
            import pillow_heif  # type: ignore

            pillow_heif.register_heif_opener()
            _heif = True
        except Exception:
            _heif = False
            applog.warn("HEIC photos can't be opened: pillow-heif didn't load")
    return _heif


def _heic(path: str, out: str) -> bool:
    if not enable_heif():
        return False
    from PIL import Image, ImageOps

    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        im.thumbnail((HEIGHT * 3, HEIGHT))
        im.convert("RGB").save(out, "JPEG", quality=85)
    return True


def _image(path: str, out: str) -> bool:
    from PIL import Image, ImageOps

    try:
        with Image.open(path) as im:
            im.draft("RGB", (HEIGHT * 3, HEIGHT))  # JPEG: decode at a fraction of the size
            im = ImageOps.exif_transpose(im)
            im.thumbnail((HEIGHT * 3, HEIGHT))
            im.convert("RGB").save(out, "JPEG", quality=85)
    except Image.DecompressionBombError:
        return False
    return True


def probe(path: str) -> dict:
    """{"width", "height", "duration", "codec"} of a video's main picture stream, from ffprobe. {} if unknown."""
    exe = shutil.which("ffprobe")
    if not exe:
        return {}
    try:
        r = subprocess.run([exe, "-v", "error", "-select_streams", "v", "-show_entries",
                            "stream=width,height,codec_name,disposition:format=duration", "-of", "json", path],
                           capture_output=True, timeout=TIMEOUT)
        data = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return {}
    streams = [s for s in data.get("streams", []) if not (s.get("disposition") or {}).get("attached_pic")]
    if not streams:
        return {}
    s = max(streams, key=lambda s: (s.get("width") or 0) * (s.get("height") or 0))
    try:
        dur = float((data.get("format") or {}).get("duration") or 0)
    except ValueError:
        dur = 0.0
    return {"width": int(s.get("width") or 0), "height": int(s.get("height") or 0), "duration": dur,
            "codec": str(s.get("codec_name") or "")}
