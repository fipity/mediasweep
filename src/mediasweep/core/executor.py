"""Apply a Plan, undo a batch, and reconcile interrupted batches.

Every operation is written to history as "pending" before it happens, then
marked done/failed. Guarantees:

- Never overwrites: renames use RENAME_NOREPLACE; copies use O_EXCL.
- Same drive: a plain rename (instant, nothing copied).
- Other drive: copy to a temporary name -> fsync -> re-read and compare BLAKE3 ->
  rename into place -> only then move the ORIGINAL to its drive's Trash.
- Nothing is ever permanently deleted. The only files removed are mediasweep's
  own partial copies that failed verification. Folders are only ever removed
  with os.rmdir (which refuses non-empty folders): ones mediasweep created, and
  ones a batch left empty (plan.cleanup_dirs, logged as "rmdir", undo recreates).
- Files a plan marks action="trash" go to their own drive's Trash (undoable).
- action="copy" (phone import): verified copy into place; the original is never touched (a phone
  has no Trash). Undo puts the copy in its drive's Trash. A phone is never anything but copied from.
- action="remux" (subtitles embedded): ffmpeg writes a new file under a temporary name in the
  same folder -> fsync -> verified with ffprobe -> the ORIGINAL goes to its drive's Trash -> the
  new file takes its name. Undo puts the new file in the Trash and restores the original.
- Undo runs in reverse order and refuses to touch anything changed since.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass, field

from . import applog, space
from .drives import Drive
from .emptydirs import is_leftover
from .fsnames import family, name_key
from .fsops import copy_verified, fsync_dir, hash_file, rename_noreplace
from .phones import is_phone
from .history import DONE, FAILED, PENDING, RESTORED, SKIPPED, History, Op
from .plan import PHONE_REFUSED, FileMove, Plan, _Listing, make_move, on_phone
from .scanner import Cancelled, ScanControl
from .trash import Trasher, read_trashinfo

PARTIAL_PREFIX = ".mediasweep-partial-"


@dataclass
class ApplyReport:
    batch_id: int
    done: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    notes: list[tuple[str, str]] = field(default_factory=list)
    moved: dict[str, str] = field(default_factory=dict)  # src -> dst for successful moves
    trashed: list[str] = field(default_factory=list)
    removed_dirs: list[str] = field(default_factory=list)
    log_path: str | None = None
    cancelled: bool = False


@dataclass
class UndoReport:
    undone: int = 0
    problems: list[tuple[str, str]] = field(default_factory=list)


def _rel(path: str, drive: Drive) -> str:
    return os.path.relpath(path, drive.mountpoint)


def _exists_on(path: str, drive: Drive) -> bool:
    fam = family(drive.fstype)
    return _Listing().exists(path, fam) or os.path.lexists(path)


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------

def apply_plan(plan: Plan, history: History, trasher: Trasher | None = None,
               control: ScanControl | None = None,
               progress: Callable[[int, int, str], None] | None = None,
               hasher: Callable[..., str] = hash_file) -> ApplyReport:
    trasher = trasher or Trasher()
    control = control or ScanControl()
    moves = plan.active()
    batch = history.start_batch(plan.kind, plan.title)
    report = ApplyReport(batch_id=batch, log_path=history.batch(batch).log_path)
    seq = 0

    def next_seq() -> int:
        nonlocal seq
        seq += 1
        return seq

    try:
        for i, m in enumerate(moves):
            control.checkpoint()
            if progress:
                progress(i, len(moves), m.src)
                control.checkpoint()  # honour a Cancel pressed while the last file was moving
            if m.action == "rmdir":
                _remove_folder(m, history, batch, next_seq, trasher, report)
                continue
            if m.action == "trash" and "folder" in m.info:
                reason = _folder_precheck(m)
            else:
                reason = _precheck(m)
            if reason:
                kind = {"trash": "trash", "copy": "copy"}.get(m.action, "move")
                op = history.add_op(batch, next_seq(), kind,
                                    m.src_drive.uuid, m.src_drive.display_name,
                                    m.src_rel, m.size, dst_rel=m.dst_rel, dst_drive_uuid=m.dst_drive.uuid,
                                    dst_drive_label=m.dst_drive.display_name)
                history.finish_op(op, SKIPPED, error=reason)
                report.failed.append((m.src, reason))
                continue
            try:
                if m.action == "trash":
                    _trash(m, history, batch, next_seq(), trasher, folder="folder" in m.info)
                    report.done += 1
                    report.trashed.append(m.src)
                    continue
                if m.action == "remux":
                    _remux(m, history, batch, next_seq(), trasher, control)
                    report.done += 1
                    report.moved[m.src] = m.dst
                    continue
                _make_parents(m, history, batch, next_seq)
                if m.action == "copy":
                    _copy(m, history, batch, next_seq(), control, hasher)
                elif m.cross_drive:
                    note = _copy_move(m, history, batch, next_seq(), trasher, control, hasher)
                    if note:
                        report.notes.append((m.src, note))
                else:
                    _move(m, history, batch, next_seq())
            except Cancelled:
                raise
            except OSError as exc:
                report.failed.append((m.src, exc.strerror or str(exc)))
                continue
            report.done += 1
            report.moved[m.src] = m.dst
        if plan.cleanup_dirs:
            drives = {m.src_drive.uuid: m.src_drive for m in plan.moves}
            report.removed_dirs = _remove_empty_dirs(plan.cleanup_dirs, list(drives.values()), history, batch,
                                                     next_seq)
    except Cancelled:
        report.cancelled = True
    finally:
        history.finish_batch(batch)
    return report


def _trash(m: FileMove, history: History, batch: int, seq: int, trasher: Trasher, folder: bool = False) -> None:
    op = history.add_op(batch, seq, "trash", m.src_drive.uuid, m.src_drive.display_name, m.src_rel, m.size)
    try:
        t = trasher.trash(m.src, folder=folder)
    except OSError as exc:
        history.finish_op(op, FAILED, error=exc.strerror or str(exc))
        raise
    history.finish_op(op, DONE, dst_rel=_rel(t.trashed_path, m.src_drive), info_rel=_rel(t.info_path, m.src_drive))


FOLDER_CHANGED = "Something changed in the folder since the look"


def _folder_precheck(m: FileMove) -> str | None:
    """A whole folder from the Space page: it must be the very folder that was looked at (not a link or a
    replacement), hold the same files, bytes and newest change, and have no other drive mounted inside."""
    if on_phone(m):
        return PHONE_REFUSED
    try:
        st = os.lstat(m.src)
    except OSError:
        return "The folder is missing"
    if not stat.S_ISDIR(st.st_mode) or os.path.realpath(m.src) != m.info.get("real", m.src):
        return CHANGED_SINCE_PREVIEW
    summary = space.folder_summary(m.src)
    if summary[3] or tuple(summary[:3]) != tuple(m.info["folder"]):
        return FOLDER_CHANGED
    return None


ADDED_SINCE_PREVIEW = "Something was added since the preview"
CHANGED_SINCE_PREVIEW = "The folder was moved or replaced since the preview"
LEFTOVER_CHANGED = "A leftover file grew since the preview, so it may be someone's real file now"


def _remove_folder(m: FileMove, history: History, batch: int, next_seq, trasher: Trasher,
                   report: ApplyReport) -> None:
    """An empty-folder row: check again that only the recorded leftovers and empty folders are there, send the
    leftovers to the Trash, then os.rmdir each folder, deepest first. Anything new leaves the whole row alone."""
    if on_phone(m):
        report.failed.append((m.src, PHONE_REFUSED))
        return
    if os.path.realpath(m.src) != m.info.get("real", m.src):
        # a folder on the way there became a link (or it moved): it would now lead somewhere never previewed
        report.failed.append((m.src, CHANGED_SINCE_PREVIEW))
        return
    drive, fam = m.src_drive, family(m.src_drive.fstype)
    dirs = m.info.get("dirs", [m.src])
    want_dirs: dict[str, set[str]] = {}
    want_files: dict[str, set[str]] = {}
    for d in dirs:
        want_dirs.setdefault(os.path.dirname(d), set()).add(name_key(os.path.basename(d), fam))
    for p in m.info.get("leftovers", []):
        want_files.setdefault(os.path.dirname(p), set()).add(name_key(os.path.basename(p), fam))
    leftovers: list[str] = []      # as they are named on disk now (Windows may have changed the case)
    for d in dirs:
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError as exc:
            report.failed.append((m.src, exc.strerror or str(exc)))
            return
        for e in entries:
            k = name_key(e.name, fam)
            if e.is_dir(follow_symlinks=False) and k in want_dirs.get(d, ()):
                continue
            if e.is_file(follow_symlinks=False) and k in want_files.get(d, ()):
                if not is_leftover(e.name, e.stat(follow_symlinks=False).st_size):
                    report.failed.append((m.src, LEFTOVER_CHANGED))
                    return
                leftovers.append(e.path)
                continue
            report.failed.append((m.src, ADDED_SINCE_PREVIEW))
            return
    for p in leftovers:
        try:
            _trash(make_move(p, p, [drive], action="trash"), history, batch, next_seq(), trasher)
        except OSError as exc:
            report.failed.append((m.src, exc.strerror or str(exc)))
            return
        report.trashed.append(p)
    for d in dirs:
        op = history.add_op(batch, next_seq(), "rmdir", drive.uuid, drive.display_name, _rel(d, drive), 0)
        try:
            os.rmdir(d)    # refuses a folder that isn't empty
        except OSError as exc:
            history.finish_op(op, FAILED, error=exc.strerror or str(exc))
            report.failed.append((m.src, exc.strerror or str(exc)))
            return
        history.finish_op(op, DONE)
        report.removed_dirs.append(d)
    report.done += 1


def _remove_empty_dirs(dirs: list[str], drives: list[Drive], history: History, batch: int, next_seq) -> list[str]:
    """os.rmdir each folder that is now empty, deepest first. Never touches a non-empty folder."""
    removed = []
    for d in sorted(set(dirs), key=lambda p: (-p.count("/"), p)):
        drive = max((dr for dr in drives if d.startswith(dr.mountpoint.rstrip("/") + "/")),
                    key=lambda dr: len(dr.mountpoint), default=None)
        if drive is None or os.path.islink(d) or not os.path.isdir(d):
            continue
        try:
            if os.listdir(d):
                continue
        except OSError:
            continue
        op = history.add_op(batch, next_seq(), "rmdir", drive.uuid, drive.display_name, _rel(d, drive), 0)
        try:
            os.rmdir(d)
        except OSError as exc:
            history.finish_op(op, FAILED, error=exc.strerror or str(exc))
            continue
        history.finish_op(op, DONE)
        removed.append(d)
    return removed


def _precheck(m: FileMove) -> str | None:
    try:
        st = os.lstat(m.src)
    except OSError:
        return "The original file is missing"
    if not stat.S_ISREG(st.st_mode):
        return "Not a regular file"
    if st.st_size != m.size or st.st_mtime_ns != m.mtime_ns:
        return "Changed since the preview was made"
    if is_phone(m.src_drive) and m.action != "copy":
        return "Files on a phone are only ever copied, never moved or deleted"
    if is_phone(m.dst_drive):
        return "mediasweep doesn't write to phones"
    if m.action == "trash":
        return None
    fam = family(m.dst_drive.fstype)
    same_file = (not m.cross_drive and os.path.dirname(m.src) == os.path.dirname(m.dst)
                 and name_key(os.path.basename(m.src), fam) == name_key(os.path.basename(m.dst), fam))
    if not same_file and _exists_on(m.dst, m.dst_drive):
        return "A file with this name now exists there"
    return None


def _make_parents(m: FileMove, history: History, batch: int, next_seq) -> None:
    missing = []
    d = os.path.dirname(m.dst)
    while len(d) > len(m.dst_drive.mountpoint.rstrip("/")) and not os.path.isdir(d):
        missing.append(d)
        d = os.path.dirname(d)
    for d in reversed(missing):
        op = history.add_op(batch, next_seq(), "mkdir", m.dst_drive.uuid, m.dst_drive.display_name,
                            _rel(d, m.dst_drive), 0)
        try:
            os.mkdir(d)
        except FileExistsError:
            history.finish_op(op, SKIPPED, error="Folder already existed")
            continue
        except OSError as exc:
            history.finish_op(op, FAILED, error=exc.strerror or str(exc))
            raise
        history.finish_op(op, DONE)


def _move(m: FileMove, history: History, batch: int, seq: int) -> None:
    op = history.add_op(batch, seq, "move", m.src_drive.uuid, m.src_drive.display_name, m.src_rel, m.size,
                        dst_rel=m.dst_rel, dst_drive_uuid=m.dst_drive.uuid,
                        dst_drive_label=m.dst_drive.display_name)
    try:
        if os.path.lexists(m.dst) and os.path.samefile(m.src, m.dst):
            os.rename(m.src, m.dst)  # case-only change on a case-insensitive drive
        else:
            rename_noreplace(m.src, m.dst)
        fsync_dir(os.path.dirname(m.dst))
    except OSError as exc:
        history.finish_op(op, FAILED, error=exc.strerror or str(exc))
        raise
    history.finish_op(op, DONE, mtime_ns=os.lstat(m.dst).st_mtime_ns)


def _copy_move(m: FileMove, history: History, batch: int, seq: int, trasher: Trasher,
               control: ScanControl, hasher) -> str | None:
    op = history.add_op(batch, seq, "copy_move", m.src_drive.uuid, m.src_drive.display_name, m.src_rel,
                        m.size, dst_rel=m.dst_rel, dst_drive_uuid=m.dst_drive.uuid,
                        dst_drive_label=m.dst_drive.display_name)
    tmp = os.path.join(os.path.dirname(m.dst), f"{PARTIAL_PREFIX}{op}")
    try:
        digest = copy_verified(m.src, tmp, checkpoint=control.checkpoint, hasher=hasher)
        try:
            rename_noreplace(tmp, m.dst)
        except OSError:
            os.unlink(tmp)  # our own verified copy that couldn't take its name
            raise
        fsync_dir(os.path.dirname(m.dst))
    except Cancelled:
        history.finish_op(op, FAILED, error="Cancelled before the copy finished; original untouched")
        raise
    except OSError as exc:
        history.finish_op(op, FAILED, error=(exc.strerror or str(exc)) + "; original untouched")
        raise
    dst_mtime = os.lstat(m.dst).st_mtime_ns
    # The copy is safe on the other drive. Only now move the original to its Trash.
    st = os.lstat(m.src)
    if st.st_size != m.size or st.st_mtime_ns != m.mtime_ns:
        note = "Copied and verified, but the original changed meanwhile, so it was kept"
        history.finish_op(op, DONE, error=note, mtime_ns=dst_mtime, hash=digest)
        return note
    try:
        t = trasher.trash(m.src)
    except OSError as exc:
        note = f"Copied and verified, but the original couldn't go to the Trash: {exc.strerror or exc}"
        history.finish_op(op, DONE, error=note, mtime_ns=dst_mtime, hash=digest)
        return note
    history.finish_op(op, DONE, mtime_ns=dst_mtime, hash=digest,
                      trash_rel=_rel(t.trashed_path, m.src_drive), trash_info_rel=_rel(t.info_path, m.src_drive))
    return None


def _copy(m: FileMove, history: History, batch: int, seq: int, control: ScanControl, hasher) -> None:
    """Copy to a temporary name, verify, rename into place. The original stays as it is."""
    op = history.add_op(batch, seq, "copy", m.src_drive.uuid, m.src_drive.display_name, m.src_rel, m.size,
                        dst_rel=m.dst_rel, dst_drive_uuid=m.dst_drive.uuid, dst_drive_label=m.dst_drive.display_name)
    tmp = os.path.join(os.path.dirname(m.dst), f"{PARTIAL_PREFIX}{op}")
    try:
        digest = copy_verified(m.src, tmp, checkpoint=control.checkpoint, hasher=hasher)
        try:
            rename_noreplace(tmp, m.dst)
        except OSError:
            os.unlink(tmp)  # our own verified copy that couldn't take its name
            raise
        fsync_dir(os.path.dirname(m.dst))
    except Cancelled:
        history.finish_op(op, FAILED, error="Cancelled before the copy finished")
        raise
    except OSError as exc:
        history.finish_op(op, FAILED, error=exc.strerror or str(exc))
        raise
    history.finish_op(op, DONE, mtime_ns=os.lstat(m.dst).st_mtime_ns, hash=digest)


def _remux(m: FileMove, history: History, batch: int, seq: int, trasher: Trasher, control: ScanControl) -> None:
    from .media import embed

    op = history.add_op(batch, seq, "remux", m.src_drive.uuid, m.src_drive.display_name, m.src_rel, m.size,
                        dst_rel=m.dst_rel, dst_drive_uuid=m.dst_drive.uuid, dst_drive_label=m.dst_drive.display_name)
    tmp = os.path.join(os.path.dirname(m.dst), f"{PARTIAL_PREFIX}{op}")
    subs = m.info.get("embed") or []

    def fail(why: str, exc_type=OSError):
        if os.path.lexists(tmp):
            os.unlink(tmp)  # our own unfinished/unverified file
        history.finish_op(op, FAILED, error=why + "; original untouched")
        return exc_type(5, why)

    try:
        before = embed.streams(m.src)
        embed.remux(m.src, subs, tmp, checkpoint=control.checkpoint, before=before, final=m.dst)
        embed.sync_wait(tmp)
        problem = embed.verify(before, m.size, tmp, subs)
    except Cancelled:
        fail("Cancelled before the new file was finished")
        raise
    except OSError as exc:
        raise fail(exc.strerror or str(exc))
    if problem:
        raise fail(problem)
    st = os.lstat(m.src)
    if st.st_size != m.size or st.st_mtime_ns != m.mtime_ns:
        raise fail("The original changed meanwhile")
    try:  # keep the original's date and permissions
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.chmod(tmp, stat.S_IMODE(st.st_mode))
    except OSError:   # FAT/exFAT can't take every mode; the file itself is fine
        applog.warn("Couldn't give %s the original's date or permissions", m.dst)
    # The new file is verified. Now: original -> Trash, new file -> its name.
    try:
        t = trasher.trash(m.src)
    except OSError as exc:
        raise fail(f"The original couldn't go to the Trash ({exc.strerror or exc})")
    try:
        rename_noreplace(tmp, m.dst)
        fsync_dir(os.path.dirname(m.dst))
    except OSError as exc:
        try:
            trasher.restore(t.trashed_path, t.info_path, m.src)
        except OSError:
            history.finish_op(op, FAILED, error=f"The new file couldn't take its name ({exc.strerror or exc}); "
                              f"the original is in the Trash and the new file is at {tmp}",
                              trash_rel=_rel(t.trashed_path, m.src_drive),
                              trash_info_rel=_rel(t.info_path, m.src_drive))
            raise
        raise fail(f"The new file couldn't take its name ({exc.strerror or exc})")
    new = os.lstat(m.dst)
    history.finish_op(op, DONE, mtime_ns=new.st_mtime_ns, dst_size=new.st_size,
                      trash_rel=_rel(t.trashed_path, m.src_drive), trash_info_rel=_rel(t.info_path, m.src_drive))


# ---------------------------------------------------------------------------
# Undo
# ---------------------------------------------------------------------------

def undo_batch(history: History, batch_id: int, drives: list[Drive], trasher: Trasher | None = None,
               op_ids: set[int] | None = None) -> UndoReport:
    """Put a batch back, newest operation first. Never overwrites; skips anything changed since."""
    trasher = trasher or Trasher()
    by_uuid = {d.uuid: d for d in drives if os.path.isdir(d.mountpoint)}
    report = UndoReport()
    for op in reversed(history.ops(batch_id)):
        if op.status != DONE:
            continue
        if op.op == "mkdir":
            _undo_mkdir(op, by_uuid, history)
            continue
        if op.op == "rmdir":
            _undo_rmdir(op, by_uuid, history)
            continue
        if op_ids is not None and op.id not in op_ids:
            continue
        if op.op == "copy":  # only the copy is undone; the phone needn't be connected
            if op.target_drive not in by_uuid:
                report.problems.append((op.src_rel, f"Plug in {op.dst_drive_label or op.target_drive} first"))
                continue
            copy = os.path.join(by_uuid[op.target_drive].mountpoint, op.dst_rel or "")
            try:
                _check_unchanged(copy, op)
                trasher.trash(copy)  # to its drive's Trash, not deleted
            except OSError as exc:
                report.problems.append((copy, exc.strerror or str(exc)))
                continue
            history.set_op_status(op.id, RESTORED)
            report.undone += 1
            continue
        missing = [u for u in {op.drive_uuid, op.target_drive} if u not in by_uuid]
        if missing:
            label = op.drive_label if op.drive_uuid in missing else op.dst_drive_label
            report.problems.append((op.src_rel, f"Plug in {label or missing[0]} first"))
            continue
        src_drive, dst_drive = by_uuid[op.drive_uuid], by_uuid[op.target_drive]
        original = os.path.join(src_drive.mountpoint, op.src_rel)
        try:
            if op.op == "trash":
                trasher.restore(os.path.join(src_drive.mountpoint, op.dst_rel or ""),
                                os.path.join(src_drive.mountpoint, op.info_rel or ""), original)
            elif op.op == "move":
                current = os.path.join(dst_drive.mountpoint, op.dst_rel or "")
                _check_unchanged(current, op)
                _check_free(original, src_drive)
                os.makedirs(os.path.dirname(original), exist_ok=True)
                rename_noreplace(current, original)
            elif op.op == "copy_move":
                copy = os.path.join(dst_drive.mountpoint, op.dst_rel or "")
                if op.trash_rel:
                    _check_free(original, src_drive)
                    trasher.restore(os.path.join(src_drive.mountpoint, op.trash_rel),
                                    os.path.join(src_drive.mountpoint, op.trash_info_rel or ""), original)
                if os.path.lexists(copy):
                    try:
                        _check_unchanged(copy, op)
                        trasher.trash(copy)  # the copy goes to its drive's Trash, not deleted
                    except OSError as exc:
                        report.problems.append((copy, f"Original is back; the copy was left: {exc.strerror or exc}"))
            elif op.op == "remux":
                _undo_remux(op, src_drive, original, trasher)
            else:
                continue
        except OSError as exc:
            report.problems.append((original, exc.strerror or str(exc)))
            continue
        history.set_op_status(op.id, RESTORED)
        report.undone += 1
    history.finish_batch(batch_id)
    return report


def _undo_remux(op: Op, drive: Drive, original: str, trasher: Trasher) -> None:
    new = os.path.join(drive.mountpoint, op.dst_rel or "")
    if not op.trash_rel:
        raise OSError(2, "mediasweep doesn't know where the original went", original)
    trashed = os.path.join(drive.mountpoint, op.trash_rel)
    if not os.path.lexists(trashed):
        raise FileNotFoundError(2, "The original is no longer in the Trash", original)
    st = os.lstat(new) if os.path.lexists(new) else None
    if st is not None:
        if st.st_size != (op.dst_size or st.st_size) or (op.mtime_ns and st.st_mtime_ns != op.mtime_ns):
            raise OSError(1, "The file with subtitles has changed since, so it was left alone", new)
    if new != original:
        _check_free(original, drive)
    moved = trasher.trash(new) if st is not None else None  # the subtitled copy goes to the Trash too
    try:
        trasher.restore(trashed, os.path.join(drive.mountpoint, op.trash_info_rel or ""), original)
    except OSError:
        if moved:
            trasher.restore(moved.trashed_path, moved.info_path, new)
        raise


def _check_unchanged(path: str, op: Op) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise FileNotFoundError(2, "It's no longer where mediasweep put it", path)
    if st.st_size != op.size or (op.mtime_ns and st.st_mtime_ns != op.mtime_ns):
        raise OSError(1, "It has changed since, so it was left alone", path)


def _check_free(path: str, drive: Drive) -> None:
    if _exists_on(path, drive):
        raise FileExistsError(17, "Something already exists at the original path", path)


def _undo_mkdir(op: Op, by_uuid: dict[str, Drive], history: History) -> None:
    drive = by_uuid.get(op.drive_uuid)
    if drive is None:
        return
    try:
        os.rmdir(os.path.join(drive.mountpoint, op.src_rel))  # only succeeds if empty
    except OSError as exc:
        if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT):   # not empty / gone: expected
            applog.warn("Undo couldn't remove the folder %s", op.src_rel)
        return
    history.set_op_status(op.id, RESTORED)


def _undo_rmdir(op: Op, by_uuid: dict[str, Drive], history: History) -> None:
    drive = by_uuid.get(op.drive_uuid)
    if drive is None:
        return
    path = os.path.join(drive.mountpoint, op.src_rel)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        applog.warn("Undo couldn't recreate the folder %s", op.src_rel)
        return
    history.set_op_status(op.id, RESTORED)


# ---------------------------------------------------------------------------
# Crash recovery
# ---------------------------------------------------------------------------

def recover_interrupted(history: History, drives: list[Drive], trasher: Trasher | None = None) -> int:
    """Work out what really happened to operations left 'pending' by a crash."""
    trasher = trasher or Trasher()
    by_uuid = {d.uuid: d for d in drives if os.path.isdir(d.mountpoint)}
    fixed = 0
    for op in history.pending_ops():
        src_drive, dst_drive = by_uuid.get(op.drive_uuid), by_uuid.get(op.target_drive)
        if op.op == "copy" and dst_drive is not None:
            target = os.path.join(dst_drive.mountpoint, op.dst_rel or "")
            partial = os.path.join(os.path.dirname(target), f"{PARTIAL_PREFIX}{op.id}")
            if os.path.lexists(partial):
                os.unlink(partial)  # our own unverified partial copy
                history.finish_op(op.id, FAILED, error="Interrupted before the copy finished")
            elif op.dst_rel and os.path.lexists(target):  # only renamed into place after verifying
                history.finish_op(op.id, DONE, mtime_ns=os.lstat(target).st_mtime_ns,
                                  error="Recovered after an interruption")
            else:
                history.finish_op(op.id, FAILED, error="Interrupted before it happened")
            fixed += 1
            continue
        if src_drive is None or dst_drive is None:
            continue  # wait until the drive is plugged in
        original = os.path.join(src_drive.mountpoint, op.src_rel)
        target = os.path.join(dst_drive.mountpoint, op.dst_rel) if op.dst_rel else None
        if op.op == "mkdir":
            if os.path.isdir(original):
                history.finish_op(op.id, DONE)
            else:
                history.finish_op(op.id, FAILED, error="Interrupted")
        elif op.op == "rmdir":
            if os.path.isdir(original):
                history.finish_op(op.id, FAILED, error="Interrupted; folder untouched")
            else:
                history.finish_op(op.id, DONE)
        elif op.op == "trash":
            if os.path.lexists(original):
                history.finish_op(op.id, FAILED, error="Interrupted before it happened; file untouched")
            else:
                found = find_in_trash(original, trasher)
                if found:
                    history.finish_op(op.id, DONE, dst_rel=_rel(found[0], src_drive),
                                      info_rel=_rel(found[1], src_drive), error="Recovered after an interruption")
                else:
                    history.finish_op(op.id, FAILED,
                                      error="Interrupted; file not found at its old path or in the Trash")
        elif op.op == "move":
            if target and os.path.lexists(target) and not os.path.lexists(original):
                history.finish_op(op.id, DONE, mtime_ns=os.lstat(target).st_mtime_ns,
                                  error="Recovered after an interruption")
            else:
                history.finish_op(op.id, FAILED, error="Interrupted before it happened; file untouched")
        elif op.op == "remux":
            partial = os.path.join(os.path.dirname(target), f"{PARTIAL_PREFIX}{op.id}") if target else None
            found = find_in_trash(original, trasher)
            if found and target and partial and os.path.lexists(partial) and not os.path.lexists(target):
                # Verified (the original is only trashed after verifying): finish the swap.
                rename_noreplace(partial, target)
                st = os.lstat(target)
                history.finish_op(op.id, DONE, mtime_ns=st.st_mtime_ns, dst_size=st.st_size,
                                  trash_rel=_rel(found[0], src_drive), trash_info_rel=_rel(found[1], src_drive),
                                  error="Recovered after an interruption")
            elif found and target and os.path.lexists(target) and not (partial and os.path.lexists(partial)):
                st = os.lstat(target)
                history.finish_op(op.id, DONE, mtime_ns=st.st_mtime_ns, dst_size=st.st_size,
                                  trash_rel=_rel(found[0], src_drive), trash_info_rel=_rel(found[1], src_drive),
                                  error="Recovered after an interruption")
            elif os.path.lexists(original) and not found:
                if partial and os.path.lexists(partial):
                    os.unlink(partial)  # our own unfinished file
                history.finish_op(op.id, FAILED, error="Interrupted before it happened; original untouched")
            else:
                history.finish_op(op.id, FAILED, error="Interrupted; check the original in the Trash"
                                  + (f" and the new file at {partial}" if partial and os.path.lexists(partial) else ""))
        elif op.op == "copy_move":
            partial = os.path.join(os.path.dirname(target), f"{PARTIAL_PREFIX}{op.id}") if target else None
            if partial and os.path.lexists(partial):
                os.unlink(partial)  # our own unverified partial copy
            found = None if os.path.lexists(original) else find_in_trash(original, trasher)
            if found and target and os.path.lexists(target):
                history.finish_op(op.id, DONE, mtime_ns=os.lstat(target).st_mtime_ns,
                                  trash_rel=_rel(found[0], src_drive), trash_info_rel=_rel(found[1], src_drive),
                                  error="Recovered after an interruption")
            elif os.path.lexists(original) and target and os.path.lexists(target):
                history.finish_op(op.id, FAILED, error="Interrupted after copying; original untouched. "
                                  f"Check the copy at {target}")
            else:
                history.finish_op(op.id, FAILED, error="Interrupted before it happened; original untouched")
        fixed += 1
    for batch_id in history.running_batches():
        if not any(o.status == PENDING for o in history.ops(batch_id)):
            history.finish_batch(batch_id)
    return fixed


def find_in_trash(original: str, trasher: Trasher) -> tuple[str, str] | None:
    parent = os.path.dirname(original)
    while not os.path.exists(parent):
        parent = os.path.dirname(parent)
    try:
        loc = trasher.location_for(parent)
    except OSError:
        return None
    if not os.path.isdir(loc.info_dir):
        return None
    for name in os.listdir(loc.info_dir):
        if not name.endswith(".trashinfo"):
            continue
        info = os.path.join(loc.info_dir, name)
        try:
            path, _ = read_trashinfo(info, loc.topdir)
        except OSError:
            continue
        if path == original:
            trashed = os.path.join(loc.files_dir, name[: -len(".trashinfo")])
            if os.path.lexists(trashed):
                return trashed, info
    return None
