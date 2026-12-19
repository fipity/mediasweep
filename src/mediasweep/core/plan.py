"""A Plan is a list of proposed file moves/renames, shown in the preview before anything happens.

Every tool (renamer, sorter, move tool) builds a Plan; validate() marks problems
on each row; only ticked rows without problems are applied by core.executor.
"""

from __future__ import annotations

import os
import stat
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

from . import fsops
from .drives import Drive, drive_for_path
from .phones import PHONE_FSTYPES, gvfs_dir
from .fsnames import FAT32_MAX_FILE, family, name_key, name_problems

FREE_SPACE_MARGIN = 64 * 1024 * 1024  # leave some room on the target drive (at most this,


def _margin(drive: Drive) -> int:  # or 2% of a small drive)
    return min(FREE_SPACE_MARGIN, drive.size // 50)


@dataclass
class FileMove:
    src: str
    dst: str
    src_drive: Drive
    dst_drive: Drive
    size: int = 0
    mtime_ns: int = 0
    checked: bool = True
    problems: list[str] = field(default_factory=list)
    info: dict = field(default_factory=dict)  # tool-specific details shown in the preview
    blockers: list[str] = field(default_factory=list)  # tool-level reasons this row can't be applied
    group: str = ""                           # e.g. an event folder, for group-level ticking
    action: str = "move"                      # "move", "trash" (dst == src; goes to its drive's Trash), or
                                              # "remux" (info["embed"] subtitles written into a new copy at dst,
                                              # same folder; the original goes to the Trash), or
                                              # "copy" (verified copy to dst; the original stays: phone import)
                                              # "rmdir" (src = dst = an empty folder: info["leftovers"] go to the
                                              # Trash, then each of info["dirs"] is removed, deepest first)

    @property
    def cross_drive(self) -> bool:
        return self.src_drive.uuid != self.dst_drive.uuid

    @property
    def ok(self) -> bool:
        return not self.problems

    @property
    def dst_rel(self) -> str:
        return os.path.relpath(self.dst, self.dst_drive.mountpoint)

    @property
    def src_rel(self) -> str:
        return os.path.relpath(self.src, self.src_drive.mountpoint)


@dataclass
class Plan:
    kind: str     # "move", "rename", "sort", ...
    title: str
    moves: list[FileMove] = field(default_factory=list)
    # Folders to remove after the batch IF they are then empty (os.rmdir; undo recreates them).
    cleanup_dirs: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)  # tool-specific state (e.g. to rebuild the plan)

    def active(self) -> list[FileMove]:
        return [m for m in self.moves if m.checked and m.ok]

    @property
    def problem_count(self) -> int:
        return sum(1 for m in self.moves if m.problems)


class UnknownDrive(ValueError):
    pass


def make_move(src: str, dst: str, drives: list[Drive], **kw) -> FileMove:
    src, dst = os.path.abspath(src), os.path.abspath(dst)
    sd, dd = drive_for_path(src, drives), drive_for_path(dst, drives)
    if sd is None or dd is None:
        raise UnknownDrive(f"Not on a known drive: {src if sd is None else dst}")
    try:
        st = os.lstat(src)
        size, mtime = st.st_size, st.st_mtime_ns
    except OSError:
        size, mtime = 0, 0
    return FileMove(src, dst, sd, dd, size, mtime, **kw)


class _Listing:
    """Cached, case-aware view of directory contents for clash checks."""

    def __init__(self):
        self._cache: dict[tuple[str, str], set[str] | None] = {}

    def keys(self, directory: str, fam: str) -> set[str] | None:
        k = (directory, fam)
        if k not in self._cache:
            try:
                self._cache[k] = {name_key(n, fam) for n in os.listdir(directory)}
            except FileNotFoundError:
                self._cache[k] = None
            except NotADirectoryError:
                self._cache[k] = {"\0not-a-dir"}
        return self._cache[k]

    def exists(self, path: str, fam: str) -> bool:
        keys = self.keys(os.path.dirname(path), fam)
        return bool(keys) and name_key(os.path.basename(path), fam) in keys


def _parent_problem(path: str, stop: str) -> str | None:
    """A folder on the way to `path` exists but is a file."""
    d = os.path.dirname(path)
    while len(d) > len(stop):
        if os.path.lexists(d):
            return None if os.path.isdir(d) and not os.path.islink(d) else f"'{os.path.basename(d)}' is a file, not a folder"
        d = os.path.dirname(d)
    return None


PHONE_REFUSED = "Folders on a phone are never removed (phones are only copied from)"


def on_phone(m: FileMove) -> bool:
    """A phone row, also one added as a plain folder (gvfs lies on the system disk as far as lsblk knows)."""
    g = os.path.normpath(gvfs_dir()).rstrip("/") + "/"
    return m.src_drive.fstype in PHONE_FSTYPES or (m.src.rstrip("/") + "/").startswith(g)


def _rmdir_problems(m: FileMove) -> list[str]:
    """An empty folder row: still a real folder, and every folder that changes is writable."""
    if on_phone(m):
        return [PHONE_REFUSED]
    try:
        st = os.lstat(m.src)
    except OSError:
        return ["The folder is missing"]
    if stat.S_ISLNK(st.st_mode):
        return ["Is a symlink (left alone)"]
    if not stat.S_ISDIR(st.st_mode):
        return ["Not a folder"]
    if any(fsops.locked_folder(p) for p in [*m.info.get("dirs", [m.src]), *m.info.get("leftovers", [])]):
        return [fsops.READ_ONLY_FOLDER]
    return []


