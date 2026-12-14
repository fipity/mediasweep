"""Exact duplicate detection: size -> quick hash -> full hash.

Hard links (same device + inode) are one physical file, so they are never
duplicates of each other: each inode appears once in a group, with its other
link paths listed as `aliases`. Symlinks never reach this stage (the scanner
skips them). Copies on different drives are grouped together and keep their
drive UUID so the UI can label them.
"""

from __future__ import annotations

import os
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

from ..cache import HashCache
from ..drives import Drive
from ..hashing import full_hash, quick_hash
from ..scanner import DRIVE_GONE_ERRNOS, DriveGone, FileEntry, Progress, ScanControl, default_drive_present


@dataclass
class DupFile:
    entry: FileEntry
    aliases: list[str] = field(default_factory=list)  # other hard-link paths to the same inode
    quality: tuple = ()        # similar photos / movie versions: bigger is better ("Keep the best quality")
    details: str = ""          # e.g. "4032 × 3024" or "2160p · BluRay · 2 h 12 min"

    @property
    def path(self) -> str:
        return self.entry.path


@dataclass
class DupGroup:
    size: int
    full_hash: str
    files: list[DupFile]
    kind: str = "exact"        # "exact", "similar" (photos) or "versions" (same movie/episode)
    title: str = ""            # versions: "The Matrix (1999)"
    note: str = ""             # a warning shown with the group
    auto_ok: bool = True       # False: "Select duplicates" leaves this group for the user to decide

    @property
    def wasted(self) -> int:
        if self.kind == "exact":
            return self.size * (len(self.files) - 1)
        best = max(self.files, key=lambda f: (f.quality, -len(f.path)))
        return sum(f.entry.size for f in self.files) - best.entry.size

    @property
    def drive_uuids(self) -> set[str]:
        return {f.entry.drive_uuid for f in self.files}


@dataclass
class DupResult:
    groups: list[DupGroup] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)
    stale_drives: set[str] = field(default_factory=set)
    kind: str = "exact"
    similar: "DupResult | None" = None    # filled by the scan job when those searches are on
    versions: "DupResult | None" = None
    skipped: int = 0                      # similar: photos that couldn't be read or are too plain

    @property
    def total_wasted(self) -> int:
        return sum(g.wasted for g in self.groups)

    def is_stale(self, f: DupFile) -> bool:
        return f.entry.drive_uuid in self.stale_drives


def collapse_hardlinks(entries: list[FileEntry]) -> list[DupFile]:
    """One DupFile per (dev, inode); extra links become aliases. Keeps the shortest path as primary."""
    by_inode: dict[tuple[int, int], list[FileEntry]] = defaultdict(list)
    seen_paths: set[str] = set()
    for e in entries:
        if e.path in seen_paths:
            continue
        seen_paths.add(e.path)
        by_inode[e.inode_key].append(e)
    out = []
    for links in by_inode.values():
        links.sort(key=lambda e: (len(e.path), e.path))
        out.append(DupFile(entry=links[0], aliases=[e.path for e in links[1:]]))
    return out


