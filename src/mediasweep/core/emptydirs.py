"""Empty folders: find them (read-only), then remove the ticked ones through a Plan.

A folder is empty when nothing below it is a real file: only empty folders, and (if wanted) leftovers Windows or a
Mac leaves behind (desktop.ini, Thumbs.db, .DS_Store, small ._ files). Anything else makes it, and every folder above
it, not empty: a real file, a symlink (never followed), a hidden folder (never looked into), a folder that can't be
read, an excluded or system folder, another filesystem mounted inside. Some folders are never offered even when
empty (drive roots, the folders chosen to scan, home's special folders, libraries, code projects, mediasweep's own
folders); such a folder also keeps its parent, since the parent can't go without it.

Only the top-most removable folder of each empty tree is reported; removing it removes the empty folders inside.
"""

from __future__ import annotations

import os
import re
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from . import applog, paths
from .config import Config
from .drives import Drive, drive_for_path
from .media.renamer import protected_dirs
from .history import History
from .phones import PHONE_FSTYPES, gvfs_dir
from .plan import Plan, make_move
from .photos.sorter import ProjectCheck
from .scanner import (ALWAYS_SKIP_DIRS, Progress, ScanControl, default_drive_present, excludes_for_root,
                      is_excluded, normalise_roots)

LEFTOVER_NAMES = {"desktop.ini", "thumbs.db", "ehthumbs.db", ".ds_store"}
APPLEDOUBLE_MAX = 4096          # a Mac's "._name" companion files are tiny; a big one is someone's real file
RECENT_DAYS = 7
DAY_NS = 86400 * 10**9
PROGRESS_EVERY = 256
ENGLISH_SPECIAL = ("Desktop", "Documents", "Downloads", "Music", "Pictures", "Public", "Templates", "Videos", "snap")
CHANGED = "Changed this week"
CUSTOM_ICON = "Has a custom Windows icon"
_XDG_LINE = re.compile(r'^\s*XDG_[A-Z]+_DIR\s*=\s*"(.*)"\s*$')
_ICON = re.compile(rb"^\s*(IconResource|IconFile)\s*=", re.I | re.M)


def is_leftover(name: str, size: int) -> bool:
    n = name.lower()
    return n in LEFTOVER_NAMES or (n.startswith("._") and size <= APPLEDOUBLE_MAX)


def special_dirs(home: str | None = None) -> set[str]:
    """Home and its special folders: the real (maybe localised) names from user-dirs.dirs plus the English ones."""
    if home is None:
        home = os.path.expanduser("~")
        conf = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    else:
        conf = os.path.join(home, ".config")
    out = {os.path.normpath(home)} | {os.path.join(home, n) for n in ENGLISH_SPECIAL}
    try:
        with open(os.path.join(conf, "user-dirs.dirs"), encoding="utf-8", errors="replace") as f:
            for line in f:
                m = _XDG_LINE.match(line)
                if m:
                    p = m.group(1).replace("$HOME", home)
                    if os.path.isabs(p):
                        out.add(os.path.normpath(p))
    except FileNotFoundError:
        pass    # no xdg-user-dirs on this system: the English names above are all there is
    except OSError:
        applog.warn("Couldn't read %s", os.path.join(conf, "user-dirs.dirs"), once="user-dirs")
    return out


def never_offered(roots: list[str], drives: list[Drive], config: Config) -> set[str]:
    keep = set(protected_dirs(roots, drives, config)) | special_dirs()
    by_uuid = {d.uuid: d for d in drives}
    photo = by_uuid.get(config.photo_library_drive)
    if photo is not None:
        keep.add(os.path.normpath(os.path.join(photo.mountpoint, config.photo_library_rel)))
    keep |= {os.path.normpath(str(p)) for p in (paths.config_dir(), paths.cache_dir(), paths.data_dir())}
    return keep


@dataclass
class EmptyDir:
    path: str
    drive: Drive
    inner: list[str]       # empty folders inside, deepest first (path itself not included)
    leftovers: list[str]   # leftover files in path or below
    mtime_ns: int          # newest mtime of path and inner
    unticked: str = ""     # why it starts unticked, or ""