def _folder_trash_problems(m: FileMove) -> list[str]:
    """A whole folder going to the Trash (Space page). What's inside is checked again just before the move."""
    if on_phone(m):
        return [PHONE_REFUSED]
    try:
        st = os.lstat(m.src)
    except OSError:
        return ["The folder is missing"]
    if stat.S_ISLNK(st.st_mode):
        return ["Is a symlink (left alone)"]
    if not stat.S_ISDIR(st.st_mode):
        return ["Not a folder"]
    if fsops.locked_folder(m.src):
        return [fsops.READ_ONLY_FOLDER]
    return []


def validate(plan: Plan, free_space: Callable[[Drive], int | None] = lambda d: d.free_bytes()) -> Plan:
    listing = _Listing()
    for m in plan.moves:
        m.problems = list(m.blockers)
        if m.blockers:
            continue
        if m.action == "rmdir":
            m.problems += _rmdir_problems(m)
            continue
        if m.action == "trash" and "folder" in m.info:
            m.problems += _folder_trash_problems(m)
            continue
        fam = family(m.dst_drive.fstype)
        try:
            st = os.lstat(m.src)
        except OSError:
            m.problems.append("The original file is missing")
            continue
        if stat.S_ISLNK(st.st_mode):
            m.problems.append("Is a symlink (left alone)")
            continue
        if not stat.S_ISREG(st.st_mode):
            m.problems.append("Not a regular file")
            continue
        if m.mtime_ns and (st.st_size != m.size or st.st_mtime_ns != m.mtime_ns):
            m.problems.append("Changed since the preview was made; refresh")
            continue
        m.size, m.mtime_ns = st.st_size, st.st_mtime_ns
        if (m.src_drive.fstype in PHONE_FSTYPES and m.action != "copy") or m.dst_drive.fstype in PHONE_FSTYPES:
            m.problems.append("Files on a phone are only ever copied off it")
            continue
        if m.action != "copy" and fsops.locked_folder(m.src):   # a copy leaves the original where it is
            m.problems.append(fsops.READ_ONLY_FOLDER)
            continue
        if m.action == "trash":
            continue
        if m.action == "remux":
            if fam == "vfat" and m.size > FAT32_MAX_FILE - 64 * 1024 * 1024:
                m.problems.append("Too big for a FAT32 drive (4 GB limit)")
            if m.dst != m.src:
                m.problems += name_problems(m.dst_rel, fam)
                if listing.exists(m.dst, fam):
                    m.problems.append("A file with this name already exists there")
            continue
        if m.src == m.dst:
            m.problems.append("Already in place")
            continue
        m.problems += name_problems(m.dst_rel, fam)
        if fam == "vfat" and m.size > FAT32_MAX_FILE:
            m.problems.append("Too big for a FAT32 drive (4 GB limit)")
        same_file = (os.path.dirname(m.src) == os.path.dirname(m.dst) and not m.cross_drive
                     and name_key(os.path.basename(m.src), fam) == name_key(os.path.basename(m.dst), fam))
        if not same_file and listing.exists(m.dst, fam):
            m.problems.append("A file with this name already exists there")
        p = _parent_problem(m.dst, m.dst_drive.mountpoint)
        if p:
            m.problems.append(p)
        elif fsops.locked_destination(m.dst):
            m.problems.append(fsops.READ_ONLY_DESTINATION)

    # Clashes inside the batch (only rows that would actually be applied).
    def full_key(m: FileMove) -> tuple[str, str]:
        fam = family(m.dst_drive.fstype)
        return m.dst_drive.uuid, "/".join(name_key(p, fam) for p in m.dst_rel.split("/"))

    sources = {(m.src_drive.uuid, m.src) for m in plan.moves if m.checked}
    seen: dict[tuple[str, str], FileMove] = {}
    for m in plan.moves:
        if not (m.checked and m.ok) or m.action in ("trash", "rmdir"):
            continue
        k = full_key(m)
        if k in seen:
            m.problems.append(f"Another file in this batch is also going to {os.path.basename(m.dst)}")
            continue
        seen[k] = m
        if (m.dst_drive.uuid, m.dst) in sources and m.dst != m.src:
            m.problems.append("The new name belongs to another file in this batch; do it in two steps")

    # Free space for copies to other drives, and for re-written videos (their originals stay in the Trash).
    need: dict[str, int] = defaultdict(int)
    for m in plan.moves:
        if not (m.checked and m.ok and (m.cross_drive or m.action == "remux")):
            continue
        free = free_space(m.dst_drive)
        need[m.dst_drive.uuid] += m.size
        if free is not None and need[m.dst_drive.uuid] > free - _margin(m.dst_drive):
            m.problems.append(f"Not enough free space on {m.dst_drive.display_name}"
                              + (" (originals stay in its Trash until you empty it)" if m.action == "remux" else ""))
            need[m.dst_drive.uuid] -= m.size
    return plan
