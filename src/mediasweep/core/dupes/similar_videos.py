"""Similar videos: the same clip re-encoded, resized or re-saved (a phone's copy and the one sent through a chat app,
a 4K original and a 1080p export).

Two videos are similar when their lengths match (within max(0.5 s, 1 %)) and the frames at 10, 30, 50, 70 and 90 %
of the way through look alike: each frame gets the same 64-bit dHash and 3x3 colour layout as a similar photo, and
all but one of the compared frames must be within `threshold` bits and close in colour. At least three frames must
have enough detail to compare (black or plain frames don't count). Trimmed or edited clips are not found.

Doing as little as possible, because decoding video is slow (most of a phone library has another clip of about
the same length by chance):
1. ffprobe gives every video's length and shape (cheap). Only videos with a partner of about the same length AND
   shape (portrait/landscape, aspect within ASPECT_TOLERANCE) go on.
2. First look: just the middle frame of each of those.
3. Closer look: the other four frames only for pairs whose middle frames are roughly alike (GATE x the usual
   tolerances; colours alone when a frame is too plain for shapes), then the full comparison above.
Frames come from ffmpeg with exact seek (copies with different keyframes are compared at the same moment) and one
decoding thread per process (much quicker for a single frame), several processes at once. Lengths and frames are
cached per file in cache.db (vhash; frames is the middle frame alone or all five). Read-only: ffmpeg/ffprobe only
read the video, and the frames go to a pipe, never to disk.

Like similar photos these are NOT copies: nothing is ticked until the user asks, and the last-copy guard keeps one.
"""

from __future__ import annotations

import json
import math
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
from .similar import ASPECT_TOLERANCE, COLOUR_TOLERANCE, MIN_DETAIL

