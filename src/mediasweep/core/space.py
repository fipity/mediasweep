"""Space: what takes the room on a drive. One read-only look gives per-folder totals, the big files, and what may be
ticked; the Space page draws it and sends ticked folders and files to the Trash through the executor.

Sizes are space on disk (st_blocks), so sparse files count what they use. Hard links: every folder counts the
files inside it (each inode once per folder), the drive counts each inode once, and freed_bytes() only counts an
inode when every link to it goes. Symlinks are never followed; other filesystems mounted inside are not entered.
Files under MIN_LISTED are only added to their folder's totals, which keeps a million-file drive small in memory.
"""

from __future__ import annotations

import os
import stat
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from .cache import HashCache
from .config import Config
from .drives import Drive, drive_for_path
from .emptydirs import never_offered
from .phones import PHONE_FSTYPES, gvfs_dir
from .plan import Plan, make_move
from .photos.sorter import ProjectCheck
from .scanner import (ALWAYS_SKIP_DIRS, Progress, ScanControl, default_drive_present, excludes_for_root,
                      is_excluded, normalise_roots)
from .scanstats import CATEGORIES, StatsStore, category

MIN_LISTED = 1 << 20
REBUILDABLE = {".cache", "node_modules", ".venv"}
PROTECTED = "Protected: open it to pick files"
HIDDEN = "Hidden"
EXCLUDED = "Excluded from scans"
MOUNTED = "Another drive is mounted inside"
UNREADABLE = "Couldn't be read"
WHOLE_ONLY = "Part of a folder programs rebuild: tick that whole folder instead"
PROGRESS_EVERY = 256
COPY, NO_COPY, UNKNOWN = 1, 2, 0

# Indirection so tests can fake a drive vanishing or another filesystem mounted inside without patching os itself.
_scandir = os.scandir
_lstat = os.lstat


def disk_size(st: os.stat_result) -> int:
    blocks = getattr(st, "st_blocks", None)
    return blocks * 512 if blocks is not None else st.st_size


@dataclass
class Folder:
    id: int
    parent: int
    path: str
    drive: Drive
    bytes: int = 0
    files: int = 0
    cats: dict[str, int] = field(default_factory=dict)
    newest_ns: int = 0
    end: int = 0                  # ids id..end are this folder and everything below it
    small_bytes: int = 0          # files under MIN_LISTED directly inside
    small_files: int = 0
    why_not: str = ""             # "" = may be ticked as a whole
    unreadable: int = 0           # unreadable folders at or below this one
    files_tickable: bool = True   # False inside hidden, excluded and rebuildable folders
    linked_bytes: int = 0         # bytes of hard-linked inodes counted in .bytes (each once)
    newest_stale: bool = False    # something trashed since the look may have been the newest file below
    copy_bytes: int = 0           # files with a copy found elsewhere (duplicate scan)
    no_copy_bytes: int = 0        # files the duplicate scan found no copy of
    children: list[int] = field(default_factory=list)

    @property
    def name(self) -> str:
        return os.path.basename(self.path) or self.path


@dataclass
class SpaceFile:
    path: str
    size: int
    mtime_ns: int
    folder: int
    mark: int = UNKNOWN


class _Gone(Exception):
    pass


