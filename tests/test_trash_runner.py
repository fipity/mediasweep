import os

import pytest
from conftest import fake_topdirs, make_drive, present, write

from mediasweep.core.dupes.exact import find_exact_duplicates
from mediasweep.core.dupes.rules import LastCopyError, apply_rule
from mediasweep.core.dupes.trash_runner import plan_trash, recover_interrupted, restore_batch, run_trash
from mediasweep.core.history import History
from mediasweep.core.scanner import ScanControl, scan
from mediasweep.core.trash import Trasher, home_trash_dir

DATA = os.urandom(4000)


@pytest.fixture
def world(tmp_path):
    """Laptop 'drive' = tmp_path (holds the home Trash); USB 'drive' = tmp_path/usb."""
    laptop = make_drive(tmp_path, "LAPTOP", label="Laptop")
    usb = make_drive(tmp_path / "usb", "USB-1", label="STICK", fstype="exfat", removable=True)
    write(tmp_path / "home" / "Pictures" / "old.jpg", DATA, mtime=1_000_000)
    write(tmp_path / "home" / "Downloads" / "newer.jpg", DATA, mtime=2_000_000)
    write(tmp_path / "usb" / "DCIM" / "newest.jpg", DATA, mtime=3_000_000)
    trasher = Trasher(topdir_of=fake_topdirs(tmp_path, tmp_path / "usb"), uid=1000)
    history = History(tmp_path / "_hist" / "history.db")
    drives = [laptop, usb]

    def rescan():
        res = scan([str(tmp_path / "home"), str(tmp_path / "usb")], drives, drive_present=present)
        return find_exact_duplicates(res.entries, drives, drive_present=present)

    yield tmp_path, drives, trasher, history, rescan
    history.close()


def test_trash_keeps_oldest_and_uses_each_drives_trash(world):
    root, drives, trasher, history, rescan = world
    r = rescan()
    sel = apply_rule(r.groups, "oldest")
    plan = plan_trash(r.groups, sel, drives, trasher=trasher)
    assert plan.total_files == 2 and plan.total_freed == 2 * len(DATA)
    assert {u: s.files for u, s in plan.drives.items()} == {"LAPTOP": 1, "USB-1": 1}
    assert plan.drives["USB-1"].trash_dir == str(root / "usb" / ".Trash-1000")
    assert plan.drives["LAPTOP"].trash_dir == "your home Trash"

    rep = run_trash(plan, sel, drives, history, trasher=trasher)
    assert rep.trashed == 2 and not rep.skipped
    assert (root / "home" / "Pictures" / "old.jpg").exists()          # the kept copy
    assert not (root / "home" / "Downloads" / "newer.jpg").exists()
    assert (root / "usb" / ".Trash-1000" / "files" / "newest.jpg").exists()
    assert os.path.exists(os.path.join(home_trash_dir(), "files", "newer.jpg"))

    ops = history.ops(rep.batch_id)
    assert [o.status for o in ops] == ["done", "done"]
    assert {(o.drive_uuid, o.src_rel) for o in ops} == {
        ("LAPTOP", "home/Downloads/newer.jpg"), ("USB-1", "DCIM/newest.jpg")}
    usb_op = next(o for o in ops if o.drive_uuid == "USB-1")
    assert usb_op.dst_rel == ".Trash-1000/files/newest.jpg"  # relative to the stick
    log = open(rep.log_path).read()
    assert "DCIM/newest.jpg" in log and "done" in log
    assert history.batch(rep.batch_id).status == "done"


def test_cannot_trash_every_copy_even_bypassing_the_ui(world):
    _, drives, trasher, history, rescan = world
    r = rescan()
    everything = {f.path for f in r.groups[0].files}
    with pytest.raises(LastCopyError):
        plan_trash(r.groups, everything, drives, trasher=trasher)


def test_run_rechecks_last_copy_guard(world):
    root, drives, trasher, history, rescan = world
    r = rescan()
    sel = apply_rule(r.groups, "oldest")
    plan = plan_trash(r.groups, sel, drives, trasher=trasher)
    sel.add(str(root / "home" / "Pictures" / "old.jpg"))  # selection tampered with after planning
    rep = run_trash(plan, sel, drives, history, trasher=trasher)
    assert rep.trashed == 0 and len(rep.skipped) == 2
    assert all(p.exists() for p in (root / "home").rglob("*.jpg"))