POSITIONS = (0.1, 0.3, 0.5, 0.7, 0.9)
MIDDLE = 2                    # POSITIONS[MIDDLE] = 0.5: the first look
GATE = 2                      # first look passes at up to GATE x the usual frame tolerances
MIN_COMPARED = 3              # frames with detail in both videos
ALLOWED_MISSES = 1            # frames that may differ (a fade, a shifted cut)
LENGTH_TOLERANCE = (0.5, 0.01)  # seconds, fraction: max of the two
MIN_DURATION = 1.0
GRAB = 32                     # frames are taken at GRAB x GRAB pixels, then hashed
TIMEOUT = 60
WORKERS = max(2, min(8, os.cpu_count() or 2))   # ffmpeg processes at once, one decoding thread each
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
        r = subprocess.run([exe, "-nostdin", "-v", "error", "-threads", "1", "-ss", f"{at:.3f}", "-i", path,
                            "-an", "-sn", "-dn",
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


def frames_at(path: str, duration: float, positions, grabber: Callable[[str, float], bytes | None] = grab) -> bytes:
    """The frames at these fractions of the length, packed. A frame ffmpeg can't give counts as having no detail."""
    out = []
    for f in positions:
        rgb = grabber(path, duration * f)
        out.append(_FRAME.pack(*frame_print(rgb)) if rgb else _FRAME.pack(0, False, bytes(27)))
    return b"".join(out)


def fingerprint(path: str, duration: float, grabber: Callable[[str, float], bytes | None] = grab,
                middle: bytes | None = None) -> bytes:
    """All the frames at POSITIONS, packed for the cache; `middle` (from the first look) isn't taken again."""
    if middle is None:
        return frames_at(path, duration, POSITIONS, grabber)
    before = frames_at(path, duration, POSITIONS[:MIDDLE], grabber)
    after = frames_at(path, duration, POSITIONS[MIDDLE + 1:], grabber)
    return before + middle + after


def is_full(frames: bytes | None) -> bool:
    return frames is not None and len(frames) == len(POSITIONS) * _FRAME.size


def middle_of(frames: bytes) -> bytes:
    return frames if len(frames) == _FRAME.size else frames[MIDDLE * _FRAME.size:(MIDDLE + 1) * _FRAME.size]


def unpack(frames: bytes) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(hashes uint64[K], detail bool[K], colours float32[K, 27])."""
    rows = [_FRAME.unpack_from(frames, i * _FRAME.size) for i in range(len(frames) // _FRAME.size)]
    return (np.array([r[0] for r in rows], dtype=np.uint64), np.array([r[1] for r in rows], dtype=bool),
            np.array([np.frombuffer(r[2], dtype=np.uint8) for r in rows], dtype=np.float32).reshape(-1, 27))


def same_length(a: float, b: float) -> bool:
    return abs(a - b) <= max(LENGTH_TOLERANCE[0], LENGTH_TOLERANCE[1] * max(a, b))


def same_shape(a: tuple[int, int], b: tuple[int, int]) -> bool:
    """Portrait vs landscape, roughly the same aspect. Unknown sizes don't rule anything out."""
    if not (a[0] and a[1] and b[0] and b[1]):
        return True
    return abs(math.log((a[0] / a[1]) / (b[0] / b[1]))) <= ASPECT_TOLERANCE


def maybe_alike(a: bytes, b: bytes, threshold: int) -> bool:
    """First look: could these two be the same clip? Middle frames roughly alike. When either is too plain for its
    shapes to count (a black frame, a fade), the colours alone decide: a copy shows the same picture at the same
    moment, so a blank frame only matches a blank frame of about the same colour."""
    (ha,), (da,), (ca,) = (x for x in unpack(middle_of(a)))
    (hb,), (db,), (cb,) = (x for x in unpack(middle_of(b)))
    if float(np.abs(ca - cb).mean()) > GATE * COLOUR_TOLERANCE:
        return False
    return not (da and db) or int(np.bitwise_count(ha ^ hb)) <= GATE * threshold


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
    known: list[tuple[DupFile, float, int, int, bytes | None]] = []
    workers = max(1, workers)

    def gone(e: FileEntry, exc: OSError) -> bool:
        d = by_uuid.get(e.drive_uuid)
        if exc.errno in DRIVE_GONE_ERRNOS or (d and not drive_present(d)):
            result.stale_drives.add(e.drive_uuid)
            return True
        return False

    def keep(f: DupFile, row: tuple[float, int, int, bytes | None]) -> None:
        if row[0] < MIN_DURATION:
            result.skipped += 1
        else:
            known.append((f, *row))

    # Lengths and shapes: cached ones straight away, the rest from ffprobe, `workers` at once (each takes ~35 ms
    # of mostly waiting, so one at a time was the slow part of a first scan). The pool only runs ffprobe: the
    # cache and the drive checks stay on this thread.
    to_probe: list[DupFile] = []
    for f in videos:
        e = f.entry
        row = cache.lookup_vhash(e.drive_uuid, e.relpath, e.size, e.mtime_ns) if cache else False
        if row is False:
            to_probe.append(f)
        else:
            keep(f, row)
    prog = Progress(phase="Reading video lengths", total=len(videos))
    prog.done = prog.files = len(videos) - len(to_probe)

    def look(e: FileEntry) -> tuple[float, int, int] | OSError:
        try:
            os.stat(e.path)
        except OSError as exc:
            return exc
        return prober(e.path)

    batch = workers * 4      # big enough to keep every worker busy, small enough that Pause and Cancel act quickly
    with ThreadPoolExecutor(workers) as pool:
        for s in range(0, len(to_probe), batch):
            control.checkpoint()
            part = [f for f in to_probe[s:s + batch] if f.entry.drive_uuid not in result.stale_drives]
            for f, got in zip(part, pool.map(look, [f.entry for f in part])):
                e = f.entry
                if isinstance(got, OSError):
                    if not gone(e, got):
                        keep(f, (0.0, 0, 0, None))   # unreadable now (permissions, just deleted): not cached,
                    continue                         # so the next scan tries again
                if cache:
                    cache.store_vhash(e.drive_uuid, e.relpath, e.size, e.mtime_ns, *got)
                keep(f, (*got, None))
            prog.done = prog.files = prog.done + len(to_probe[s:s + batch])
            if progress and part:
                prog.current, prog.bytes = part[-1].entry.path, prog.bytes + sum(f.entry.size for f in part)
                progress(prog)
    known = [k for k in known if k[0].entry.drive_uuid not in result.stale_drives]

    # Only videos with another of about the same length and shape can match.
    known.sort(key=lambda k: k[1])
    near: list[tuple[int, int]] = []
    for i in range(len(known)):
        for j in range(i + 1, len(known)):
            if not same_length(known[i][1], known[j][1]):
                break     # sorted by length: nothing further can match
            if same_shape(known[i][2:4], known[j][2:4]):
                near.append((i, j))
    candidates = {i for pair in near for i in pair}

    def run(phase: str, todo: list[int], take: Callable[[int], bytes]) -> None:
        """take(i) for each, `workers` at once, a batch at a time so Pause and Cancel take effect quickly."""
        prog = Progress(phase=phase, total=len(todo))
        done = 0
        with ThreadPoolExecutor(workers) as pool:
            for s in range(0, len(todo), workers):
                control.checkpoint()
                batch = todo[s:s + workers]
                for i, frames in zip(batch, pool.map(take, batch)):
                    f, dur, w, h, _ = known[i]
                    e = f.entry
                    known[i] = (f, dur, w, h, frames)
                    if cache:
                        cache.store_vhash(e.drive_uuid, e.relpath, e.size, e.mtime_ns, dur, w, h, frames)
                    done += 1
                    if progress:
                        prog.files, prog.current, prog.done = done, e.path, done
                        progress(prog)

    # First look: the middle frame of each candidate.
    run("Comparing videos: first look", [i for i in sorted(candidates) if known[i][4] is None],
        lambda i: frames_at(known[i][0].entry.path, known[i][1], (POSITIONS[MIDDLE],), grabber))
    maybe = [(i, j) for i, j in near if known[i][4] and known[j][4] and maybe_alike(known[i][4], known[j][4], threshold)]
    # Closer look: all five frames, only where the middle frames say "could be".
    closer = sorted({i for pair in maybe for i in pair if not is_full(known[i][4])})
    run("Comparing videos: closer look", closer,
        lambda i: fingerprint(known[i][0].entry.path, known[i][1], grabber, middle=middle_of(known[i][4])))

    pairs: list[tuple[int, int, int]] = []
    for i, j in maybe:
        if is_full(known[i][4]) and is_full(known[j][4]):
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
