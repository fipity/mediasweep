"""Read-only file walker.

Rules:
- Only reads. Never creates, modifies or deletes anything on a scanned drive.
- Symlinks are never followed and never reported as files.
- Stays on one filesystem per root (other drives are scanned as their own roots).
- Skips trash folders and OS clutter folders.
- Pausable and cancellable from another thread via ScanControl.
- If a drive disappears mid-scan, its results are marked stale instead of crashing.
"""

from __future__ import annotations

import errno
import fnmatch
import os
import stat
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from .drives import Drive, drive_for_path

ALWAYS_SKIP_DIRS = {"$RECYCLE.BIN", "System Volume Information", "lost+found", ".Trashes"}
DRIVE_GONE_ERRNOS = {errno.EIO, errno.ENODEV, errno.ENXIO, errno.ENOENT, errno.ESTALE, errno.ENOTCONN}


class Cancelled(Exception):
    pass


class DriveGone(Exception):
    def __init__(self, drive: Drive):
        super().__init__(f"Drive {drive.display_name} ({drive.uuid}) is no longer available")
        self.drive = drive


class ScanControl:
    """Shared between the UI thread and a worker: pause, resume, cancel."""

    def __init__(self) -> None:
        self._cancel = threading.Event()
        self._running = threading.Event()
        self._running.set()

    def pause(self) -> None:
        self._running.clear()

    def resume(self) -> None:
        self._running.set()

    def cancel(self) -> None:
        self._cancel.set()
        self._running.set()

    @property
    def paused(self) -> bool:
        return not self._running.is_set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def checkpoint(self) -> None:
        """Call often from the worker. Blocks while paused; raises if cancelled."""
        while not self._running.wait(0.2):
            pass
        if self._cancel.is_set():
            raise Cancelled()


@dataclass(slots=True)
class FileEntry:
    drive_uuid: str
    relpath: str
    path: str
    size: int
    mtime_ns: int
    dev: int
    ino: int
    nlink: int

    @property
    def inode_key(self) -> tuple[int, int]:
        return (self.dev, self.ino)


@dataclass
class Progress:
    files: int = 0
    bytes: int = 0
    current: str = ""
    phase: str = "Scanning"
    done: int = 0       # work done in this phase, in the same unit as total (files or bytes)
    total: int = 0      # 0 = not known (e.g. while finding files): no time estimate


@dataclass
class ScanResult:
    entries: list[FileEntry] = field(default_factory=list)
    skipped_symlinks: int = 0
    errors: list[tuple[str, str]] = field(default_factory=list)
    stale_drives: set[str] = field(default_factory=set)


def default_drive_present(drive: Drive) -> bool:
    mp = drive.mountpoint
    if drive.fstype in ("mtp", "ptp"):  # a phone: a folder inside the gvfs mount, not a mount itself
        return os.path.isdir(mp)
    return os.path.isdir(mp) and (mp == "/" or os.path.ismount(mp))


def is_excluded(path: str, name: str, patterns: Iterable[str]) -> bool:
    """`**/name` patterns match a folder name anywhere; absolute paths match that folder."""
    for pat in patterns:
        if pat.startswith("**/"):
            if fnmatch.fnmatchcase(name, pat[3:]):
                return True
        elif os.path.isabs(pat):
            p = pat.rstrip("/")
            if path == p or path.startswith(p + "/"):
                return True
    return False


def excludes_for_root(root: str, excludes: list[str]) -> list[str]:
    """A folder the user chose to scan wins over an exclusion that contains it.

    Default exclusions like /usr or /tmp are there so ticking the internal disk
    means "my files"; they must not hide a folder the user added on purpose.
    """
    out = []
    for pat in excludes:
        if os.path.isabs(pat):
            p = pat.rstrip("/") or "/"
            if root == p or root.startswith(p.rstrip("/") + "/"):
                continue
        out.append(pat)
    return out


def normalise_roots(roots: Iterable[str]) -> list[str]:
    """Absolute, existing, de-duplicated, with roots nested inside others removed."""
    clean = sorted({os.path.abspath(r) for r in roots if os.path.isdir(r)}, key=len)
    out: list[str] = []
    for r in clean:
        if not any(r == o or r.startswith(o.rstrip("/") + "/") for o in out):
            out.append(r)
    return out


def scan(
    roots: Iterable[str],
    drives: list[Drive],
    excludes: Iterable[str] = (),
    control: ScanControl | None = None,
    progress: Callable[[Progress], None] | None = None,
    min_size: int = 1,
    drive_present: Callable[[Drive], bool] = default_drive_present,
) -> ScanResult:
    control = control or ScanControl()
    excludes = list(excludes)
    result = ScanResult()
    prog = Progress()
    last_emit = 0.0

    def emit(force: bool = False) -> None:
        nonlocal last_emit
        now = time.monotonic()
        if progress and (force or now - last_emit > 0.1):
            last_emit = now
            progress(prog)

    for root in normalise_roots(roots):
        drive = drive_for_path(root, drives)
        if drive is None:
            result.errors.append((root, "not on a known drive"))
            continue
        try:
            root_dev = os.stat(root, follow_symlinks=False).st_dev
        except OSError as exc:
            result.errors.append((root, exc.strerror or str(exc)))
            continue
        try:
            _walk_root(root, root_dev, drive, excludes_for_root(root, excludes), control, result, prog, emit, min_size, drive_present)
        except DriveGone:
            result.stale_drives.add(drive.uuid)
    emit(force=True)
    return result


def _walk_root(root, root_dev, drive, excludes, control, result, prog, emit, min_size, drive_present):
    mp = drive.mountpoint.rstrip("/") or "/"
    stack = [root]
    while stack:
        control.checkpoint()
        current = stack.pop()
        prog.current = current
        emit()
        try:
            it = os.scandir(current)
        except OSError as exc:
            if not drive_present(drive):
                raise DriveGone(drive) from exc
            result.errors.append((current, exc.strerror or str(exc)))
            continue
        with it:
            while True:
                try:
                    entry = next(it)
                except StopIteration:
                    break
                except OSError as exc:
                    if not drive_present(drive):
                        raise DriveGone(drive) from exc
                    result.errors.append((current, exc.strerror or str(exc)))
                    break
                try:
                    if entry.is_symlink():
                        result.skipped_symlinks += 1
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    if exc.errno in DRIVE_GONE_ERRNOS and not drive_present(drive):
                        raise DriveGone(drive) from exc
                    result.errors.append((entry.path, exc.strerror or str(exc)))
                    continue
                if stat.S_ISDIR(st.st_mode):
                    name = entry.name
                    if st.st_dev != root_dev:
                        continue  # another filesystem mounted here: scanned as its own drive
                    if name in ALWAYS_SKIP_DIRS or name.startswith(".Trash"):
                        continue
                    if name == "Trash" and current.endswith("/.local/share"):
                        continue  # the home folder's own Trash
                    if is_excluded(entry.path, name, excludes):
                        continue
                    stack.append(entry.path)
                elif stat.S_ISREG(st.st_mode):
                    if st.st_size < min_size:
                        continue
                    rel = os.path.relpath(entry.path, mp)
                    result.entries.append(
                        FileEntry(
                            drive_uuid=drive.uuid,
                            relpath=rel,
                            path=entry.path,
                            size=st.st_size,
                            mtime_ns=st.st_mtime_ns,
                            dev=st.st_dev,
                            ino=st.st_ino,
                            nlink=st.st_nlink,
                        )
                    )
                    prog.files += 1
                    prog.bytes += st.st_size
                    if prog.files % 256 == 0:
                        control.checkpoint()
                        emit()
