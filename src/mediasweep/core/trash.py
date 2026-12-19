"""freedesktop.org Trash specification (v1.0), implemented directly so we know
exactly where every trashed file went (for the log and for restore).

Rules this module guarantees:
- A file is only ever *renamed* into a Trash on the same filesystem. It is never
  copied, and never deleted. If no usable Trash exists on that filesystem, the
  file is left alone and TrashError is raised (no fallback to the home Trash,
  so a USB file is never copied onto the laptop).
- Files on the home filesystem go to $XDG_DATA_HOME/Trash.
- Files on other filesystems go to $topdir/.Trash/$uid (only if an admin made
  $topdir/.Trash a real directory with the sticky bit) or else $topdir/.Trash-$uid.
  Their .trashinfo Path is relative to $topdir, so it stays valid if the drive
  mounts somewhere else.
- The only files this module ever unlinks are its own .trashinfo files.
"""

from __future__ import annotations

import datetime as dt
import errno
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote_to_bytes

from .fsops import rename_noreplace


class TrashError(OSError):
    pass


@dataclass(frozen=True)
class TrashLocation:
    trash_dir: str   # contains files/ and info/
    topdir: str      # filesystem root the Path= entry is relative to ("" for home trash)
    is_home: bool

    @property
    def files_dir(self) -> str:
        return os.path.join(self.trash_dir, "files")

    @property
    def info_dir(self) -> str:
        return os.path.join(self.trash_dir, "info")


@dataclass(frozen=True)
class TrashedItem:
    original_path: str
    trashed_path: str
    info_path: str
    location: TrashLocation
    deletion_date: str


def home_trash_dir() -> str:
    base = os.environ.get("XDG_DATA_HOME")
    if not base or not os.path.isabs(base):
        base = os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "Trash")


def find_topdir(path: str) -> str:
    """The mount point of the filesystem holding `path` (without following a final symlink)."""
    path = os.path.abspath(path)
    dev = os.lstat(path).st_dev
    current = path
    while True:
        parent = os.path.dirname(current)
        if parent == current:
            return current
        try:
            if os.lstat(parent).st_dev != dev:
                return current
        except OSError:
            return current
        current = parent


def _nearest_existing(path: str) -> str:
    while not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


