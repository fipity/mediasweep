"""Move a duplicate selection to the Trash, safely.

1. plan_trash(): re-validates the selection with the last-copy guard, works out
   per-drive counts and space freed, and checks every drive has a usable Trash.
   Nothing is changed.
2. run_trash(): just before each file, re-checks that a kept copy in its group
   still exists unchanged and that the file itself hasn't changed since the scan,
   then trashes it. Every step is written to the history first.
3. restore_batch(): puts a batch back where it came from, never overwriting.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass, field

from .. import fsops
from ..drives import Drive
from ..history import DONE, FAILED, PENDING, SKIPPED, History
from ..scanner import Cancelled, ScanControl
from ..trash import Trasher, TrashError
from .exact import DupFile, DupGroup
from .rules import kept_available, validate_selection


@dataclass
class TrashItem:
    group: DupGroup
    file: DupFile
    paths: list[str]   # the file plus any hard links to the same data found by the scan
    freed: int         # 0 when other hard links outside the selection keep the data alive
    with_video: str | None = None  # a subtitle: only trashed if this video was

    @property
    def drive_uuid(self) -> str:
        return self.file.entry.drive_uuid


@dataclass
class DriveSummary:
    uuid: str
    name: str
    files: int = 0
    freed: int = 0
    trash_dir: str = ""       # for people: "your home Trash" or the folder
    problem: str | None = None
    trash_path: str = ""      # the real Trash folder (contains files/ and info/)
    fstype: str = ""
    free_now: int | None = None

    @property
    def free_after_empty(self) -> int | None:
        """Free space once the Trash is emptied, counting only this batch."""
        return None if self.free_now is None else self.free_now + self.freed


@dataclass
class SpaceAfter:
    """One drive after trashing: the space only comes back when its Trash is emptied."""
    uuid: str
    name: str
    trash_dir: str            # for people
    files: int = 0            # moved by this batch
    freed: int = 0            # by this batch, once emptied
    free_now: int | None = None
    in_trash: int | None = None   # everything in that Trash now, earlier trashings included

    @property
    def earlier(self) -> int:
        return max(0, (self.in_trash or 0) - self.freed)

    @property
    def free_after_empty(self) -> int | None:
        if self.free_now is None:
            return None
        return self.free_now + max(self.freed, self.in_trash or 0)


@dataclass
class TrashPlan:
    items: list[TrashItem] = field(default_factory=list)
    drives: dict[str, DriveSummary] = field(default_factory=dict)
    blocked: list[TrashItem] = field(default_factory=list)  # on a drive whose Trash can't be used
    locked: list[TrashItem] = field(default_factory=list)   # in a read-only folder: left where they are
    locked_dirs: list[str] = field(default_factory=list)    # those folders, as found when planning

    @property
    def locked_files(self) -> int:
        return sum(len(i.paths) for i in self.locked)

    @property
    def total_files(self) -> int:
        return sum(len(i.paths) for i in self.items)

    @property
    def total_freed(self) -> int:
        return sum(i.freed for i in self.items)


@dataclass
class TrashReport:
    batch_id: int
    trashed: int = 0
    freed: int = 0
    skipped: list[tuple[str, str]] = field(default_factory=list)
    trashed_paths: set[str] = field(default_factory=set)
    log_path: str | None = None
    cancelled: bool = False
    space: dict[str, SpaceAfter] = field(default_factory=dict)   # drive uuid -> space summary


def _freed_if_trashed(f: DupFile) -> int:
    try:
        nlink = os.lstat(f.path).st_nlink
    except OSError:
        nlink = 1 + len(f.aliases)
    return f.entry.size if nlink <= 1 + len(f.aliases) else 0


def _unchanged(f: DupFile) -> bool:
    """Still a regular file with the size and mtime we hashed. (Inode numbers are not
    compared: FAT/exFAT invent them and they can change between mounts.)"""
    try:
        st = os.lstat(f.path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size == f.entry.size and st.st_mtime_ns == f.entry.mtime_ns


def plan_trash(groups: list[DupGroup], selected: set[str], drives: list[Drive],
               stale: set[str] = frozenset(), trasher: Trasher | None = None) -> TrashPlan:
    trasher = trasher or Trasher()
    by_uuid = {d.uuid: d for d in drives}
    plan = TrashPlan()
    for g in groups:
        chosen = [f for f in g.files if f.path in selected]
        if not chosen:
            continue
        validate_selection(g, selected, stale)  # raises LastCopyError: never every copy
        for f in chosen:
            item = TrashItem(g, f, [f.path, *f.aliases], _freed_if_trashed(f))
            uuid = f.entry.drive_uuid
            summ = plan.drives.get(uuid)
            if summ is None:
                d = by_uuid.get(uuid)
                summ = DriveSummary(uuid, d.display_name if d else uuid, fstype=d.fstype if d else "")
                summ.problem = trasher.check_writable(f.path, folder=False)   # each file's folder: below
                if summ.problem is None:
                    loc = trasher.location_for(f.path)
                    summ.trash_dir = "your home Trash" if loc.is_home else loc.trash_dir
                    summ.trash_path = loc.trash_dir
                    summ.free_now = d.free_bytes() if d else None
                plan.drives[uuid] = summ
            if summ.problem:
                plan.blocked.append(item)
                continue
            locked = {d for d in map(fsops.locked_folder, item.paths) if d}
            if locked:
                plan.locked.append(item)       # its subtitles stay too: they only go with their video
                plan.locked_dirs = sorted(locked.union(plan.locked_dirs))
                continue
            summ.files += len(item.paths)
            summ.freed += item.freed
            plan.items.append(item)
            if g.kind == "versions":  # the lower-quality movie's own subtitles go with it
                for sub in _subtitle_items(g, f, by_uuid.get(uuid)):
                    d = fsops.locked_folder(sub.file.path)
                    if d:
                        plan.locked.append(sub)
                        plan.locked_dirs = sorted({d, *plan.locked_dirs})
                        continue
                    summ.files += 1
                    summ.freed += sub.freed
                    plan.items.append(sub)
    return plan


def _subtitle_items(g: DupGroup, video: DupFile, drive: Drive | None) -> list[TrashItem]:
    from ..scanner import FileEntry
    from .versions import companion_subtitles

    if drive is None:
        return []
    kept = {f.path for f in g.files if f is not video}
    out = []
    for p in companion_subtitles(video.path):
        if p in kept:
            continue
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        e = FileEntry(video.entry.drive_uuid, os.path.relpath(p, drive.mountpoint), p, st.st_size,
                      st.st_mtime_ns, st.st_dev, st.st_ino, st.st_nlink)
        out.append(TrashItem(g, DupFile(e), [p], st.st_size if st.st_nlink <= 1 else 0, with_video=video.path))
    return out


def run_trash(plan: TrashPlan, selected: set[str], drives: list[Drive], history: History,
              stale: set[str] = frozenset(), trasher: Trasher | None = None,
              control: ScanControl | None = None,
              progress: Callable[[int, int, str], None] | None = None, what: str = "duplicate") -> TrashReport:
    trasher = trasher or Trasher()
    control = control or ScanControl()
    by_uuid = {d.uuid: d for d in drives}
    total = plan.total_files
    batch = history.start_batch("trash", f"Trash {total} {what} file{'s' if total != 1 else ''}")
    report = TrashReport(batch_id=batch, log_path=history.batch(batch).log_path)
    seq = 0
    done_paths: set[str] = set()

    try:
        for item in plan.items:
            control.checkpoint()
            g, f = item.group, item.file
            drive = by_uuid.get(item.drive_uuid)
            label = drive.display_name if drive else item.drive_uuid
            mount = drive.mountpoint if drive else ""

            def record(path: str, status: str, error: str | None = None) -> int:
                nonlocal seq
                seq += 1
                rel = os.path.relpath(path, mount) if mount else path
                op = history.add_op(batch, seq, "trash", item.drive_uuid, label, rel, f.entry.size)
                if status != PENDING:
                    history.finish_op(op, status, error=error)
                return op

            def skip(reason: str) -> None:
                for p in item.paths:
                    record(p, SKIPPED, reason)
                    report.skipped.append((p, reason))

            if item.with_video and item.with_video not in done_paths:
                skip("Its video wasn't moved to the Trash")
                continue
            # Re-check the guard against what has actually been trashed so far.
            try:
                validate_selection(g, selected, stale)
            except ValueError as exc:
                skip(str(exc))
                continue
            keepers = [k for k in kept_available(g, selected, stale) if _unchanged(k)]
            if not keepers:
                skip("No kept copy in this group could be verified (missing or changed since the scan)")
                continue
            if drive is None or item.drive_uuid in stale:
                skip("Drive is no longer connected")
                continue
            if not _unchanged(f):
                skip("File changed or moved since the scan")
                continue
            try:
                primary_inode = (os.lstat(f.path).st_dev, os.lstat(f.path).st_ino)
            except OSError as exc:
                skip(exc.strerror or str(exc))
                continue

            for i, path in enumerate(item.paths):
                control.checkpoint()
                if progress:
                    progress(report.trashed, total, path)
                op = record(path, PENDING)
                try:
                    st = os.lstat(path)
                    if (st.st_dev, st.st_ino) != primary_inode:
                        raise TrashError(0, "Hard link no longer points to the same data")
                    t = trasher.trash(path)
                except (OSError, TrashError) as exc:
                    msg = exc.strerror or str(exc)
                    if exc.errno in (errno.EACCES, errno.EPERM) and fsops.locked_folder(path):
                        msg = fsops.READ_ONLY_FOLDER     # made read-only since the plan (e.g. Windows customised it)
                    history.finish_op(op, FAILED, error=msg)
                    report.skipped.append((path, msg))
                    continue
                freed = item.freed if i == len(item.paths) - 1 else 0
                history.finish_op(op, DONE,
                                  dst_rel=os.path.relpath(t.trashed_path, mount),
                                  info_rel=os.path.relpath(t.info_path, mount),
                                  freed=freed)
                report.trashed += 1
                report.freed += freed
                done_paths.add(path)
                summ = plan.drives.get(item.drive_uuid)
                sp = report.space.get(item.drive_uuid)
                if sp is None:
                    sp = report.space[item.drive_uuid] = SpaceAfter(
                        item.drive_uuid, label, summ.trash_dir if summ else "the Trash")
                sp.files += 1
                sp.freed += freed
            if f.path in done_paths:
                report.trashed_paths.add(f.path)
    except Cancelled:
        report.cancelled = True
    finally:
        history.finish_batch(batch)
    for uuid, sp in report.space.items():   # read-only look at each drive afterwards
        drive = by_uuid.get(uuid)
        sp.free_now = drive.free_bytes() if drive else None
        summ = plan.drives.get(uuid)
        if summ and summ.trash_path:
            sp.in_trash = trash_size(summ.trash_path)
    return report


def trash_size(trash_dir: str) -> int | None:
    """Bytes held in a Trash folder's files/ (symlinks not followed, hard links counted once)."""
    seen: set[tuple[int, int]] = set()
    total = 0
    stack = [os.path.join(trash_dir, "files")]
    try:
        while stack:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    st = e.stat(follow_symlinks=False)
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    elif (st.st_dev, st.st_ino) not in seen:
                        seen.add((st.st_dev, st.st_ino))
                        total += st.st_size
    except FileNotFoundError:
        return total
    except OSError:
        return None
    return total


def restore_batch(history: History, batch_id: int, drives: list[Drive],
                  trasher: Trasher | None = None, op_ids: set[int] | None = None):
    """Put a trash batch back. (Same engine as every other undo.)"""
    from ..executor import undo_batch

    rep = undo_batch(history, batch_id, drives, trasher, op_ids)
    rep.restored = rep.undone
    return rep


def recover_interrupted(history: History, drives: list[Drive], trasher: Trasher | None = None) -> int:
    from ..executor import recover_interrupted as recover

    return recover(history, drives, trasher)
