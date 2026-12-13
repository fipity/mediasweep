"""Low-level file operations that never overwrite and never lose data.

- rename_noreplace(): atomic rename that fails if the target exists
  (Linux renameat2 RENAME_NOREPLACE, with a checked fallback for filesystems
  that don't support the flag).
- copy_verified(): copy to a new file, fsync, re-read and compare BLAKE3 hashes.
"""

from __future__ import annotations

import ctypes
import errno
import os
import shutil
from collections.abc import Callable

from blake3 import blake3

AT_FDCWD = -100
RENAME_NOREPLACE = 1
CHUNK = 1024 * 1024

try:
    _libc = ctypes.CDLL(None, use_errno=True)
    _renameat2 = getattr(_libc, "renameat2", None)
    if _renameat2 is not None:
        _renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        _renameat2.restype = ctypes.c_int
except OSError:  # pragma: no cover
    _renameat2 = None


def rename_noreplace(src: str, dst: str) -> None:
    """Rename src to dst; raise FileExistsError instead of replacing an existing dst."""
    if _renameat2 is not None:
        rc = _renameat2(AT_FDCWD, os.fsencode(src), AT_FDCWD, os.fsencode(dst), RENAME_NOREPLACE)
        if rc == 0:
            return
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise FileExistsError(err, "A file with that name already exists", dst)
        if err not in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
            raise OSError(err, os.strerror(err), src, None, dst)
    # The filesystem doesn't support the flag: check, then rename.
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, "A file with that name already exists", dst)
    os.rename(src, dst)


def fsync_dir(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass  # some filesystems (FUSE) don't support fsync on directories
    finally:
        os.close(fd)


def hash_file(path: str, checkpoint: Callable[[], None] | None = None) -> str:
    h = blake3()
    with open(path, "rb") as fh:
        while True:
            if checkpoint:
                checkpoint()
            buf = fh.read(CHUNK)
            if not buf:
                return h.hexdigest()
            h.update(buf)


class VerifyError(OSError):
    pass


def copy_verified(src: str, dst: str, checkpoint: Callable[[], None] | None = None,
                  on_bytes: Callable[[int], None] | None = None,
                  hasher: Callable[..., str] = hash_file) -> str:
    """Copy src to a NEW file dst (fails if dst exists), fsync it, then re-read both
    and compare BLAKE3. Returns the hash. On any failure the new file is removed
    (it is our own partial copy; the source is never touched)."""
    created = False
    try:
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        created = True
        h = blake3()
        with open(src, "rb") as fin, os.fdopen(fd, "wb") as fout:
            while True:
                if checkpoint:
                    checkpoint()
                buf = fin.read(CHUNK)
                if not buf:
                    break
                h.update(buf)
                fout.write(buf)
                if on_bytes:
                    on_bytes(len(buf))
            fout.flush()
            os.fsync(fout.fileno())
        src_hash = h.hexdigest()
        try:
            shutil.copystat(src, dst)  # mtime and mode; FAT/exFAT can't keep everything
        except OSError:
            st = os.stat(src)
            os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
        # Drop the copy from the page cache where possible so we verify what hit the disk.
        try:
            vfd = os.open(dst, os.O_RDONLY)
            os.posix_fadvise(vfd, 0, 0, os.POSIX_FADV_DONTNEED)
            os.close(vfd)
        except (OSError, AttributeError):
            pass
        dst_hash = hasher(dst, checkpoint)
        if dst_hash != src_hash:
            raise VerifyError(errno.EIO, "The copy did not match the original (verification failed)")
        return src_hash
    except BaseException:
        if created:
            try:
                os.unlink(dst)  # only ever our own incomplete/failed copy
            except OSError:
                pass
        raise