@dataclass
class EmptyResult:
    dirs: list[EmptyDir] = field(default_factory=list)
    looked: int = 0
    stale_drives: set[str] = field(default_factory=set)
    errors: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class _Node:
    removable: bool
    inner: list[str] = field(default_factory=list)
    leftovers: list[str] = field(default_factory=list)
    mtime_ns: int = 0


_KEEP = _Node(False)


class _Gone(Exception):
    pass



def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _custom_icon(leftovers: list[str]) -> bool:
    for p in leftovers:
        if os.path.basename(p).lower() == "desktop.ini":
            try:
                with open(p, "rb") as f:
                    if _ICON.search(f.read(64 * 1024).replace(b"\x00", b"")):   # also UTF-16 files
                        return True
            except OSError:
                pass    # unreadable desktop.ini: no custom icon known, the folder is still offered (ticked)
    return False


def find_empty_dirs(roots: list[str], drives: list[Drive], config: Config, *, leftovers: bool = True,
                    recently_emptied: set[str] = frozenset(), now_ns: int | None = None,
                    control: ScanControl | None = None, progress: Callable[[Progress], None] | None = None,
                    drive_present: Callable[[Drive], bool] = default_drive_present) -> EmptyResult:
    control = control or ScanControl()
    result = EmptyResult()
    protected = never_offered(list(roots), drives, config)
    in_project = ProjectCheck([d.mountpoint for d in drives])  # a project above the chosen folder counts too
    gvfs = os.path.normpath(gvfs_dir())
    now_ns = time.time_ns() if now_ns is None else now_ns
    prog = Progress(phase="Looking at folders")

    for root in normalise_roots(roots):
        drive = drive_for_path(root, drives)
        if (drive is None or drive.fstype in PHONE_FSTYPES or drive.uuid in result.stale_drives
                or _under(root, gvfs)):
            continue    # not on a known drive, or a phone (copy-only: never touched, even added as a folder)
        found: list[EmptyDir] = []
        try:
            _walk(root, drive, config, leftovers, gvfs, protected, in_project, control, result, prog,
                  progress, drive_present, found)
        except _Gone:
            result.stale_drives.add(drive.uuid)
            continue
        result.dirs += found
    # A drive that went away part way: none of its rows, not even from roots looked at before it went.
    result.dirs = [d for d in result.dirs if d.drive.uuid not in result.stale_drives]

    for d in result.dirs:
        if _custom_icon(d.leftovers):
            d.unticked = CUSTOM_ICON
        elif d.mtime_ns >= now_ns - RECENT_DAYS * DAY_NS and not (
                {d.path, *d.inner} & set(recently_emptied)):
            d.unticked = CHANGED
    result.dirs.sort(key=lambda d: d.path)
    return result


def _walk(root: str, drive: Drive, config: Config, leftovers: bool, gvfs: str, protected: set[str], in_project,
          control: ScanControl, result: EmptyResult, prog: Progress, progress, drive_present,
          found: list[EmptyDir]) -> None:
    """Post-order walk with an explicit stack; each folder becomes a _Node once its subfolders are done."""
    excludes = excludes_for_root(root, list(config.excluded)) + [gvfs]   # phones (gvfs) are never walked
    root_dev = os.stat(root).st_dev
    pending: dict[str, tuple[bool, list[str], list[str], int]] = {}
    nodes: dict[str, _Node] = {}
    stack: list[tuple[str, bool]] = [(root, False)]
    while stack:
        path, finished = stack.pop()
        if not finished:
            control.checkpoint()
            result.looked += 1
            prog.done = prog.files = result.looked
            if progress and result.looked % PROGRESS_EVERY == 0:
                prog.current = path
                progress(prog)
            looked = _look(path, drive, root_dev, leftovers, excludes, result, drive_present)
            if looked is None:
                nodes[path] = _KEEP
                continue
            pending[path] = looked
            stack.append((path, True))
            stack.extend((s, False) for s in reversed(looked[2]))
            continue
        content, lefts, subdirs, mtime = pending.pop(path)
        kids = [nodes.pop(s) for s in subdirs]
        empty = not content and all(k.removable for k in kids)
        if empty and path not in protected and not in_project(os.path.join(path, "x")):
            node = _Node(True, mtime_ns=mtime, leftovers=list(lefts))
            for s, k in zip(subdirs, kids):
                node.inner += k.inner + [s]
                node.leftovers += k.leftovers
                node.mtime_ns = max(node.mtime_ns, k.mtime_ns)
            nodes[path] = node
        else:
            nodes[path] = _KEEP
            # this folder stays: its removable subfolders are the top-most ones
            found += [EmptyDir(s, drive, k.inner, k.leftovers, k.mtime_ns) for s, k in zip(subdirs, kids)
                      if k.removable]
    # The root itself is never offered (never_offered holds every chosen root).