class Trasher:
    def __init__(
        self,
        home_trash: str | None = None,
        uid: int | None = None,
        topdir_of: Callable[[str], str] = find_topdir,
        now: Callable[[], dt.datetime] = dt.datetime.now,
    ):
        self.home_trash = home_trash or home_trash_dir()
        self.uid = os.getuid() if uid is None else uid
        self.topdir_of = topdir_of
        self.now = now

    # Where would it go? -----------------------------------------------------

    def _is_home_fs(self, path: str) -> bool:
        home_existing = _nearest_existing(self.home_trash)
        try:
            same_dev = os.lstat(path).st_dev == os.stat(home_existing).st_dev
        except OSError:
            return False
        if not same_dev:
            return False
        # Same device id. Also require the same topdir, so tests (and odd setups)
        # that treat a folder as its own "drive" behave like a real mount.
        return self.topdir_of(path) == self.topdir_of(home_existing)

    def location_for(self, path: str) -> TrashLocation:
        """Pick the trash for `path` per the spec. Does not create anything."""
        path = os.path.abspath(path)
        if self._is_home_fs(path):
            return TrashLocation(self.home_trash, "", True)
        topdir = self.topdir_of(path)
        admin = os.path.join(topdir, ".Trash")
        try:
            st = os.lstat(admin)
            admin_ok = stat.S_ISDIR(st.st_mode) and bool(st.st_mode & stat.S_ISVTX)
        except OSError:
            admin_ok = False
        if admin_ok:
            return TrashLocation(os.path.join(admin, str(self.uid)), topdir, False)
        return TrashLocation(os.path.join(topdir, f".Trash-{self.uid}"), topdir, False)

    def check_writable(self, path: str, folder: bool = True) -> str | None:
        """None if `path` could be trashed; otherwise a human-readable reason. folder=False checks only the
        drive's Trash (for a whole drive: one file's own folder says nothing about the others)."""
        try:
            loc = self.location_for(path)
        except OSError as exc:
            return exc.strerror or str(exc)
        if os.path.lexists(loc.trash_dir):
            if os.path.islink(loc.trash_dir) or not os.path.isdir(loc.trash_dir):
                return f"{loc.trash_dir} is not a usable Trash folder"
            probe = loc.trash_dir
        else:
            probe = _nearest_existing(loc.trash_dir)
        if not os.access(probe, os.W_OK):
            return f"Can't write a Trash folder on this drive ({probe} is read-only)"
        parent = os.path.dirname(os.path.abspath(path))
        if folder and not os.access(parent, os.W_OK | os.X_OK):
            return f"No permission to move files out of {parent}"
        return None

    # Doing it ---------------------------------------------------------------

    def _prepare(self, loc: TrashLocation) -> None:
        if loc.is_home:
            os.makedirs(os.path.dirname(loc.trash_dir), exist_ok=True)  # e.g. ~/.local/share
        for d in (loc.trash_dir, loc.files_dir, loc.info_dir):
            if os.path.islink(d):
                raise TrashError(errno.ELOOP, f"Refusing to use a symlinked Trash folder: {d}")
            try:
                os.mkdir(d, 0o700)
            except FileExistsError:
                pass
            if os.path.islink(d) or not os.path.isdir(d):
                raise TrashError(errno.ENOTDIR, f"Not a usable Trash folder: {d}")

    def _info_path_value(self, path: str, loc: TrashLocation) -> str:
        if loc.is_home:
            value = path
        else:
            value = os.path.relpath(path, loc.topdir)
        return quote(os.fsencode(value), safe="/")

    def trash(self, path: str, folder: bool = False) -> TrashedItem:
        """Move one file (or, with folder=True, one whole folder in a single rename) to its drive's Trash.
        Each caller says which it means, so a file swapped for a folder (or back) is refused."""
        path = os.path.abspath(path)
        st = os.lstat(path)  # raises FileNotFoundError if gone
        if stat.S_ISDIR(st.st_mode) and not folder:
            raise TrashError(errno.EISDIR, f"Refusing to trash a folder here: {path}")
        if folder and not stat.S_ISDIR(st.st_mode):
            raise TrashError(errno.ENOTDIR, f"Not a folder: {path}")
        loc = self.location_for(path)
        self._prepare(loc)
        if os.stat(loc.files_dir).st_dev != st.st_dev:
            raise TrashError(errno.EXDEV, f"Trash folder {loc.trash_dir} is on another filesystem")

        date = self.now().strftime("%Y-%m-%dT%H:%M:%S")
        body = f"[Trash Info]\nPath={self._info_path_value(path, loc)}\nDeletionDate={date}\n"
        base = os.path.basename(path)
        stem, ext = os.path.splitext(base)

        # Reserve a unique name by creating the .trashinfo atomically (O_EXCL).
        n = 1
        while True:
            name = base if n == 1 else f"{stem}.{n}{ext}"
            info_path = os.path.join(loc.info_dir, name + ".trashinfo")
            target = os.path.join(loc.files_dir, name)
            try:
                fd = os.open(info_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                n += 1
                continue
            if os.path.lexists(target):  # orphan in files/ without info: skip that name too
                os.close(fd)
                os.unlink(info_path)
                n += 1
                continue
            break
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(body)
                fh.flush()
                os.fsync(fh.fileno())
            rename_noreplace(path, target)  # same filesystem only: never a copy, never overwrites
        except BaseException:
            try:
                os.unlink(info_path)  # our own metadata, never the user's file
            except OSError:
                pass
            raise
        return TrashedItem(path, target, info_path, loc, date)

    # Undo -------------------------------------------------------------------

    def restore(self, trashed_path: str, info_path: str, original_path: str) -> None:
        """Move a trashed file back. Never overwrites anything at the original path."""
        if not os.path.lexists(trashed_path):
            raise TrashError(errno.ENOENT, "No longer in the Trash (it may have been emptied or restored)")
        if os.path.lexists(original_path):
            raise TrashError(errno.EEXIST, f"Something already exists at {original_path}")
        os.makedirs(os.path.dirname(original_path), exist_ok=True)
        if os.stat(os.path.dirname(original_path)).st_dev != os.lstat(trashed_path).st_dev:
            raise TrashError(errno.EXDEV, "Original folder is now on a different filesystem")
        rename_noreplace(trashed_path, original_path)
        try:
            os.unlink(info_path)
        except FileNotFoundError:
            pass


def read_trashinfo(info_path: str, topdir: str = "") -> tuple[str, str]:
    """(original absolute path, deletion date) from a .trashinfo file."""
    path = date = ""
    for line in Path(info_path).read_text(encoding="utf-8").splitlines():
        if line.startswith("Path="):
            path = os.fsdecode(unquote_to_bytes(line[5:]))
        elif line.startswith("DeletionDate="):
            date = line[13:]
    if path and not os.path.isabs(path):
        path = os.path.join(topdir, path)
    return path, date