def test_kept_copy_changed_since_scan_blocks_group(world):
    root, drives, trasher, history, rescan = world
    r = rescan()
    sel = apply_rule(r.groups, "oldest")
    plan = plan_trash(r.groups, sel, drives, trasher=trasher)
    write(root / "home" / "Pictures" / "old.jpg", b"edited since the scan")
    rep = run_trash(plan, sel, drives, history, trasher=trasher)
    assert rep.trashed == 0
    assert "kept copy" in rep.skipped[0][1]
    assert (root / "home" / "Downloads" / "newer.jpg").exists() and (root / "usb" / "DCIM" / "newest.jpg").exists()


def test_selected_file_changed_since_scan_is_skipped(world):
    root, drives, trasher, history, rescan = world
    r = rescan()
    sel = apply_rule(r.groups, "oldest")
    plan = plan_trash(r.groups, sel, drives, trasher=trasher)
    os.utime(root / "usb" / "DCIM" / "newest.jpg", (5_000_000, 5_000_000))
    rep = run_trash(plan, sel, drives, history, trasher=trasher)
    assert rep.trashed == 1
    assert rep.skipped == [(str(root / "usb" / "DCIM" / "newest.jpg"), "File changed or moved since the scan")]
    assert [o.status for o in history.ops(rep.batch_id)].count("skipped") == 1
    assert history.batch(rep.batch_id).status == "partly done"


def test_hard_links_are_trashed_together_and_space_counted_honestly(world):
    root, drives, trasher, history, rescan = world
    os.link(root / "home" / "Downloads" / "newer.jpg", root / "home" / "Downloads" / "newer-link.jpg")
    r = rescan()
    sel = apply_rule(r.groups, "oldest")
    plan = plan_trash(r.groups, sel, drives, trasher=trasher)
    laptop_item = next(i for i in plan.items if i.drive_uuid == "LAPTOP")
    assert sorted(map(os.path.basename, laptop_item.paths)) == ["newer-link.jpg", "newer.jpg"]
    assert laptop_item.freed == len(DATA)
    rep = run_trash(plan, sel, drives, history, trasher=trasher)
    assert rep.trashed == 3 and rep.freed == 2 * len(DATA)


def test_hard_link_outside_scan_means_nothing_freed(world, tmp_path):
    root, drives, trasher, history, rescan = world
    os.makedirs(root / "outside", exist_ok=True)
    os.link(root / "home" / "Downloads" / "newer.jpg", root / "outside" / "keeps-it-alive.jpg")
    r = rescan()
    sel = apply_rule(r.groups, "oldest")
    plan = plan_trash(r.groups, sel, drives, trasher=trasher)
    laptop_item = next(i for i in plan.items if i.drive_uuid == "LAPTOP")
    assert laptop_item.freed == 0


def test_read_only_drive_is_blocked_in_the_plan(world):
    root, drives, trasher, history, rescan = world
    r = rescan()
    sel = apply_rule(r.groups, "oldest")
    os.chmod(root / "usb", 0o555)
    try:
        plan = plan_trash(r.groups, sel, drives, trasher=trasher)
    finally:
        os.chmod(root / "usb", 0o755)
    assert plan.drives["USB-1"].problem
    assert [i.drive_uuid for i in plan.blocked] == ["USB-1"]
    assert [i.drive_uuid for i in plan.items] == ["LAPTOP"]


def test_restore_batch_and_conflicts(world):
    root, drives, trasher, history, rescan = world
    r = rescan()
    sel = apply_rule(r.groups, "oldest")
    rep = run_trash(plan_trash(r.groups, sel, drives, trasher=trasher), sel, drives, history, trasher=trasher)
    write(root / "home" / "Downloads" / "newer.jpg", "something new here")  # conflict
    res = restore_batch(history, rep.batch_id, drives, trasher=trasher)
    assert res.restored == 1 and len(res.problems) == 1
    assert (root / "usb" / "DCIM" / "newest.jpg").read_bytes() == DATA
    assert (root / "home" / "Downloads" / "newer.jpg").read_text() == "something new here"
    assert history.batch(rep.batch_id).status == "partly restored"
    # Second restore does nothing more and doesn't fail.
    again = restore_batch(history, rep.batch_id, drives, trasher=trasher)
    assert again.restored == 0