class SpaceResult:
    def __init__(self) -> None:
        self.folders: list[Folder] = []
        self.roots: list[int] = []
        self.stale_drives: set[str] = set()
        self.errors: list[tuple[str, str]] = []
        self.looked = 0
        self.by_path: dict[str, int] = {}
        self.copies: CopyIndex | None = None     # what the duplicate scan knows (set by whoever looked)
        self.space: dict[str, tuple[int | None, int]] = {}   # per drive: free now, already in its Trash
        # files >= MIN_LISTED
        self.f_size = np.zeros(0, np.int64)
        self.f_mtime = np.zeros(0, np.int64)
        self.f_folder = np.zeros(0, np.int32)
        self.f_name: list[str] = []
        self.f_mark = np.zeros(0, np.int8)
        self.f_gone = np.zeros(0, bool)          # trashed since the look (forget)
        # files with a copy elsewhere (any size): folder, size, name, which hash (index into c_hashes)
        self.c_folder = np.zeros(0, np.int32)
        self.c_size = np.zeros(0, np.int64)
        self.c_name: list[str] = []
        self.c_hash = np.zeros(0, np.int32)
        self.c_hashes: list[str] = []
        self.c_gone = np.zeros(0, bool)
        # every hard-linked file (any size): device, inode, link count, size, folder
        self.l_dev = np.zeros(0, np.int64)
        self.l_ino = np.zeros(0, np.uint64)
        self.l_nlink = np.zeros(0, np.int64)
        self.l_size = np.zeros(0, np.int64)
        self.l_folder = np.zeros(0, np.int32)
        self.l_name: list[str] = []
        self.l_gone = np.zeros(0, bool)

    # --- queries ---------------------------------------------------------------------------------------------

    def children(self, fid: int) -> list[Folder]:
        return sorted((self.folders[c] for c in self.folders[fid].children), key=lambda f: (-f.bytes, f.path))

    def _files(self, mask: np.ndarray, n: int | None = None) -> list[SpaceFile]:
        if len(self.f_gone) == len(mask):
            mask = mask & ~self.f_gone
        idx = np.nonzero(mask)[0]
        order = idx[np.lexsort((idx, -self.f_size[idx]))]
        if n is not None:
            order = order[:n]
        return [SpaceFile(os.path.join(self.folders[int(self.f_folder[i])].path, self.f_name[i]),
                          int(self.f_size[i]), int(self.f_mtime[i]), int(self.f_folder[i]), int(self.f_mark[i]))
                for i in order]

    def files_in(self, fid: int) -> list[SpaceFile]:
        return self._files(self.f_folder == fid)

    def biggest_files(self, fid: int, n: int = 200) -> list[SpaceFile]:
        if not self.folders:
            return []
        f = self.folders[fid]
        return self._files((self.f_folder >= f.id) & (self.f_folder <= f.end), n)

    def file_why_not(self, f: SpaceFile) -> str:
        """Why a listed file can't be ticked on its own, or ""."""
        folder = self.folders[f.folder]
        if not folder.files_tickable:
            return folder.why_not if folder.why_not in (HIDDEN, EXCLUDED) else WHOLE_ONLY
        if os.path.basename(f.path).startswith("."):
            return HIDDEN
        return ""

    def find(self, path: str) -> Folder | SpaceFile | None:
        path = os.path.normpath(path)
        fid = self.by_path.get(path)
        if fid is not None:
            return self.folders[fid]
        parent = self.by_path.get(os.path.dirname(path))
        if parent is None:
            return None
        name = os.path.basename(path)
        for i in np.nonzero(self.f_folder == parent)[0]:
            if self.f_name[i] == name and not (len(self.f_gone) and self.f_gone[i]):
                return SpaceFile(path, int(self.f_size[i]), int(self.f_mtime[i]), parent, int(self.f_mark[i]))
        return None

    def _ranges(self, paths: list[str]) -> tuple[list[tuple[int, int]], list[str]]:
        """Ticked folders as id ranges (nested ones dropped) and ticked files not inside them."""
        ranges, files = [], []
        for p in paths:
            hit = self.find(p)
            if isinstance(hit, Folder):
                ranges.append((hit.id, hit.end))
            elif hit is not None:
                files.append(os.path.normpath(p))
        ranges.sort()
        merged: list[tuple[int, int]] = []
        for lo, hi in ranges:
            if merged and lo <= merged[-1][1]:
                continue        # inside a folder already ticked
            merged.append((lo, hi))

        def covered(fid: int) -> bool:
            return any(lo <= fid <= hi for lo, hi in merged)
        files = [p for p in dict.fromkeys(files) if not covered(self.by_path[os.path.dirname(p)])]
        return merged, files

    def _entry(self, folder_col: np.ndarray, names: list[str], path: str) -> int | None:
        """Index of a file in one of the column sets, by its folder and name."""
        fid = self.by_path.get(os.path.dirname(path))
        if fid is None:
            return None
        name = os.path.basename(path)
        return next((int(i) for i in np.nonzero(folder_col == fid)[0] if names[i] == name), None)

    def freed_bytes(self, paths: list[str]) -> int:
        """Space the Trash would hold once emptied if these went: a hard-linked file only counts when every link
        to it goes (its link count says how many there are, also outside what was looked at). Vectorised: it runs
        on every tick."""
        ranges, files = self._ranges(paths)
        total = sum(max(0, self.folders[lo].bytes - self.folders[lo].linked_bytes) for lo, _hi in ranges)
        inside = _in_ranges(self.l_folder, ranges)
        for p in files:
            i = self._entry(self.l_folder, self.l_name, p)
            if i is not None:
                inside[i] = True
                continue
            hit = self.find(p)
            total += hit.size if hit is not None else self._small_file_size(p)
        if len(self.l_gone) == len(inside):
            inside &= ~self.l_gone
        if inside.any():
            dev, ino = self.l_dev[inside], self.l_ino[inside]
            size, nlink = self.l_size[inside], self.l_nlink[inside]
            order = np.lexsort((ino, dev))
            dev, ino, size, nlink = dev[order], ino[order], size[order], nlink[order]
            starts = np.r_[True, (dev[1:] != dev[:-1]) | (ino[1:] != ino[:-1])]
            first = np.nonzero(starts)[0]
            counts = np.diff(np.r_[first, len(dev)])
            total += int(size[first][counts >= nlink[first]].sum())
        return total

    def forget(self, paths: list[str]) -> None:
        """Take trashed folders and files out of the totals, so the review can go on without looking again.
        Hard-linked files are taken off as counted in each folder, which can leave a little behind. A folder whose
        newest file may have gone gets its newest change from the disk when it's next ticked (newest_stale)."""
        for name, col in (("f_gone", self.f_size), ("l_gone", self.l_size), ("c_gone", self.c_size)):
            if len(getattr(self, name)) != len(col):
                setattr(self, name, np.zeros(len(col), bool))
        for p in paths:
            p = os.path.normpath(p)
            hit = self.find(p)
            if isinstance(hit, Folder):
                gone = (hit.bytes, hit.files, dict(hit.cats), hit.copy_bytes, hit.no_copy_bytes, hit.unreadable,
                        hit.linked_bytes, hit.newest_ns)
                for name, col in (("f_gone", self.f_folder), ("l_gone", self.l_folder), ("c_gone", self.c_folder)):
                    getattr(self, name)[(col >= hit.id) & (col <= hit.end)] = True
                for f in self.folders[hit.id:hit.end + 1]:
                    self.by_path.pop(f.path, None)
                if hit.parent >= 0:
                    self.folders[hit.parent].children.remove(hit.id)
                else:
                    self.roots.remove(hit.id)
                fid = hit.parent
            elif isinstance(hit, SpaceFile):
                i = self._entry(self.f_folder, self.f_name, p)
                if i is not None:
                    self.f_gone[i] = True
                li = self._entry(self.l_folder, self.l_name, p)
                if li is not None:
                    self.l_gone[li] = True
                ci = self._entry(self.c_folder, self.c_name, p)
                if ci is not None:
                    self.c_gone[ci] = True
                gone = (hit.size, 1, {category(hit.path): hit.size}, hit.size if hit.mark == COPY else 0,
                        hit.size if hit.mark == NO_COPY else 0, 0, hit.size if li is not None else 0, hit.mtime_ns)
                fid = hit.folder
            else:
                continue
            size, files, cats, copy, no_copy, unreadable, linked, newest = gone
            while fid >= 0:
                f = self.folders[fid]
                f.bytes = max(0, f.bytes - size)
                f.files = max(0, f.files - files)
                f.copy_bytes = max(0, f.copy_bytes - copy)
                f.no_copy_bytes = max(0, f.no_copy_bytes - no_copy)
                f.unreadable = max(0, f.unreadable - unreadable)
                f.linked_bytes = max(0, f.linked_bytes - linked)
                if newest >= f.newest_ns:
                    f.newest_stale = True
                for k, v in cats.items():
                    f.cats[k] = max(0, f.cats.get(k, 0) - v)
                fid = f.parent
        if self.copies is not None:
            self.copies.forget(paths)

    def only_copy_bytes(self, paths: list[str]) -> int:
        """Bytes among these with no copy found: the scan's no-copy files, plus files whose every remaining copy is
        also going (both copies ticked is no copy left; a copy trashed earlier is no copy either)."""
        ranges, files = self._ranges(paths)
        fileset = set(files)
        total = sum(self.folders[lo].no_copy_bytes for lo, _hi in ranges)
        for p in files:
            hit = self.find(p)
            if isinstance(hit, SpaceFile) and hit.mark == NO_COPY:
                total += hit.size
        if self.copies is None or not len(self.c_size):
            return total
        going = _in_ranges(self.c_folder, ranges)
        for p in files:
            i = self._entry(self.c_folder, self.c_name, p)
            if i is not None:
                going[i] = True
        if len(self.c_gone) == len(going):
            going &= ~self.c_gone
        if not going.any():
            return total
        lo = np.array([r[0] for r in ranges], np.int64)
        hi = np.array([r[1] for r in ranges], np.int64)

        def is_going(p: str) -> bool:
            if p in fileset:
                return True
            fid = self.by_path.get(os.path.dirname(p))
            if fid is None or not len(lo):
                return False
            k = int(np.searchsorted(lo, fid, side="right")) - 1
            return k >= 0 and fid <= hi[k]
        sums = np.bincount(self.c_hash[going], weights=self.c_size[going].astype(np.float64))
        for g in np.nonzero(sums)[0]:
            alive = self.copies.alive(self.c_hashes[g])
            if all(is_going(p) for p in alive):
                total += int(round(sums[g]))
        return total

    @staticmethod
    def _small_file_size(path: str) -> int:
        try:
            st = os.lstat(path)
        except OSError:
            return 0
        return disk_size(st) if st.st_nlink <= 1 else 0


