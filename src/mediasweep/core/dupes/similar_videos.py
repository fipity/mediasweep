"""Similar videos: the same clip re-encoded, resized or re-saved (a phone's copy and the one sent through a chat app,
a 4K original and a 1080p export).

Two videos are similar when their lengths match (within max(0.5 s, 1 %)) and the frames at 10, 30, 50, 70 and 90 %
of the way through look alike: each frame gets the same 64-bit dHash and 3x3 colour layout as a similar photo, and
all but one of the compared frames must be within `threshold` bits and close in colour. At least three frames must
have enough detail to compare (black or plain frames don't count). Trimmed or edited clips are not found.

Frames come from ffmpeg (exact seek, so copies with different keyframes are compared at the same moment), only for
videos that have another video of about the same length; lengths come from ffprobe. Both are cached per file in
cache.db (vhash). Read-only: ffmpeg/ffprobe only read the video, and the frames go to a pipe, never to disk.

Like similar photos these are NOT copies: nothing is ticked until the user asks, and the last-copy guard keeps one.
"""

from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from ..cache import HashCache
from ..drives import Drive
from ..media.thumbs import VIDEO_EXTS
from ..scanner import DRIVE_GONE_ERRNOS, FileEntry, Progress, ScanControl, default_drive_present
from .exact import DupFile, DupGroup, DupResult, collapse_hardlinks
from .similar import COLOUR_TOLERANCE, MIN_DETAIL

POSITIONS = (0.1, 0.3, 0.5, 0.7, 0.9)
MIN_COMPARED = 3              # frames with detail in both videos
ALLOWED_MISSES = 1            # frames that may differ (a fade, a shifted cut)
LENGTH_TOLERANCE = (0.5, 0.01)  # seconds, fraction: max of the two
MIN_DURATION = 1.0
GRAB = 32                     # frames are taken at GRAB x GRAB pixels, then hashed
TIMEOUT = 60
WORKERS = 3                   # ffmpeg processes at once
_FRAME = struct.Struct("<Q?27s")  # dHash, has detail, colour layout


def available() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def probe(path: str) -> tuple[float, int, int]:
    """(duration in seconds, width, height as shown) from ffprobe; (0, 0, 0) if unreadable."""
    exe = shutil.which("ffprobe")
    if not exe:
        return 0.0, 0, 0
    try:
        r = subprocess.run([exe, "-v", "error", "-select_streams", "v", "-show_entries",
                            "stream=width,height,disposition:stream_side_data=rotation:stream_tags=rotate:"
                            "format=duration", "-of", "json", path], capture_output=True, timeout=TIMEOUT)
        data = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return 0.0, 0, 0
    streams = [s for s in data.get("streams", []) if not (s.get("disposition") or {}).get("attached_pic")]
    if not streams:
        return 0.0, 0, 0
    s = max(streams, key=lambda s: (s.get("width") or 0) * (s.get("height") or 0))
    w, h = int(s.get("width") or 0), int(s.get("height") or 0)
    rot = 0
    for sd in s.get("side_data_list") or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    if not rot and (s.get("tags") or {}).get("rotate"):
        rot = int(float(s["tags"]["rotate"]))
    if rot % 180:
        w, h = h, w
    try:
        dur = float((data.get("format") or {}).get("duration") or 0)
    except ValueError:
        dur = 0.0
    return dur, w, h


def grab(path: str, at: float) -> bytes | None:
    """One frame at `at` seconds, GRAB x GRAB RGB, rotation applied; None if ffmpeg can't."""
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-nostdin", "-v", "error", "-ss", f"{at:.3f}", "-i", path, "-an", "-sn", "-dn",
                            "-frames:v", "1", "-vf", f"scale={GRAB}:{GRAB}:flags=area", "-pix_fmt", "rgb24",
                            "-f", "rawvideo", "-"], capture_output=True, timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 and len(r.stdout) == GRAB * GRAB * 3 else None


def frame_print(rgb: bytes) -> tuple[int, bool, bytes]:
    """(dHash, has detail, 3x3 colour layout) of a GRAB x GRAB RGB frame, the same measures as similar photos."""
    from PIL import Image

    im = Image.frombytes("RGB", (GRAB, GRAB), rgb)
    px = im.convert("L").resize((9, 8), Image.Resampling.LANCZOS).tobytes()
    colour = im.resize((3, 3), Image.Resampling.BOX).tobytes()
    detail = float(np.std(np.frombuffer(px, dtype=np.uint8))) >= MIN_DETAIL
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (px[r * 9 + c] > px[r * 9 + c + 1])
    return bits, detail, colour


def fingerprint(path: str, duration: float, grabber: Callable[[str, float], bytes | None] = grab) -> bytes:
    """The frames at POSITIONS, packed for the cache. A frame ffmpeg can't give counts as having no detail."""
    out = []
    for f in POSITIONS:
        rgb = grabber(path, duration * f)
        out.append(_FRAME.pack(*frame_print(rgb)) if rgb else _FRAME.pack(0, False, bytes(27)))
    return b"".join(out)


