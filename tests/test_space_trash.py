"""Space: ticked folders and files go to the Trash through the journaled executor, and come back with Undo."""

import os
import time

import pytest
from conftest import fake_topdirs, make_drive, present, write

from mediasweep.core import executor as ex
from mediasweep.core import fsops, space
from mediasweep.core.config import Config
from mediasweep.core.history import DONE, History
from mediasweep.core.plan import validate
from mediasweep.core.trash import Trasher, TrashError

MiB = 1 << 20


def blob(path, n):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x01" * n)
    return path


def tree(root):
    out = []
    for r, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith(".Trash")]
        out += [os.path.relpath(os.path.join(r, x), root) + "/" for x in dirs]
        out += [os.path.relpath(os.path.join(r, f), root) for f in files]
    return sorted(out)


@pytest.fixture
def w(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1", label="Data")

    class W:
        pass
    w = W()
    w.root, w.d = root, d
    w.t = Trasher(topdir_of=fake_topdirs(root), uid=1000)
    w.h = History(tmp_path / "_h" / "history.db")

    def plan(*rels):
        res = space.look_space([str(root)], [d], Config(), drive_present=present)
        return validate(space.build_plan(res, [str(root / r) for r in rels]), free_space=lambda dr: 10**12)
    w.plan = plan
    yield w
    w.h.close()


def make_tree(root):
    blob(root / "Old" / "a", MiB)
    blob(root / "Old" / "sub" / "b", 2 * MiB)
    write(root / "Old" / "c.txt", "small")
    blob(root / "big.iso", 3 * MiB)
    write(root / "keep.txt", "k")


def test_trash_folder_and_file_then_undo(w):
    make_tree(w.root)
    before = tree(w.root)
    p = w.plan("Old", "big.iso")
    assert p.kind == "space" and p.title == "Move 2 items to the Trash"
    assert [m.problems for m in p.moves] == [[], []]
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert rep.done == 2 and not rep.failed
    assert tree(w.root) == ["keep.txt"]
    assert sorted(os.listdir(w.root / ".Trash-1000" / "files")) == ["Old", "big.iso"]
    assert [o.op for o in w.h.ops(rep.batch_id)] == ["trash", "trash"]
    undo = ex.undo_batch(w.h, rep.batch_id, [w.d], trasher=w.t)
    assert not undo.problems and tree(w.root) == before


def test_file_inside_ticked_folder_dropped(w):
    make_tree(w.root)
    p = w.plan("Old", "Old/sub/b")
    assert [os.path.relpath(m.src, w.root) for m in p.moves] == ["Old"]
    assert p.title == "Move 1 item to the Trash"


@pytest.mark.parametrize("change", ["add", "remove", "rewrite"])
def test_folder_changed_since_look_is_skipped(w, change):
    make_tree(w.root)
    p = w.plan("Old")
    if change == "add":
        write(w.root / "Old" / "sub" / "new.txt", "new")
    elif change == "remove":
        os.remove(w.root / "Old" / "c.txt")
    else:
        time.sleep(0.01)
        blob(w.root / "Old" / "a", MiB)
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert rep.failed == [(str(w.root / "Old"), ex.FOLDER_CHANGED)]
    assert (w.root / "Old" / "sub" / "b").exists()


def test_folder_swapped_for_link_is_skipped(w, tmp_path):
    make_tree(w.root)
    p = w.plan("Old")
    os.rename(w.root / "Old", tmp_path / "Old-moved")
    os.symlink(tmp_path / "Old-moved", w.root / "Old")
    validate(p, free_space=lambda dr: 10**12)
    assert p.moves[0].problems == ["Is a symlink (left alone)"]
    p.moves[0].problems = []                                    # even if validate were skipped
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert rep.failed and (w.root / "Old").is_symlink() and (tmp_path / "Old-moved" / "a").exists()


def test_mount_inside_refused_at_trash(w, monkeypatch):
    make_tree(w.root)
    p = w.plan("Old")
    real = space.folder_summary
    with monkeypatch.context() as m:
        m.setattr(space, "folder_summary", lambda path: real(path)[:3] + (True,))
        rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert rep.failed == [(str(w.root / "Old"), ex.FOLDER_CHANGED)] and (w.root / "Old").is_dir()


def test_protected_refused(w):
    make_tree(w.root)
    res = space.look_space([str(w.root)], [w.d], Config(), drive_present=present)
    with pytest.raises(ValueError):
        space.build_plan(res, [str(w.root)])
    (w.root / ".hidden").mkdir()
    blob(w.root / ".hidden" / "x", MiB)
    res = space.look_space([str(w.root)], [w.d], Config(), drive_present=present)
    for bad in (w.root / ".hidden", w.root / ".hidden" / "x", w.root / "keep.txt"):
        with pytest.raises(ValueError):
            space.build_plan(res, [str(bad)])


def test_trasher_refuses_folders_by_default(w):
    (w.root / "F").mkdir()
    with pytest.raises(TrashError):
        w.t.trash(str(w.root / "F"))
    write(w.root / "file", "x")
    with pytest.raises(TrashError):
        w.t.trash(str(w.root / "file"), folder=True)


def test_recover_interrupted_folder(w):
    make_tree(w.root)
    batch = w.h.start_batch("space", "t")
    op = w.h.add_op(batch, 1, "trash", "DISK-1", "Data", "Old", 3 * MiB)
    w.t.trash(str(w.root / "Old"), folder=True)               # the crash came after the rename
    assert ex.recover_interrupted(w.h, [w.d], trasher=w.t) == 1
    assert [o.status for o in w.h.ops(batch) if o.id == op] == [DONE]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write into read-only folders")
def test_read_only_parent(w):
    blob(w.root / "P" / "Old" / "a", MiB)
    p = w.plan("P/Old")
    os.chmod(w.root / "P", 0o555)
    try:
        validate(p, free_space=lambda dr: 10**12)
        assert p.moves[0].problems == [fsops.READ_ONLY_FOLDER]
    finally:
        os.chmod(w.root / "P", 0o755)
