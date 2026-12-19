"""Removing empty folders through the Plan and the journaled executor, and undoing it."""

import os
import time

import pytest
from conftest import fake_topdirs, make_drive, present, write

from mediasweep.core import emptydirs as ed
from mediasweep.core import executor as ex
from mediasweep.core import fsops
from mediasweep.core.config import Config
from mediasweep.core.history import History
from mediasweep.core.plan import validate
from mediasweep.core.trash import Trasher

LATER = time.time_ns() + 30 * ed.DAY_NS


@pytest.fixture
def w(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1", label="Disk")
    trasher = Trasher(topdir_of=fake_topdirs(root), uid=1000)
    history = History(tmp_path / "_h" / "history.db")

    class W:
        pass
    w = W()
    w.root, w.d, w.t, w.h = root, d, trasher, history

    def plan():
        res = ed.find_empty_dirs([str(root)], [d], Config(), now_ns=LATER, drive_present=present)
        return validate(ed.build_plan(res), free_space=lambda dr: 10**12)
    w.plan = plan
    yield w
    history.close()


def tree(root):
    out = []
    for r, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith(".Trash")]
        out += [os.path.relpath(os.path.join(r, x), root) + "/" for x in dirs]
        out += [os.path.relpath(os.path.join(r, f), root) for f in files]
    return sorted(out)


def test_apply_and_undo_round_trip(w):
    (w.root / "A").mkdir()
    (w.root / "B" / "x" / "y").mkdir(parents=True)
    write(w.root / "B" / "Thumbs.db", b"thumbs")
    write(w.root / "keep.txt", "k")
    before = tree(w.root)
    p = w.plan()
    assert p.kind == "empty-folders" and p.title == "Remove 2 empty folders"
    assert [(m.action, m.checked, m.problems) for m in p.moves] == [("rmdir", True, []), ("rmdir", True, [])]
    assert p.moves[1].info["details"] == "2 empty folders inside · only Thumbs.db"
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert tree(w.root) == ["keep.txt"] and rep.done == 2 and not rep.failed
    assert (w.root / ".Trash-1000" / "files" / "Thumbs.db").read_bytes() == b"thumbs"
    assert [o.op for o in w.h.ops(rep.batch_id)] == ["rmdir", "trash", "rmdir", "rmdir", "rmdir"]
    assert w.h.batch(rep.batch_id).folders == 4
    undo = ex.undo_batch(w.h, rep.batch_id, [w.d], trasher=w.t)
    assert not undo.problems
    assert tree(w.root) == before
    assert (w.root / "B" / "Thumbs.db").read_bytes() == b"thumbs"