# ---------------------------------------------------------------------------------------------------------------

def look_space(roots: list[str], drives: list[Drive], config: Config, *, control: ScanControl | None = None,
               progress: Callable[[Progress], None] | None = None, copies: "CopyIndex | None" = None,
               drive_present: Callable[[Drive], bool] = default_drive_present) -> SpaceResult:
    control = control or ScanControl()
    res = SpaceResult()
    res.copies = copies
    protected = {os.path.normpath(p) for p in never_offered(list(roots), drives, config)}
    keep_inside = _protected_places(config, {d.uuid: d for d in drives})
    in_project = ProjectCheck([d.mountpoint for d in drives])
    gvfs = os.path.normpath(gvfs_dir())
    prog = Progress(phase="Looking at sizes")
    cols = _Columns(copies)

    walk = []
    for root in normalise_roots(roots):
        drive = drive_for_path(root, drives)
        if drive is None or drive.fstype in PHONE_FSTYPES or _under(root, gvfs):
            continue    # not a known drive, or a phone (never walked)
        walk.append((drive.uuid, root, drive))
    walk.sort(key=lambda t: t[0])    # one drive's roots side by side, so a drive that goes away drops them all

    drive_start: dict[str, tuple[int, int, int]] = {}
    for uuid, root, drive in walk:
        if uuid in res.stale_drives:
            continue
        drive_start.setdefault(uuid, (len(res.folders), cols.files_len(), cols.links_len(), cols.copies_len()))
        try:
            _walk(root, drive, config, protected, keep_inside, in_project, gvfs, control, res, cols, prog, progress,
                  drive_present)
        except _Gone:
            res.stale_drives.add(uuid)
            f0, n0, l0, c0 = drive_start[uuid]
            for f in res.folders[f0:]:
                res.by_path.pop(f.path, None)
            del res.folders[f0:]
            res.roots = [r for r in res.roots if r < f0]
            cols.truncate(n0, l0, c0)
    cols.finish(res)
    _count_links(res)
    return res


