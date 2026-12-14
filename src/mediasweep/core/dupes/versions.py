"""Same movie (or episode) in different quality: e.g. a 720p WEB copy next to a 2160p Blu-ray.

Videos are grouped by what the name says they are (movie title + year [+ part], or
show + season + episode), never by content. Quality comes from the name (resolution,
source) and, when exiftool is installed, from the file itself (picture height,
length, via ffprobe or exiftool). Read-only.

Safety: a group is left for the user to decide (never auto-ticked) when the versions
look like different cuts (the names mention different editions, or their lengths
differ by more than a few minutes) or when the quality of a version is unknown.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections import defaultdict
from collections.abc import Callable

from ..drives import Drive
from ..media.parse import is_video, parse
from ..scanner import FileEntry, Progress, ScanControl
from .exact import DupFile, DupGroup, DupResult, collapse_hardlinks

EXTRAS_DIRS = {"extras", "featurettes", "behind the scenes", "deleted scenes", "trailers", "sample", "samples",
               "interviews", "shorts", "scenes", "other", "bonus", "specials"}
_EDITION = re.compile(r"(?i)\b(extended|director'?s[ ._-]?cut|final[ ._-]?cut|unrated|uncut|theatrical|"
                      r"special[ ._-]?edition|remastered|imax|ultimate[ ._-]?(?:cut|edition)|open[ ._-]?matte)\b")
_HEIGHT = {"4320p": 4320, "2160p": 2160, "1440p": 1440, "1080p": 1080, "1080i": 1080, "720p": 720,
           "576p": 576, "576i": 576, "480p": 480, "480i": 480, "360p": 360}
_SOURCE = [("Ultra HD Blu-ray", 6), ("Blu-ray", 5), ("Web", 4), ("HD-DVD", 4), ("TV", 3), ("HDTV", 3),
           ("Satellite", 3), ("Digital TV", 3), ("DVD", 2), ("VHS", 1), ("Telecine", 0), ("Telesync", 0),
           ("Camera", 0), ("HD Camera", 0), ("Workprint", 0)]
LENGTH_SLACK = 180.0   # seconds: more than 3 minutes apart (and over 3 %) looks like a different cut


def _norm(title: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", title.casefold().replace("&", "and"))


def _name_quality(path: str) -> dict:
    from guessit import guessit

    g = guessit(os.path.basename(path))
    other = g.get("other") or []
    other = [other] if isinstance(other, str) else other
    edition = g.get("edition") or ""
    edition = " ".join(edition) if isinstance(edition, list) else edition
    m = _EDITION.search(os.path.basename(path).replace(".", " "))
    return {"height": _HEIGHT.get(str(g.get("screen_size") or ""), 0),
            "source": str(g.get("source") or ""),
            "remux": "Remux" in other,
            "codec": str(g.get("video_codec") or ""),
            "edition": (edition or (m.group(1) if m else "")).replace(".", " ").title()}


def probe(paths: list[str]) -> dict[str, dict]:
    """Picture height and length from the file itself (read-only): ffprobe if installed, else exiftool."""
    if shutil.which("ffprobe"):
        from ..media.thumbs import probe as ffprobe

        return {p: info for p in paths if (info := ffprobe(p))}
    exe = shutil.which("exiftool")
    if not exe or not paths:
        return {}
    args = "\n".join(["-json", "-n", "-q", "-q", "-fast", "-charset", "filename=utf8", "-api", "LargeFileSupport=1",
                      "-ImageHeight", "-ImageWidth", "-Duration", *paths]) + "\n"
    try:
        r = subprocess.run([exe, "-@", "-"], input=args.encode(), capture_output=True, timeout=900)
        rows = json.loads(r.stdout.decode("utf-8", "replace") or "[]")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return {}
    out = {}
    for row in rows:
        h, dur = row.get("ImageHeight"), row.get("Duration")
        out[row.get("SourceFile", "")] = {"height": int(h) if isinstance(h, (int, float)) else 0,
                                          "duration": float(dur) if isinstance(dur, (int, float)) else 0.0}
    return out


def companion_subtitles(video: str) -> list[str]:
    """Subtitles that clearly belong to this video (named after it, or it's the only video in its
    folder), next to it or in a Subs/ folder. Read-only: only lists folders, never follows links."""
    from ..media.extras import SUB_DIRS, find_subtitles

    d = os.path.dirname(video)
    files_by_dir: dict[str, list[str]] = {}

    def add(folder: str, depth: int) -> None:
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        files_by_dir[folder] = [e.path for e in entries if e.is_file(follow_symlinks=False)]
        for e in entries:
            if e.is_dir(follow_symlinks=False) and (depth > 0 or e.name.lower() in SUB_DIRS) and depth < 2:
                add(e.path, depth + 1)

    add(d, 0)
    videos = [f for f in files_by_dir.get(d, []) if is_video(f)]
    if video not in videos:
        return []
    return [s.path for s in find_subtitles(videos, files_by_dir).get(video, [])]


def _key(path: str):
    g = parse(path)
    if g.kind == "personal" or g.is_sample or not g.title:
        return None
    if g.kind == "episode":
        if g.season is None or not g.episodes:
            return None
        return ("episode", _norm(g.title), g.season, tuple(g.episodes)), \
            f"{g.title} S{g.season:02d}E" + "-E".join(f"{e:02d}" for e in g.episodes), None
    return ("movie", _norm(g.title), g.part), f"{g.title}" + (f" ({g.year})" if g.year else "") + \
        (f" part {g.part}" if g.part else ""), g.year


def _source_rank(source: str, remux: bool) -> int:
    rank = next((r for name, r in _SOURCE if name.casefold() == source.casefold()), 1 if source else 0)
    return rank + (1 if remux else 0)


def _length(seconds: float) -> str:
    m = int(round(seconds / 60))
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


def find_versions(entries: list[FileEntry], drives: list[Drive], exclude: set[str] = frozenset(),
                  control: ScanControl | None = None, progress: Callable[[Progress], None] | None = None,
                  prober: Callable[[list[str]], dict[str, dict]] = probe) -> DupResult:
    control = control or ScanControl()
    result = DupResult(kind="versions")
    videos = [f for f in collapse_hardlinks([e for e in entries if e.path not in exclude and is_video(e.path)])
              if not ({p.casefold() for p in f.entry.relpath.split("/")[:-1]} & EXTRAS_DIRS)]
    prog = Progress(phase="Matching movie versions", total=len(videos))
    buckets: dict[tuple, list[tuple[DupFile, str, int | None]]] = defaultdict(list)
    for n, f in enumerate(videos):
        control.checkpoint()
        k = _key(f.path)
        if k:
            key, title, year = k
            buckets[key].append((f, title, year))
        if progress and n % 50 == 0:
            prog.files, prog.current, prog.done = n, f.path, n
            progress(prog)

    groups: list[list[tuple[DupFile, str, int | None]]] = []
    for key, items in buckets.items():
        if key[0] == "movie":
            by_year: dict[int | None, list] = defaultdict(list)
            for it in items:
                by_year[it[2]].append(it)
            years = [y for y in by_year if y is not None]
            if len(years) == 1 and None in by_year:  # "Movie.mkv" joins the only "Movie (1999)"
                by_year[years[0]] += by_year.pop(None)
            groups += [v for v in by_year.values() if len(v) > 1]
        elif len(items) > 1:
            groups.append(items)
    if not groups:
        return result

    probed = prober([f.path for g in groups for f, _, _ in g])
    for items in groups:
        files = []
        editions, lengths = set(), []
        for f, _, _ in items:
            q = _name_quality(f.path)
            p = probed.get(f.path, {})
            height = p.get("height") or q["height"]
            if p.get("duration"):
                lengths.append(p["duration"])
            editions.add(q["edition"])
            f.quality = (height, _source_rank(q["source"], q["remux"]))
            bits = [f"{height}p" if height else "", ("Remux" if q["remux"] else q["source"]), q["codec"],
                    _length(p["duration"]) if p.get("duration") else "", q["edition"]]
            f.details = " · ".join(b for b in bits if b) or "quality unknown"
            files.append(f)
        title = max((t for _, t, _ in items), key=len)
        files.sort(key=lambda f: (tuple(-x for x in f.quality), -f.entry.size, f.path))
        g = DupGroup(size=max(f.entry.size for f in files), full_hash="", files=files, kind="versions", title=title)
        if len(editions) > 1:
            g.auto_ok = False
            g.note = "Different editions (" + ", ".join(sorted(e or "standard" for e in editions)) + \
                "): check before removing one."
        elif len(lengths) > 1 and max(lengths) - min(lengths) > max(LENGTH_SLACK, 0.03 * max(lengths)):
            g.auto_ok = False
            g.note = f"Lengths differ ({_length(min(lengths))} to {_length(max(lengths))}): maybe a different cut."
        elif any(f.quality == (0, 0) for f in files):
            # e.g. a library copy renamed to "Title (Year).mkv": its name no longer says how good it is
            g.auto_ok = False
            g.note = "The quality of some versions is unknown" + ("" if probed else " (install exiftool to read it)") + \
                ": check before removing one."
        result.groups.append(g)
    result.groups.sort(key=lambda g: -g.wasted)
    return result