def unpack(frames: bytes) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(hashes uint64[K], detail bool[K], colours float32[K, 27])."""
    rows = [_FRAME.unpack_from(frames, i * _FRAME.size) for i in range(len(frames) // _FRAME.size)]
    return (np.array([r[0] for r in rows], dtype=np.uint64), np.array([r[1] for r in rows], dtype=bool),
            np.array([np.frombuffer(r[2], dtype=np.uint8) for r in rows], dtype=np.float32).reshape(-1, 27))


def same_length(a: float, b: float) -> bool:
    return abs(a - b) <= max(LENGTH_TOLERANCE[0], LENGTH_TOLERANCE[1] * max(a, b))


def compare(a: bytes, b: bytes, threshold: int) -> int | None:
    """Mean differing bits over the compared frames when the two videos look alike, else None."""
    ha, da, ca = unpack(a)
    hb, db, cb = unpack(b)
    both = da & db
    if both.sum() < MIN_COMPARED:
        return None
    dist = np.bitwise_count(ha[both] ^ hb[both])
    colour = np.abs(ca[both] - cb[both]).mean(axis=1)
    alike = (dist <= threshold) & (colour <= COLOUR_TOLERANCE)
    if (~alike).sum() > ALLOWED_MISSES:
        return None
    return int(round(float(dist[alike].mean())))


def find_similar_videos(entries: list[FileEntry], drives: list[Drive], cache: HashCache | None = None,
                        threshold: int = 8, exclude: set[str] = frozenset(),
                        control: ScanControl | None = None, progress: Callable[[Progress], None] | None = None,
                        drive_present: Callable[[Drive], bool] = default_drive_present,
                        prober: Callable[[str], tuple[float, int, int]] = probe,
                        grabber: Callable[[str, float], bytes | None] = grab,
                        workers: int = WORKERS) -> DupResult:
    control = control or ScanControl()
    result = DupResult(kind="similar")
    by_uuid = {d.uuid: d for d in drives}
    videos = collapse_hardlinks([e for e in entries if os.path.splitext(e.path)[1].lower() in VIDEO_EXTS
                                 and e.path not in exclude])
    prog = Progress(phase="Reading video lengths", total=len(videos))
    known: list[tuple[DupFile, float, int, int, bytes | None]] = []

    def gone(e: FileEntry, exc: OSError) -> bool:
        d = by_uuid.get(e.drive_uuid)
        if exc.errno in DRIVE_GONE_ERRNOS or (d and not drive_present(d)):
            result.stale_drives.add(e.drive_uuid)
            return True
        return False

    for n, f in enumerate(videos):
        control.checkpoint()
        e = f.entry
        if e.drive_uuid in result.stale_drives:
            continue
        row = cache.lookup_vhash(e.drive_uuid, e.relpath, e.size, e.mtime_ns) if cache else False
        if row is False:
            try:
                os.stat(e.path)
            except OSError as exc:
                if gone(e, exc):
                    continue
            dur, w, h = prober(e.path)
            row = (dur, w, h, None)
            if cache:
                cache.store_vhash(e.drive_uuid, e.relpath, e.size, e.mtime_ns, dur, w, h)
        dur, w, h, frames = row
        if dur < MIN_DURATION:
            result.skipped += 1
        else:
            known.append((f, dur, w, h, frames))
        if progress and n % 10 == 0:
            prog.files, prog.bytes, prog.current, prog.done = n, prog.bytes + e.size, e.path, n
            progress(prog)

    # Only videos with another of about the same length can match: fingerprint just those.
    known.sort(key=lambda k: k[1])
    candidates: set[int] = set()
    for i in range(len(known)):
        j = i + 1
        if j < len(known) and same_length(known[i][1], known[j][1]):
            candidates.update((i, j))
    todo = [i for i in sorted(candidates) if known[i][4] is None]
    prog = Progress(phase="Comparing videos", total=len(todo))

    def take(i: int) -> tuple[int, bytes]:
        f, dur = known[i][0], known[i][1]
        return i, fingerprint(f.entry.path, dur, grabber)

    workers = max(1, workers)
    done = 0
    with ThreadPoolExecutor(workers) as pool:
        for s in range(0, len(todo), workers):   # a batch at a time, so Pause and Cancel take effect quickly
            control.checkpoint()
            for i, frames in pool.map(take, todo[s:s + workers]):
                f, dur, w, h, _ = known[i]
                e = f.entry
                known[i] = (f, dur, w, h, frames)
                if cache:
                    cache.store_vhash(e.drive_uuid, e.relpath, e.size, e.mtime_ns, dur, w, h, frames)
                done += 1
                if progress:
                    prog.files, prog.current, prog.done = done, e.path, done
                    progress(prog)

    pairs: list[tuple[int, int, int]] = []
    order = sorted(candidates)
    for a_pos, i in enumerate(order):
        for j in order[a_pos + 1:]:
            if not same_length(known[i][1], known[j][1]):
                break     # sorted by length: nothing further can match
            if known[i][4] and known[j][4]:
                d = compare(known[i][4], known[j][4], threshold)
                if d is not None:
                    pairs.append((i, j, d))

    parent = {i: i for i in candidates}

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
    for i in closest:
        groups.setdefault(find(i), []).append(i)
    for members in groups.values():
        fs = []
        for i in members:
            f, dur, w, h, _ = known[i]
            f.quality = (w * h, f.entry.size / dur)
            f.details = f"{min(w, h)}p · {_length(dur)} · {_likeness(closest[i])}"   # short: cards elide
            fs.append(f)
        fs.sort(key=lambda f: (tuple(-q for q in f.quality), f.path))
        result.groups.append(DupGroup(size=max(f.entry.size for f in fs), full_hash="", files=fs, kind="similar"))
    result.groups.sort(key=lambda g: -g.wasted)
    return result


def is_video_group(g: DupGroup) -> bool:
    return bool(g.files) and os.path.splitext(g.files[0].path)[1].lower() in VIDEO_EXTS


def noun(g: DupGroup) -> str:
    """ "videos" or "photos": what a similar group holds (a group is never mixed)."""
    return "videos" if is_video_group(g) else "photos"


def _length(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _likeness(distance: int) -> str:
    return "looks identical" if distance == 0 else f"{(64 - distance) * 100 // 64} % alike"