def test_file_added_after_preview_skips_row(w):
    (w.root / "A").mkdir()
    (w.root / "B" / "x" / "y").mkdir(parents=True)
    write(w.root / "B" / "Thumbs.db", "t")
    p = w.plan()
    write(w.root / "B" / "x" / "new.txt", "new")
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert rep.failed == [(str(w.root / "B"), "Something was added since the preview")]
    assert not (w.root / "A").exists()
    assert (w.root / "B" / "Thumbs.db").exists() and (w.root / "B" / "x" / "y").is_dir()
    assert [o.op for o in w.h.ops(rep.batch_id)] == ["rmdir"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write into read-only folders")
def test_validate_problems(w):
    (w.root / "plain").mkdir()
    (w.root / "ro-parent" / "inside").mkdir(parents=True)
    write(w.root / "ro-parent" / "real.txt", "keeps ro-parent")
    write(w.root / "custom" / "desktop.ini", "[.ShellClassInfo]\r\n")
    (w.root / "gone").mkdir()
    p = w.plan()
    by = {os.path.basename(m.src): m for m in p.moves}
    os.rmdir(w.root / "gone")
    os.symlink(w.root / "plain", w.root / "gone")
    os.chmod(w.root / "ro-parent", 0o555)
    os.chmod(w.root / "custom", 0o555)
    try:
        validate(p, free_space=lambda dr: 10**12)
        assert by["plain"].problems == []
        assert by["inside"].problems == [fsops.READ_ONLY_FOLDER]
        assert by["custom"].problems == [fsops.READ_ONLY_FOLDER]
        assert by["gone"].problems == ["Is a symlink (left alone)"]
    finally:
        os.chmod(w.root / "ro-parent", 0o755)
        os.chmod(w.root / "custom", 0o755)


def test_leftover_names_case_insensitive_on_recheck(tmp_path):
    root = tmp_path / "ntfs"
    d = make_drive(root, "NTFS-1", fstype="ntfs3")
    write(root / "Pics" / "Thumbs.db", "t")
    h = History(tmp_path / "_h" / "history.db")
    res = ed.find_empty_dirs([str(root)], [d], Config(), now_ns=LATER, drive_present=present)
    p = validate(ed.build_plan(res), free_space=lambda dr: 10**12)
    os.rename(root / "Pics" / "Thumbs.db", root / "Pics" / "THUMBS.DB")   # how Windows may write it back
    rep = ex.apply_plan(p, h, trasher=Trasher(topdir_of=fake_topdirs(root), uid=1000))
    h.close()
    assert not rep.failed and not (root / "Pics").exists()


def test_unticked_rows(w):
    e = ed.EmptyDir(str(w.root / "new"), w.d, [], [], 0, unticked=ed.CHANGED)
    (w.root / "new").mkdir()
    p = ed.build_plan(ed.EmptyResult(dirs=[e]))
    assert p.title == "Remove 1 empty folder"
    assert p.moves[0].checked is False and p.moves[0].info["details"] == "empty · Changed this week"


def test_emptied_recently(w):
    write(w.root / "Pics" / "2019" / "a.jpg", "a")
    batch = w.h.start_batch("trash", "t")
    op = w.h.add_op(batch, 1, "trash", "DISK-1", "Disk", "Pics/2019/a.jpg", 1)
    w.h.finish_op(op, "done")
    now = time.time()
    assert ed.emptied_recently(w.h, [w.d], now=now) == {str(w.root / "Pics" / "2019"), str(w.root / "Pics")}
    assert ed.emptied_recently(w.h, [w.d], now=now + 10 * 86400) == set()


def test_folder_swapped_for_a_link_after_preview(w, tmp_path):
    write(w.root / "A" / "keep.txt", "k")
    (w.root / "A" / "b").mkdir()
    p = w.plan()
    assert [os.path.basename(m.src) for m in p.moves] == ["b"]
    (tmp_path / "X" / "b").mkdir(parents=True)
    os.rename(w.root / "A", tmp_path / "A-moved")
    os.symlink(tmp_path / "X", w.root / "A")
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert (tmp_path / "X" / "b").is_dir()                     # never in the preview: left alone
    assert rep.failed and rep.failed[0][1] == ex.CHANGED_SINCE_PREVIEW


def test_phone_rows_refused(w, tmp_path, monkeypatch):
    gvfs = tmp_path / "gvfs"
    monkeypatch.setenv("MEDIASWEEP_GVFS_DIR", str(gvfs))
    folder = gvfs / "mtp:host=Phone_1" / "DCIM" / "empty"
    folder.mkdir(parents=True)
    sys_disk = make_drive(tmp_path, "SYS-1")
    phone = make_drive(tmp_path / "phone", "phone:p1", fstype="mtp")
    (tmp_path / "phone" / "Old").mkdir()
    rows = [ed.EmptyDir(str(folder), sys_disk, [], [], 0), ed.EmptyDir(str(tmp_path / "phone" / "Old"), phone, [], [], 0)]
    p = validate(ed.build_plan(ed.EmptyResult(dirs=rows)), free_space=lambda dr: 10**12)
    assert [m.problems for m in p.moves] == [[ex.PHONE_REFUSED], [ex.PHONE_REFUSED]]
    for m in p.moves:
        m.problems = []                                         # even if validate were skipped
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert folder.is_dir() and (tmp_path / "phone" / "Old").is_dir()
    assert [why for _, why in rep.failed] == [ex.PHONE_REFUSED, ex.PHONE_REFUSED]


def test_leftover_that_grew_is_left_alone(w):
    write(w.root / "Mac" / "._photo.jpg", b"x" * 100)
    (w.root / "Mac" / "sub").mkdir()
    p = w.plan()
    assert p.moves[0].info["leftovers"] == [str(w.root / "Mac" / "._photo.jpg")]
    write(w.root / "Mac" / "._photo.jpg", b"x" * 10_000)         # now someone's real file, not a Mac leftover
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert rep.failed == [(str(w.root / "Mac"), ex.LEFTOVER_CHANGED)]
    assert (w.root / "Mac" / "._photo.jpg").stat().st_size == 10_000 and (w.root / "Mac" / "sub").is_dir()
    assert not rep.trashed and w.h.ops(rep.batch_id) == []
