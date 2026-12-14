"""Similar photos: the same picture resized, re-saved, edited lightly or shot twice in a burst.

Each photo gets a 64-bit difference hash (dHash) of a 9x8 greyscale thumbnail,
after applying its EXIF rotation, plus its colour layout (average colour of a 3x3
grid). Two photos are similar when their hashes differ in at most `threshold` bits
AND their colour layouts and shapes (aspect ratios) are close. The colour check
stops plain pictures with a similar layout (documents, title cards) matching. Groups are
the connected sets of similar photos. Read-only: files are only opened for reading.

Similar photos are NOT copies, so the UI never ticks anything in a group until the
user asks for it, and the last-copy guard still keeps at least one photo per group.
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable

import numpy as np

from ..cache import HashCache
from ..drives import Drive
from ..scanner import DRIVE_GONE_ERRNOS, FileEntry, Progress, ScanControl, default_drive_present
from .exact import DupGroup, DupResult, collapse_hardlinks

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp", ".heic", ".heif"}
MIN_DETAIL = 3.0       # std-dev of the thumbnail's grey levels; below this a photo is too plain to compare
ASPECT_TOLERANCE = 0.12  # |log(aspect a / aspect b)|: about 12 %
COLOUR_TOLERANCE = 12.0  # mean difference of the 27 colour-layout values (0-255)

try:  # HEIC (iPhone photos) when the optional pillow-heif package is installed
    import pillow_heif  # type: ignore

    pillow_heif.register_heif_opener()
except Exception:  # pragma: no cover - optional
    pass


def fingerprint(path: str) -> tuple[int | None, int, int, bytes]:
    """(dHash, width, height, colour layout) with EXIF rotation applied. Hash is None when too plain."""
    from PIL import Image, ImageOps

    with Image.open(path) as im:
        w, h = im.size
        try:
            orientation = im.getexif().get(0x0112, 1)
        except Exception:
            orientation = 1
        if orientation in (5, 6, 7, 8):
            w, h = h, w
        im.draft("RGB", (64, 64))  # JPEG: decode at reduced size (much faster)
        im = ImageOps.exif_transpose(im).convert("RGB")
        px = im.convert("L").resize((9, 8), Image.Resampling.LANCZOS).tobytes()
        colour = im.resize((3, 3), Image.Resampling.BOX).tobytes()
    if float(np.std(np.frombuffer(px, dtype=np.uint8))) < MIN_DETAIL:
        return None, w, h, colour
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (px[r * 9 + c] > px[r * 9 + c + 1])
    return bits, w, h, colour


def similar_pairs(hashes: np.ndarray, aspects: np.ndarray, threshold: int,
                  control: ScanControl | None = None,
                  tick: Callable[[int, int], None] | None = None,
                  colours: np.ndarray | None = None) -> list[tuple[int, int, int]]:
    """(i, j, distance) for every similar pair, compared in blocks to keep memory small.
    `colours` (n x 27) adds the colour-layout check."""
    n = len(hashes)
    out: list[tuple[int, int, int]] = []
    block = max(1, 4_000_000 // max(n, 1))
    log_aspect = np.log(aspects)
    for s in range(0, n, block):
        if control:
            control.checkpoint()
        if tick:
            tick(s, n)
        e = min(n, s + block)
        dist = np.bitwise_count(hashes[s:e, None] ^ hashes[None, s:])
        shape = np.abs(log_aspect[s:e, None] - log_aspect[None, s:]) <= ASPECT_TOLERANCE
        ii, jj = np.nonzero((dist <= threshold) & shape)
        if colours is not None and len(ii):
            close = np.abs(colours[s + ii] - colours[s + jj]).mean(axis=1) <= COLOUR_TOLERANCE
            ii, jj = ii[close], jj[close]
        for a, b in zip(ii.tolist(), jj.tolist()):
            i, j = s + a, s + b
            if j > i:
                out.append((i, j, int(dist[a, b])))
    return out


def find_similar(entries: list[FileEntry], drives: list[Drive], cache: HashCache | None = None,
                 threshold: int = 8, exclude: set[str] = frozenset(),
                 control: ScanControl | None = None, progress: Callable[[Progress], None] | None = None,
                 drive_present: Callable[[Drive], bool] = default_drive_present,
                 hasher: Callable[[str], tuple[int | None, int, int, bytes]] = fingerprint) -> DupResult:
    control = control or ScanControl()
    result = DupResult(kind="similar")
    by_uuid = {d.uuid: d for d in drives}
    photos = [f for f in collapse_hardlinks(
        [e for e in entries if os.path.splitext(e.path)[1].lower() in PHOTO_EXTS and e.path not in exclude])]
    prog = Progress(phase="Comparing photos", total=len(photos))
    files, hashes, aspects, colours = [], [], [], []
    for n, f in enumerate(photos):
        control.checkpoint()
        e = f.entry
        if e.drive_uuid in result.stale_drives:
            continue
        cached = cache.lookup_phash(e.drive_uuid, e.relpath, e.size, e.mtime_ns) if cache else False
        if cached is False:
            try:
                cached = hasher(e.path)
            except OSError as exc:
                d = by_uuid.get(e.drive_uuid)
                if exc.errno in DRIVE_GONE_ERRNOS or (d and not drive_present(d)):
                    result.stale_drives.add(e.drive_uuid)
                    continue
                cached = (None, 0, 0, b"")
            except Exception:  # not an image Pillow can read (or a broken one)
                cached = (None, 0, 0, b"")
            if cache:
                cache.store_phash(e.drive_uuid, e.relpath, e.size, e.mtime_ns, *cached)
        h, w, ht, colour = cached
        if h is None or not w or not ht or len(colour or b"") != 27:
            result.skipped += 1
        else:
            f.quality = (w * ht,)
            f.details = f"{w} × {ht}"
            files.append(f)
            hashes.append(h)
            aspects.append(w / ht)
            colours.append(np.frombuffer(colour, dtype=np.uint8))
        if progress and n % 25 == 0:
            prog.files, prog.bytes, prog.current, prog.done = n, prog.bytes + e.size, e.path, n
            progress(prog)
    if len(files) < 2:
        return result

    def tick(done: int, total: int) -> None:
        if progress:
            prog.phase, prog.files, prog.current = "Grouping similar photos", done, f"{done:,} of {total:,}"
            prog.done, prog.total = done, total
            progress(prog)

    pairs = similar_pairs(np.array(hashes, dtype=np.uint64), np.array(aspects), threshold, control, tick,
                          np.array(colours, dtype=np.float32))
    parent = list(range(len(files)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    closest: dict[int, int] = {}
    for i, j, d in pairs:
        parent[find(i)] = find(j)
        closest[i] = min(closest.get(i, 64), d)
        closest[j] = min(closest.get(j, 64), d)
    groups: dict[int, list[int]] = {}
    for i in range(len(files)):
        if i in closest:
            groups.setdefault(find(i), []).append(i)
    for members in groups.values():
        fs = [files[i] for i in members]
        for i in members:
            files[i].details += f" · {_likeness(closest[i])}"
        fs.sort(key=lambda f: (-f.quality[0], -f.entry.size, f.path))
        g = DupGroup(size=max(f.entry.size for f in fs), full_hash="", files=fs, kind="similar")
        result.groups.append(g)
    result.groups.sort(key=lambda g: -g.wasted)
    return result


def _likeness(distance: int) -> str:
    if distance == 0:
        return "looks identical"
    return f"{math.floor(100 * (64 - distance) / 64)} % alike"