def _protected_places(config: Config, by_uuid: dict[str, Drive]) -> set[str]:
    """Places whose insides stay out of reach even for rebuildable folders: libraries and mediasweep's own."""
    from . import paths
    out = {os.path.normpath(str(p)) for p in (paths.config_dir(), paths.cache_dir(), paths.data_dir())}
    for uuid, rel in config.library_roots.items():
        d = by_uuid.get(uuid)
        if d is not None:
            out.add(os.path.normpath(os.path.join(d.mountpoint, rel)))
    photo = by_uuid.get(config.photo_library_drive)
    if photo is not None:
        out.add(os.path.normpath(os.path.join(photo.mountpoint, config.photo_library_rel)))
    return out


def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


class _Columns:
    """Growable columns for listed files and hard links, turned into numpy arrays at the end."""

    def __init__(self, copies: "CopyIndex | None" = None) -> None:
        self.copies = copies
        self.f = ([], [], [], [], [])      # size, mtime, folder, name, mark
        self.l = ([], [], [], [], [], [])  # dev, ino, nlink, size, folder, name
        self.c = ([], [], [], [])          # folder, size, name, hash id
        self.hash_ids: dict[str, int] = {}

    def files_len(self) -> int:
        return len(self.f[0])

    def links_len(self) -> int:
        return len(self.l[0])

    def copies_len(self) -> int:
        return len(self.c[0])

    def truncate(self, n: int, l: int, c: int = 0) -> None:
        for col in self.f:
            del col[n:]
        for col in self.l:
            del col[l:]
        for col in self.c:
            del col[c:]

    def finish(self, res: SpaceResult) -> None:
        res.f_size = np.array(self.f[0], np.int64)
        res.f_mtime = np.array(self.f[1], np.int64)
        res.f_folder = np.array(self.f[2], np.int32)
        res.f_name = self.f[3]
        res.f_mark = np.array(self.f[4], np.int8)
        res.c_folder = np.array(self.c[0], np.int32)
        res.c_size = np.array(self.c[1], np.int64)
        res.c_name = self.c[2]
        res.c_hash = np.array(self.c[3], np.int32)
        res.c_hashes = list(self.hash_ids)
        res.c_gone = np.zeros(len(self.c[0]), bool)
        res.l_dev = np.array(self.l[0], np.int64)
        res.l_ino = np.array(self.l[1], np.uint64)
        res.l_nlink = np.array(self.l[2], np.int64)
        res.l_size = np.array(self.l[3], np.int64)
        res.l_folder = np.array(self.l[4], np.int32)
        res.l_name = self.l[5]
        res.l_gone = np.zeros(len(self.l[0]), bool)
        res.f_gone = np.zeros(len(self.f[0]), bool)