def test_restore_needs_the_drive_plugged_in(world):
    root, drives, trasher, history, rescan = world
    r = rescan()
    sel = apply_rule(r.groups, "oldest")
    rep = run_trash(plan_trash(r.groups, sel, drives, trasher=trasher), sel, drives, history, trasher=trasher)
    res = restore_batch(history, rep.batch_id, [drives[0]], trasher=trasher)  # USB unplugged
    assert res.restored == 1
    assert res.problems == [("DCIM/newest.jpg", "Plug in STICK first")]


def test_restore_after_usb_remounts_elsewhere(world, tmp_path):
    root, drives, trasher, history, rescan = world
    r = rescan()
    sel = apply_rule(r.groups, "oldest")
    rep = run_trash(plan_trash(r.groups, sel, drives, trasher=trasher), sel, drives, history, trasher=trasher)
    os.rename(root / "usb", root / "usb-moved")
    moved = make_drive(root / "usb-moved", "USB-1", label="STICK")
    t2 = Trasher(topdir_of=fake_topdirs(root, root / "usb-moved"), uid=1000)
    res = restore_batch(history, rep.batch_id, [drives[0], moved], trasher=t2)
    assert res.restored == 2
    assert (root / "usb-moved" / "DCIM" / "newest.jpg").read_bytes() == DATA


def test_cancel_stops_between_files(world):
    root, drives, trasher, history, rescan = world
    r = rescan()
    sel = apply_rule(r.groups, "oldest")
    plan = plan_trash(r.groups, sel, drives, trasher=trasher)
    c = ScanControl()
    rep = run_trash(plan, sel, drives, history, trasher=trasher, control=c,
                    progress=lambda done, total, path: c.cancel())
    assert rep.cancelled and rep.trashed <= 1
    assert history.batch(rep.batch_id).status in ("partly done", "done", "nothing done")


def test_recover_interrupted_batch(world):
    root, drives, trasher, history, rescan = world
    b = history.start_batch("trash", "crashed")
    untouched = history.add_op(b, 1, "trash", "LAPTOP", "Laptop", "home/Pictures/old.jpg", 1)
    trashed_item = trasher.trash(str(root / "usb" / "DCIM" / "newest.jpg"))
    moved = history.add_op(b, 2, "trash", "USB-1", "STICK", "DCIM/newest.jpg", 1)
    assert recover_interrupted(history, drives, trasher=trasher) == 2
    ops = {o.id: o for o in history.ops(b)}
    assert ops[untouched].status == "failed"
    assert ops[moved].status == "done"
    assert ops[moved].dst_rel == os.path.relpath(trashed_item.trashed_path, root / "usb")
    assert history.batch(b).status != "running"


def test_space_summary_per_drive_counts_earlier_trash_too(world):
    root, drives, trasher, history, rescan = world
    earlier = root / "usb" / ".Trash-1000" / "files"
    write(earlier / "old-holiday.mov", b"x" * 1000)
    os.link(earlier / "old-holiday.mov", earlier / "same-data.mov")      # one copy of the data, counted once
    os.symlink("/usr", earlier / "link-out")                             # never followed
    r = rescan()
    sel = apply_rule(r.groups, "oldest")
    plan = plan_trash(r.groups, sel, drives, trasher=trasher)
    usb = plan.drives["USB-1"]
    assert usb.free_now is not None and usb.free_after_empty == usb.free_now + len(DATA)
    assert usb.trash_path == str(root / "usb" / ".Trash-1000")

    rep = run_trash(plan, sel, drives, history, trasher=trasher)
    assert set(rep.space) == {"LAPTOP", "USB-1"}
    s = rep.space["USB-1"]
    assert (s.name, s.files, s.freed, s.trash_dir) == ("STICK", 1, len(DATA), str(root / "usb" / ".Trash-1000"))
    assert s.in_trash == len(DATA) + 1000 + len("/usr") and s.earlier == 1000 + len("/usr")
    assert s.free_now is not None and s.free_after_empty == s.free_now + s.in_trash
    home = rep.space["LAPTOP"]
    assert home.trash_dir == "your home Trash" and home.files == 1 and home.in_trash == len(DATA)


def test_trash_size_of_missing_trash_is_zero(tmp_path):
    from mediasweep.core.dupes.trash_runner import trash_size

    assert trash_size(str(tmp_path / "nowhere")) == 0
