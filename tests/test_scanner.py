import os
import shutil
import threading

import pytest
from conftest import make_drive, present, write

from mediasweep.core.scanner import Cancelled, ScanControl, is_excluded, normalise_roots, scan


def test_scan_reads_files_and_skips_symlinks_trash_and_excludes(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "UUID-A")
    write(root / "a.txt", "hello")
    write(root / "sub" / "b.txt", "world")
    write(root / ".Trash-1000" / "files" / "old.txt", "trashed")
    write(root / "$RECYCLE.BIN" / "x", "win trash")
    write(root / "home" / ".local" / "share" / "Trash" / "files" / "y", "home trash")
    write(root / "node_modules" / "pkg.js", "js")
    write(root / "skipme" / "c.txt", "c")
    write(root / "empty.txt", "")
    os.symlink(root / "a.txt", root / "link.txt")
    os.symlink(root / "sub", root / "linkdir")

    res = scan([str(root)], [d], excludes=["**/node_modules", str(root / "skipme")], drive_present=present)
    rel = sorted(e.relpath for e in res.entries)
    assert rel == ["a.txt", "sub/b.txt"]
    assert res.skipped_symlinks == 2
    assert all(e.drive_uuid == "UUID-A" for e in res.entries)


def test_scan_does_not_modify_anything(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "UUID-A")
    f = write(root / "a.txt", "hello", mtime=1_000_000)
    before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*")}
    scan([str(root)], [d], drive_present=present)
    after = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*")}
    assert before == after
    assert f.read_text() == "hello"


def test_nested_roots_are_scanned_once(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "UUID-A")
    write(root / "sub" / "b.txt", "x")
    assert normalise_roots([str(root), str(root / "sub"), str(root / "missing")]) == [str(root)]
    res = scan([str(root), str(root / "sub")], [d], drive_present=present)
    assert len(res.entries) == 1


def test_exclusion_never_hides_a_folder_chosen_on_purpose(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "UUID-A")
    write(root / "keep" / "a.txt", "a")
    write(root / "keep" / "skipme" / "b.txt", "b")
    # Excluding a parent of the chosen root does not apply; excluding a child still does.
    res = scan([str(root / "keep")], [d], excludes=[str(tmp_path), str(root / "keep" / "skipme")],
               drive_present=present)
    assert [e.relpath for e in res.entries] == ["keep/a.txt"]


def test_is_excluded_patterns():
    assert is_excluded("/x/.git", ".git", ["**/.git"])
    assert is_excluded("/data/skip/deeper", "deeper", ["/data/skip"])
    assert not is_excluded("/data/skipper", "skipper", ["/data/skip"])


def test_cancel(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "UUID-A")
    write(root / "a.txt", "x")
    c = ScanControl()
    c.cancel()
    with pytest.raises(Cancelled):
        scan([str(root)], [d], control=c, drive_present=present)


def test_pause_blocks_until_resume(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "UUID-A")
    for i in range(5):
        write(root / f"d{i}" / "f.txt", str(i))
    c = ScanControl()
    c.pause()
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", scan([str(root)], [d], control=c, drive_present=present)))
    t.start()
    t.join(0.5)
    assert t.is_alive() and "r" not in out   # still paused
    c.resume()
    t.join(5)
    assert len(out["r"].entries) == 5


def test_drive_unplugged_mid_scan_marks_stale(tmp_path, monkeypatch):
    import errno

    from mediasweep.core import scanner as sc

    usb = tmp_path / "usb"
    d = make_drive(usb, "USB-1", removable=True)
    for i in range(3):
        write(usb / f"d{i}" / "f.txt", str(i))
    real_scandir = os.scandir
    state = {"calls": 0, "gone": False}

    def flaky_scandir(path):
        state["calls"] += 1
        if state["calls"] > 1:  # the stick is pulled after the first folder
            state["gone"] = True
            raise OSError(errno.EIO, "Input/output error")
        return real_scandir(path)

    monkeypatch.setattr(sc.os, "scandir", flaky_scandir)
    res = scan([str(usb)], [d], drive_present=lambda drv: not state["gone"])
    assert res.stale_drives == {"USB-1"}
    assert res.errors == []


def test_permission_error_is_reported_not_fatal(tmp_path, monkeypatch):
    import errno

    from mediasweep.core import scanner as sc

    root = tmp_path / "disk"
    d = make_drive(root, "UUID-A")
    write(root / "ok" / "a.txt", "a")
    write(root / "locked" / "b.txt", "b")
    real_scandir = os.scandir

    def guarded(path):
        if str(path).endswith("locked"):
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_scandir(path)

    monkeypatch.setattr(sc.os, "scandir", guarded)
    res = scan([str(root)], [d], drive_present=present)
    assert [e.relpath for e in res.entries] == ["ok/a.txt"]
    assert res.errors and res.errors[0][1] == "Permission denied"
    assert not res.stale_drives