def _look(path: str, drive: Drive, root_dev: int, leftovers: bool, excludes: list[str], result: EmptyResult,
          drive_present) -> tuple[bool, list[str], list[str], int] | None:
    """(has real content, leftover files, subfolders to walk, mtime) of one folder; None if it can't be read."""
    try:
        mtime = os.lstat(path).st_mtime_ns
        with os.scandir(path) as it:
            entries = list(it)
    except OSError as exc:
        if not drive_present(drive):
            raise _Gone() from exc
        result.errors.append((path, exc.strerror or str(exc)))   # unreadable: counts as not empty
        return None
    content, lefts, subdirs = False, [], []
    for e in entries:
        try:
            st = e.stat(follow_symlinks=False)
        except OSError as exc:
            if not drive_present(drive):
                raise _Gone() from exc
            result.errors.append((e.path, exc.strerror or str(exc)))
            content = True      # can't tell what it is: treat it as something to keep
            continue
        name = e.name
        if stat.S_ISDIR(st.st_mode):
            if (name.startswith(".") or name in ALWAYS_SKIP_DIRS or st.st_dev != root_dev
                    or is_excluded(e.path, name, excludes)):
                content = True  # hidden, system, excluded or another filesystem: left alone, so this stays
            else:
                subdirs.append(e.path)
        elif stat.S_ISREG(st.st_mode) and leftovers and is_leftover(name, st.st_size):
            lefts.append(e.path)
        else:
            content = True      # a real file, a symlink (never followed), a socket, a device...
    subdirs.sort()
    return content, lefts, subdirs, mtime


def _details(d: EmptyDir) -> str:
    parts = []
    if d.inner:
        parts.append(f"{len(d.inner)} empty folder{'s' if len(d.inner) != 1 else ''} inside")
    if d.leftovers:
        names = sorted({os.path.basename(p) for p in d.leftovers}, key=str.lower)
        parts.append("only " + ", ".join(names))
    if not parts:
        parts.append("empty")
    if d.unticked:
        parts.append(d.unticked)
    return " · ".join(parts)


def build_plan(result: EmptyResult) -> Plan:
    """One row per top-most empty folder (action "rmdir"); the unticked ones start unticked."""
    moves = [make_move(d.path, d.path, [d.drive], action="rmdir", checked=not d.unticked,
                       info={"dirs": [*d.inner, d.path], "leftovers": list(d.leftovers), "details": _details(d),
                             "unticked": d.unticked, "real": os.path.realpath(d.path)})
             for d in result.dirs]
    n = len(moves)
    return Plan("empty-folders", f"Remove {n} empty folder{'s' if n != 1 else ''}", moves)


def emptied_recently(history: History, drives: list[Drive], days: int = RECENT_DAYS,
                     now: float | None = None) -> set[str]:
    """Folders mediasweep moved or trashed files out of in the last `days`, and the folders above them (up to the
    drive): their date changed because of us, so "changed this week" doesn't mean someone just made them."""
    now = time.time() if now is None else now
    by_uuid = {d.uuid: d for d in drives}
    out: set[str] = set()
    for uuid, rel in history.recent_sources(now - days * 86400):
        drive = by_uuid.get(uuid)
        if drive is None:
            continue    # that drive isn't connected: its folders aren't being looked at
        mount = os.path.normpath(drive.mountpoint)
        folder = os.path.dirname(os.path.normpath(os.path.join(mount, rel)))
        while len(folder) > len(mount):
            out.add(folder)
            folder = os.path.dirname(folder)
    return out