def _walk(root, drive, config, protected, keep_inside, in_project, gvfs, control, res, cols, prog, progress,
          drive_present) -> None:
    """Pre-order walk: a folder gets its id when it's entered, so everything below it has the ids id..end."""
    excludes = excludes_for_root(root, list(config.excluded)) + [gvfs]
    try:
        root_dev = _lstat(root).st_dev
    except OSError as exc:      # gone since the roots were checked: a drive unplugged, or the folder removed
        if not drive_present(drive):
            raise _Gone() from exc
        res.errors.append((os.path.normpath(root), exc.strerror or str(exc)))
        return
    # ("enter", path, parent id, why_not, files_tickable) or ("leave", folder id)
    stack: list[tuple] = [("enter", os.path.normpath(root), -1, PROTECTED, True)]   # a chosen root: never whole
    while stack:
        item = stack.pop()
        if item[0] == "leave":
            folder = res.folders[item[1]]
            folder.end = len(res.folders) - 1
            if folder.parent >= 0:
                _add_up(res.folders[folder.parent], folder)
            continue
        _, path, parent, why, files_ok = item
        fid = _new_folder(res, parent, path, drive)
        folder = res.folders[fid]
        folder.why_not, folder.files_tickable = why, files_ok
        if parent < 0:
            res.roots.append(fid)
        else:
            res.folders[parent].children.append(fid)
        stack.append(("leave", fid))
        if parent >= 0:
            try:
                dev = _lstat(path).st_dev
            except OSError as exc:
                if not drive_present(drive):
                    raise _Gone() from exc
                dev = root_dev
            if dev != root_dev:     # another filesystem mounted here: not entered, and nothing above it goes whole
                folder.why_not = MOUNTED
                _mark_mounted(res, parent)
                continue
        control.checkpoint()
        res.looked += 1
        prog.done = prog.files = res.looked
        if progress and res.looked % PROGRESS_EVERY == 0:
            prog.current = path
            progress(prog)
        try:
            with _scandir(path) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            if not drive_present(drive):
                raise _Gone() from exc
            res.errors.append((path, exc.strerror or str(exc)))
            folder.unreadable = 1
            if not folder.why_not:
                folder.why_not = UNREADABLE
            continue
        subdirs = []
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError as exc:
                if not drive_present(drive):
                    raise _Gone() from exc
                res.errors.append((e.path, exc.strerror or str(exc)))
                continue
            if stat.S_ISDIR(st.st_mode):
                subdirs.append(e)
            elif stat.S_ISREG(st.st_mode):
                _add_file(res, cols, folder, e.name, st)
            # symlinks, sockets, devices: never followed, no space worth counting
        for e in reversed(subdirs):     # reversed: the stack pops them in name order
            why_c, ok_c = _why_not(e.name, e.path, folder, protected, keep_inside, in_project, excludes)
            stack.append(("enter", os.path.normpath(e.path), fid, why_c, ok_c))


