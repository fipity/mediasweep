"""Files in a read-only folder can't be moved out of it (Trash included): say so up front, leave them alone.

The usual way this happens: Windows sets the read-only flag on folders it has customised (their own icon, or a
"Pictures"/"Music" view, with a desktop.ini inside). Windows itself ignores the flag on folders; Linux's NTFS driver
shows such a folder as r-x and refuses to move anything out of it.
"""

import os
from contextlib import contextmanager

import pytest
from conftest import fake_topdirs, make_drive, present, write

from mediasweep.core import fsops
from mediasweep.core.dupes.exact import find_exact_duplicates
from mediasweep.core.dupes.rules import apply_rule
from mediasweep.core.dupes.trash_runner import plan_trash, run_trash
from mediasweep.core.history import History
from mediasweep.core.plan import Plan, make_move, validate
from mediasweep.core.scanner import scan
from mediasweep.core.trash import Trasher

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="root can write into read-only folders")
DATA = os.urandom(20_000)


@contextmanager
def read_only(*folders):
    for f in folders:
        os.chmod(f, 0o555)
    try:
        yield
    finally:
        for f in folders:
            os.chmod(f, 0o755)


@pytest.fixture
def disk(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "NTFS-1", label="Big drive", fstype="ntfs3")
    write(root / "Keep" / "a.jpg", DATA, mtime=1_000_000)
    write(root / "Custom" / "b.jpg", DATA, mtime=2_000_000)        # a Windows-customised folder
    write(root / "Custom" / "desktop.ini", "[.ShellClassInfo]\r\n")
    write(root / "Plain" / "c.jpg", DATA, mtime=3_000_000)
    trasher = Trasher(topdir_of=fake_topdirs(root), uid=1000)
    history = History(tmp_path / "_h" / "history.db")
    groups = find_exact_duplicates(scan([str(root)], [d], drive_present=present).entries, [d],
                                   drive_present=present).groups
    yield root, d, trasher, history, groups
    history.close()


def test_folder_locked_and_hint(tmp_path):
    f = write(tmp_path / "x" / "a.txt", "a")
    assert fsops.locked_folder(str(f)) is None
    with read_only(tmp_path / "x"):
        assert fsops.locked_folder(str(f)) == str(tmp_path / "x")
    assert "Windows" in fsops.read_only_hint("ntfs3") and "Windows" in fsops.read_only_hint("ntfs")
    assert "Windows" not in fsops.read_only_hint("ext4")


def test_trash_plan_leaves_files_in_read_only_folders_alone_and_says_which(disk):
    root, d, trasher, history, groups = disk
    sel = apply_rule(groups, "oldest")                       # keeps Keep/a.jpg, trashes b and c
    with read_only(root / "Custom"):
        plan = plan_trash(groups, sel, [d], trasher=trasher)
        assert [i.file.path for i in plan.items] == [str(root / "Plain" / "c.jpg")]
        assert [i.file.path for i in plan.locked] == [str(root / "Custom" / "b.jpg")]
        assert plan.locked_dirs == [str(root / "Custom")]
        assert plan.drives["NTFS-1"].files == 1 and not plan.drives["NTFS-1"].problem
        rep = run_trash(plan, sel, [d], history, trasher=trasher)
    assert rep.trashed == 1 and not rep.skipped
    assert (root / "Custom" / "b.jpg").exists() and not (root / "Plain" / "c.jpg").exists()


def test_folder_locked_after_the_plan_gets_a_clear_reason(disk):
    root, d, trasher, history, groups = disk
    sel = apply_rule(groups, "oldest")
    plan = plan_trash(groups, sel, [d], trasher=trasher)
    assert len(plan.items) == 2 and not plan.locked
    with read_only(root / "Custom"):                          # Windows customised it in between
        rep = run_trash(plan, sel, [d], history, trasher=trasher)
    assert rep.trashed == 1
    assert rep.skipped == [(str(root / "Custom" / "b.jpg"), fsops.READ_ONLY_FOLDER)]
    failed = [o for o in history.ops(rep.batch_id) if o.status == "failed"]
    assert [o.error for o in failed] == [fsops.READ_ONLY_FOLDER]


def test_moves_out_of_or_into_a_read_only_folder_are_problems(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "NTFS-1", fstype="ntfs3")
    a = write(root / "Custom" / "a.mkv", "a")
    b = write(root / "Plain" / "b.mkv", "b")
    c = write(root / "Plain" / "c.mkv", "c")
    (root / "Locked").mkdir()
    with read_only(root / "Custom", root / "Locked"):
        p = validate(Plan("move", "test", [
            make_move(str(a), str(root / "Movies" / "a.mkv"), [d]),            # out of a read-only folder
            make_move(str(b), str(root / "Locked" / "Sub" / "b.mkv"), [d]),    # into one (even a new subfolder)
            make_move(str(c), str(root / "Movies" / "c.mkv"), [d]),
            make_move(str(a), str(a), [d], action="trash"),
        ]), free_space=lambda d: 10**12)
    probs = [m.problems for m in p.moves]
    assert probs[0] == [fsops.READ_ONLY_FOLDER]
    assert probs[1] == ["The folder it goes into is read-only"]
    assert probs[2] == []
    assert probs[3] == [fsops.READ_ONLY_FOLDER]


def test_confirm_dialog_names_the_read_only_folders(qtbot, disk):
    from mediasweep.ui.trash_dialog import ConfirmTrashDialog
    root, d, trasher, history, groups = disk
    sel = apply_rule(groups, "oldest")
    with read_only(root / "Custom"):
        plan = plan_trash(groups, sel, [d], trasher=trasher)
    dlg = ConfirmTrashDialog(plan)
    qtbot.addWidget(dlg)
    text = dlg.locked.text()
    assert dlg.locked.isVisibleTo(dlg) and "1 file stays" in text and "Custom" in text and "Windows" in text
    assert dlg.ok.text() == "Move 1 to Trash"


def test_first_file_in_a_read_only_folder_doesnt_block_the_whole_drive(disk):
    root, d, trasher, history, groups = disk
    sel = apply_rule(groups, "newest")                       # keeps Plain/c.jpg; Custom/b.jpg is looked at first
    assert sorted(sel)[0] == str(root / "Custom" / "b.jpg")
    with read_only(root / "Custom"):
        plan = plan_trash(groups, sel, [d], trasher=trasher)
    assert not plan.drives["NTFS-1"].problem and not plan.blocked
    assert [i.file.path for i in plan.items] == [str(root / "Keep" / "a.jpg")]
    assert [i.file.path for i in plan.locked] == [str(root / "Custom" / "b.jpg")]
