"""Per-drive numbers for the Home dashboard, saved after each duplicate scan.

Read-only for the scanned drives: the summary is written to mediasweep's own cache
(~/.cache/mediasweep/drive-stats.json, 0600). It holds counts and byte totals only, plus
the scanned folders relative to their drive; no file names.
"""

from __future__ import annotations

import json
import os
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field

from . import paths
from . import applog
from .drives import Drive, drive_for_path

CATEGORIES = ("Photos", "Videos", "Music", "Documents", "Archives", "Other")
_EXT = {
    "Photos": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp", ".dng", ".cr2",
               ".cr3", ".crw", ".nef", ".nrw", ".arw", ".raf", ".orf", ".rw2", ".pef", ".srw", ".xmp"},
    "Videos": {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".wmv", ".mpg", ".mpeg", ".mts", ".m2ts", ".ts", ".3gp",
               ".webm", ".flv", ".vob", ".insv", ".lrv"},
    "Music": {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma", ".aiff", ".alac"},
    "Documents": {".pdf", ".doc", ".docx", ".odt", ".rtf", ".txt", ".md", ".xls", ".xlsx", ".ods", ".csv", ".ppt",
                  ".pptx", ".odp", ".epub", ".srt", ".ass", ".vtt"},
    "Archives": {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".zst", ".iso", ".dmg"},
}
_BY_EXT = {e: cat for cat, exts in _EXT.items() for e in exts}


def category(path: str) -> str:
    return _BY_EXT.get(os.path.splitext(path)[1].lower(), "Other")


@dataclass
class DriveStats:
    uuid: str
    label: str
    scanned_at: float
    files: int = 0
    bytes: int = 0
    categories: dict[str, int] = field(default_factory=dict)
    wasted: int = 0                 # bytes taken by extra copies of exact duplicates
    roots: list[str] = field(default_factory=list)  # scanned folders, relative to the drive ("." = all of it)
    scanned_with: list[str] = field(default_factory=list)  # UUIDs of every drive in that scan ([] = older file)

    @property
    def whole_drive(self) -> bool:
        return "." in self.roots


def summarise(entries, groups, roots: list[str], drives: list[Drive], now: float | None = None,
              skip: set[str] = frozenset()) -> dict[str, DriveStats]:
    """entries: FileEntry list from the scan; groups: exact DupGroups. One copy per group is the
    one you'd keep (the first listed); every other copy counts as wasted on the drive it's on."""
    now = time.time() if now is None else now
    by_uuid = {d.uuid: d for d in drives}
    out: dict[str, DriveStats] = {}
    for root in roots:
        d = drive_for_path(root, drives)
        if d is None or d.uuid in skip:
            continue
        st = out.setdefault(d.uuid, DriveStats(d.uuid, d.display_name, now))
        st.roots.append(os.path.relpath(os.path.abspath(root), d.mountpoint))
    cats: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for e in entries:
        st = out.get(e.drive_uuid)
        if st is None:
            continue
        st.files += 1
        st.bytes += e.size
        cats[e.drive_uuid][category(e.path)] += e.size
    for uuid, c in cats.items():
        out[uuid].categories = {k: c[k] for k in CATEGORIES if c.get(k)}
    for g in groups:
        if getattr(g, "kind", "exact") != "exact" or not g.files:
            continue
        for f in g.files[1:]:
            st = out.get(f.entry.drive_uuid)
            if st is not None:
                st.wasted += g.size
    together = sorted(out)
    for st in out.values():
        st.scanned_with = list(together)
        if st.uuid in by_uuid:
            st.label = by_uuid[st.uuid].display_name
    return out


class StatsStore:
    def __init__(self, path: str | None = None):
        self.path = path or str(paths.cache_dir() / "drive-stats.json")
        self.stats: dict[str, DriveStats] = {}
        self.load()

    def load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as fh:
                raw = json.load(fh)
            self.stats = {u: DriveStats(**v) for u, v in raw.items()}
        except FileNotFoundError:
            self.stats = {}
        except (OSError, ValueError, TypeError):
            self.stats = {}
            applog.warn("Home's drive numbers couldn't be read; they come back after the next scan", once="stats-load")

    def update(self, new: dict[str, DriveStats]) -> None:
        self.stats.update(new)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({u: asdict(s) for u, s in self.stats.items()}, fh)
        os.replace(tmp, self.path)

    def get(self, uuid: str) -> DriveStats | None:
        return self.stats.get(uuid)