def _new_folder(res: SpaceResult, parent: int, path: str, drive: Drive) -> int:
    fid = len(res.folders)
    res.folders.append(Folder(fid, parent, os.path.normpath(path), drive, end=fid))
    res.by_path[os.path.normpath(path)] = fid
    return fid


def _why_not(name: str, path: str, parent: Folder, protected: set[str], keep_inside: set[str], in_project,
             excludes: list[str]) -> tuple[str, bool]:
    """(why it can't be ticked as a whole or "", whether files inside may be ticked)."""
    path = os.path.normpath(path)
    if name in REBUILDABLE and parent.files_tickable:
        if any(_under(k, path) for k in protected | keep_inside):
            return PROTECTED, True  # e.g. ~/.cache holding mediasweep's own cache: open it and tick inside
        if not any(_under(path, k) and path != k for k in keep_inside):
            return "", False        # .cache, node_modules, .venv: the whole folder, never bits of it
    if not parent.files_tickable:
        # inside a hidden or excluded folder: the same reason; inside .cache/node_modules/.venv: the whole only
        return (parent.why_not if parent.why_not in (HIDDEN, EXCLUDED) else WHOLE_ONLY), False
    if name.startswith("."):
        return HIDDEN, False
    if name in ALWAYS_SKIP_DIRS or is_excluded(path, name, excludes):
        return EXCLUDED, False
    if path in protected or any(_under(p, path) for p in protected):   # protected, or above something protected
        return PROTECTED, True
    if in_project(path):
        return PROTECTED, True
    return "", True


def _mark_mounted(res: SpaceResult, fid: int) -> None:
    while fid >= 0:
        f = res.folders[fid]
        if not f.why_not:
            f.why_not = MOUNTED
        fid = f.parent


def _add_file(res: SpaceResult, cols: _Columns, folder: Folder, name: str, st: os.stat_result) -> None:
    size = disk_size(st)
    folder.files += 1
    folder.newest_ns = max(folder.newest_ns, st.st_mtime_ns)
    if st.st_nlink > 1:
        # counted per inode once the look is done (_count_links), so a folder never counts one inode twice
        cols.l[0].append(st.st_dev)
        cols.l[1].append(st.st_ino)
        cols.l[2].append(st.st_nlink)
        cols.l[3].append(size)
        cols.l[4].append(folder.id)
        cols.l[5].append(name)
    else:
        folder.bytes += size
        cat = category(name)
        folder.cats[cat] = folder.cats.get(cat, 0) + size
    mark = UNKNOWN
    if cols.copies is not None and folder.files_tickable and st.st_nlink <= 1:
        rel = os.path.relpath(os.path.join(folder.path, name), folder.drive.mountpoint)
        mark = cols.copies.mark(folder.drive, rel, st.st_size, st.st_mtime_ns)
        if mark == COPY:
            folder.copy_bytes += size
            cols.c[0].append(folder.id)
            cols.c[1].append(size)
            cols.c[2].append(name)
            h = cols.copies.hash_of(folder.drive, rel)
            cols.c[3].append(cols.hash_ids.setdefault(h, len(cols.hash_ids)))
        elif mark == NO_COPY:
            folder.no_copy_bytes += size
    if size >= MIN_LISTED:
        cols.f[0].append(size)
        cols.f[1].append(st.st_mtime_ns)
        cols.f[2].append(folder.id)
        cols.f[3].append(name)
        cols.f[4].append(mark)
    else:
        folder.small_files += 1
        if st.st_nlink <= 1:
            folder.small_bytes += size


def _add_up(parent: Folder, child: Folder) -> None:
    parent.bytes += child.bytes
    parent.files += child.files
    parent.unreadable += child.unreadable
    parent.copy_bytes += child.copy_bytes
    parent.no_copy_bytes += child.no_copy_bytes
    parent.newest_ns = max(parent.newest_ns, child.newest_ns)
    for k, v in child.cats.items():
        parent.cats[k] = parent.cats.get(k, 0) + v