def find_exact_duplicates(
    entries: list[FileEntry],
    drives: list[Drive],
    cache: HashCache | None = None,
    control: ScanControl | None = None,
    progress: Callable[[Progress], None] | None = None,
    drive_present: Callable[[Drive], bool] = default_drive_present,
    hasher_quick: Callable[[str, int], str] = quick_hash,
    hasher_full: Callable[..., str] = full_hash,
) -> DupResult:
    control = control or ScanControl()
    drives_by_uuid = {d.uuid: d for d in drives}
    result = DupResult()
    prog = Progress(phase="Quick check")
    last_report = [0.0]

    def report(path: str, throttle: bool = False) -> None:
        prog.current = path
        if progress:
            now = time.monotonic()
            if throttle and now - last_report[0] < 0.25:
                return
            last_report[0] = now
            progress(prog)

    def handle_error(f: DupFile, exc: OSError) -> None:
        drive = drives_by_uuid.get(f.entry.drive_uuid)
        if drive is not None and exc.errno in DRIVE_GONE_ERRNOS and not drive_present(drive):
            result.stale_drives.add(drive.uuid)
            if cache:
                cache.mark_stale(drive.uuid)
        else:
            result.errors.append((f.path, exc.strerror or str(exc)))

    # 1. Group by size, ignoring hard-link aliases.
    by_size: dict[int, list[DupFile]] = defaultdict(list)
    for f in collapse_hardlinks(entries):
        by_size[f.entry.size].append(f)
    candidates = [g for g in by_size.values() if len(g) > 1]

    def hashed(f: DupFile, kind: str) -> str | None:
        e = f.entry
        if e.drive_uuid in result.stale_drives:
            return None
        if cache:
            q, h = cache.lookup(e.drive_uuid, e.relpath, e.size, e.mtime_ns)
            cached = q if kind == "quick" else h
            if cached:
                return cached
        try:
            if kind == "quick":
                value = hasher_quick(e.path, e.size)
            elif hasher_full is full_hash:  # report bytes as they're read, so big files move the estimate
                def on_bytes(n: int, path=e.path) -> None:
                    prog.done += n
                    report(path, throttle=True)
                value = hasher_full(e.path, checkpoint=control.checkpoint, on_bytes=on_bytes)
            else:
                value = hasher_full(e.path, checkpoint=control.checkpoint)
            # Re-stat: if the file changed while we read it, don't trust (or cache) the hash.
            st = os.stat(e.path, follow_symlinks=False)
            if st.st_size != e.size or st.st_mtime_ns != e.mtime_ns:
                result.errors.append((e.path, "changed during scan"))
                return None
        except OSError as exc:
            handle_error(f, exc)
            return None
        if cache:
            if kind == "quick":
                cache.store(e.drive_uuid, e.relpath, e.size, e.mtime_ns, quick_hash=value)
            else:
                cache.store(e.drive_uuid, e.relpath, e.size, e.mtime_ns, full_hash=value)
        return value

    try:
        # 2. Quick hash of every candidate first (3 x 64 KB each), so the full read's size is known.
        prog.total = sum(len(g) for g in candidates)
        quick_groups: list[list[DupFile]] = []
        for size_group in candidates:
            by_quick: dict[str, list[DupFile]] = defaultdict(list)
            for f in size_group:
                control.checkpoint()
                report(f.path, throttle=True)
                q = hashed(f, "quick")
                prog.done += 1
                if q:
                    by_quick[q].append(f)
            quick_groups += [g for g in by_quick.values() if len(g) > 1]
        # 3. Full hash of the files whose quick hashes matched.
        prog.phase, prog.done = "Comparing contents", 0
        prog.total = sum(f.entry.size for g in quick_groups for f in g)
        for qgroup in quick_groups:
            by_full: dict[str, list[DupFile]] = defaultdict(list)
            for f in qgroup:
                control.checkpoint()
                report(f.path)
                start = prog.done
                h = hashed(f, "full")
                prog.done = start + f.entry.size
                if h:
                    by_full[h].append(f)
                    prog.files += 1
                    prog.bytes += f.entry.size
            for h, files in by_full.items():
                if len(files) > 1:
                    files.sort(key=lambda f: f.path)
                    result.groups.append(DupGroup(size=files[0].entry.size, full_hash=h, files=files))
    except DriveGone as exc:  # pragma: no cover - hashers raise OSError, kept for safety
        result.stale_drives.add(exc.drive.uuid)
    finally:
        if cache:
            cache.flush()

    # Files on a drive that vanished stay in their groups but are flagged stale
    # (see is_stale); the UI greys them out and they can never be selected.
    result.groups.sort(key=lambda g: g.wasted, reverse=True)
    return result