def _count_links(res: SpaceResult) -> None:
    """Each hard-linked inode adds its size once to every folder that holds at least one of its links (directly
    or below)."""
    if not len(res.l_size):
        return
    groups: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i in range(len(res.l_size)):
        groups[(int(res.l_dev[i]), int(res.l_ino[i]))].append(i)
    for idxs in groups.values():
        size = int(res.l_size[idxs[0]])
        cat = category(res.l_name[idxs[0]])
        seen: set[int] = set()
        for i in idxs:
            fid = int(res.l_folder[i])
            while fid >= 0 and fid not in seen:
                seen.add(fid)
                f = res.folders[fid]
                f.bytes += size
                f.linked_bytes += size
                f.cats[cat] = f.cats.get(cat, 0) + size
                fid = f.parent


# ---------------------------------------------------------------------------------------------------------------

class CopyIndex:
    """Which files the last duplicate scan found a copy of. Says only what it knows: COPY when a copy is still on a
    connected drive, NO_COPY when the scan covered the file (unchanged since) and found none, else UNKNOWN.
    Holders are kept once per hash, so thousands of identical files (desktop.ini, backups of backups) stay cheap."""

    def __init__(self, stats: StatsStore, drives: list[Drive]):
        self.stats = stats
        self.drives = {d.uuid: d for d in drives}
        self._own: dict[str, dict[str, tuple[str, int, int]]] = {}      # drive -> relpath -> (hash, size, mtime)
        self._holders: dict[str, list[tuple[str, str, int, int]]] = {}
        self._alive: dict[str, list[str]] = {}       # hash -> paths that still hold it, on connected drives
        self._offline: set[str] = set()              # hashes also seen on a drive that isn't plugged in
        self._exists: dict[str, tuple[int, int] | None] = {}
        self._gone: set[str] = set()                 # trashed since the look

    @classmethod
    def build(cls, cache: HashCache, stats: StatsStore, drives: list[Drive], roots: list[str]) -> "CopyIndex":
        idx = cls(stats, drives)
        rels: dict[str, list[str]] = {}
        for r in roots:
            d = drive_for_path(r, drives)
            if d is not None:
                rels.setdefault(d.uuid, []).append(os.path.relpath(os.path.abspath(r), d.mountpoint))
        for uuid, rs in rels.items():
            idx._own[uuid] = cache.hashed_under(uuid, rs)
        idx._holders = cache.holders({h for own in idx._own.values() for h, _s, _m in own.values()})
        return idx

    def _now(self, path: str) -> tuple[int, int] | None:
        if path not in self._exists:
            try:
                st = os.lstat(path)
                self._exists[path] = (st.st_size, st.st_mtime_ns) if stat.S_ISREG(st.st_mode) else None
            except OSError:
                self._exists[path] = None     # gone since the scan: not a copy any more
        return self._exists[path]

    def _is_gone(self, path: str) -> bool:
        while self._gone:
            if path in self._gone:
                return True
            parent = os.path.dirname(path)
            if parent == path:
                return False
            path = parent
        return False

    def alive(self, h: str) -> list[str]:
        """Paths on connected drives that still hold this content (as hashed), trashed ones left out."""
        if h not in self._alive:
            paths = []
            for ou, orel, osize, omtime in self._holders.get(h, []):
                other = self.drives.get(ou)
                if other is None:
                    self._offline.add(h)      # the scan saw it on a drive that isn't plugged in
                    continue
                p = os.path.normpath(os.path.join(other.mountpoint, orel))
                if self._now(p) == (osize, omtime):
                    paths.append(p)
            self._alive[h] = paths
        return [p for p in self._alive[h] if not self._is_gone(p)] if self._gone else self._alive[h]

    def hash_of(self, drive: Drive, relpath: str) -> str | None:
        own = self._own.get(drive.uuid, {}).get(relpath)
        return own[0] if own else None

    def mark(self, drive: Drive, relpath: str, size: int, mtime_ns: int) -> int:
        st = self.stats.get(drive.uuid)
        if st is None:
            return UNKNOWN
        own = self._own.get(drive.uuid, {}).get(relpath)
        if own and own[1] == size and own[2] == mtime_ns:
            alive = self.alive(own[0])
            me = os.path.normpath(os.path.join(drive.mountpoint, relpath))
            if len(alive) > 1 or (alive and alive[0] != me):
                return COPY
            if own[0] in self._offline:
                return UNKNOWN
        if mtime_ns > int(st.scanned_at * 1e9) or not _covered(relpath, st.roots):
            return UNKNOWN
        return NO_COPY

    def twins(self, drive: Drive, relpath: str) -> list[str]:
        h = self.hash_of(drive, relpath)
        me = os.path.normpath(os.path.join(drive.mountpoint, relpath))
        return [p for p in self.alive(h) if p != me] if h else []

    def forget(self, paths: list[str]) -> None:
        self._gone.update(os.path.normpath(p) for p in paths)

    def scan_words(self, drive: Drive) -> str:
        st = self.stats.get(drive.uuid)
        if st is None:
            return ""
        names = []
        for u in st.scanned_with or [drive.uuid]:
            other = self.stats.get(u)
            names.append(self.drives[u].display_name if u in self.drives else other.label if other else u)
        joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        day = time.strftime("%-d %b", time.localtime(st.scanned_at))
        return f"the duplicate scan of {joined} on {day}"


def _covered(relpath: str, roots: list[str]) -> bool:
    return any(r in (".", "") or relpath == r or relpath.startswith(r.rstrip("/") + "/") for r in roots)


# ---------------------------------------------------------------------------------------------------------------

def folder_summary(path: str) -> tuple[int, int, int, bool]:
    """(files, bytes on disk, newest file change, another filesystem mounted inside) counted the way the look
    counts a folder: every regular file, each hard-linked inode once, symlinks not followed, unreadable parts
    skipped. The executor compares it with the look just before a folder goes to the Trash."""
    files = size = newest = 0
    mounted = False
    seen: set[tuple[int, int]] = set()
    try:
        dev = _lstat(path).st_dev
    except OSError:
        return 0, 0, 0, False
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            with _scandir(d) as it:
                entries = list(it)
        except OSError:
            continue        # unreadable: the look skipped it too
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(st.st_mode):
                if st.st_dev != dev:
                    mounted = True
                else:
                    stack.append(e.path)
            elif stat.S_ISREG(st.st_mode):
                files += 1
                newest = max(newest, st.st_mtime_ns)
                if st.st_nlink > 1:
                    if (st.st_dev, st.st_ino) in seen:
                        continue
                    seen.add((st.st_dev, st.st_ino))
                size += disk_size(st)
    return files, size, newest, mounted


def build_plan(result: SpaceResult, ticked: list[str]) -> Plan:
    """Trash rows for the ticked folders and files. A file or folder inside a ticked folder goes with it, so it
    gets no row of its own. Anything that may not be ticked raises ValueError: the page never offers it."""
    for p in ticked:
        hit = result.find(p)
        if hit is None:
            raise ValueError(f"Not part of the look: {p}")
        if isinstance(hit, Folder) and hit.why_not:
            raise ValueError(f"{hit.why_not}: {p}")
        if isinstance(hit, SpaceFile) and result.file_why_not(hit):
            raise ValueError(f"{result.file_why_not(hit)}: {p}")
    ranges, files = result._ranges(ticked)
    moves = []
    for lo, _hi in ranges:
        f = result.folders[lo]
        # After trashing something inside since the look, its newest change comes from the disk now (the totals
        # still have to match); otherwise the executor compares with the look itself.
        newest = folder_summary(f.path)[2] if f.newest_stale else f.newest_ns
        m = make_move(f.path, f.path, [f.drive], action="trash",
                      info={"folder": (f.files, f.bytes, newest), "real": os.path.realpath(f.path),
                            "details": f"Folder · {f.files} files"})
        m.size = f.bytes
        moves.append(m)
    for p in files:
        hit = result.find(p)
        moves.append(make_move(hit.path, hit.path, [result.folders[hit.folder].drive], action="trash"))
    n = len(moves)
    return Plan(kind="space", title=f"Move {n} item{'' if n == 1 else 's'} to the Trash", moves=moves)


def _in_ranges(ids: np.ndarray, ranges: list[tuple[int, int]]) -> np.ndarray:
    """Which ids fall in any of these sorted, non-overlapping id ranges."""
    if not ranges or not len(ids):
        return np.zeros(len(ids), bool)
    lo = np.array([r[0] for r in ranges], np.int64)
    hi = np.array([r[1] for r in ranges], np.int64)
    k = np.searchsorted(lo, ids, side="right") - 1
    return (k >= 0) & (ids <= hi[np.maximum(k, 0)])


__all__ = ["CATEGORIES", "Folder", "SpaceFile", "SpaceResult", "look_space", "disk_size", "MIN_LISTED",
           "REBUILDABLE", "PROTECTED", "HIDDEN", "EXCLUDED", "MOUNTED", "UNREADABLE", "WHOLE_ONLY"]
