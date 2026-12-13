"""Trash on real FAT32 / exFAT / NTFS filesystems, mounted from small image files.

Opt-in (they briefly mount drives on your desktop):  pytest -m fs
Needs udisksctl and mkfs.vfat / mkfs.exfat / mkfs.ntfs. Skips if unavailable.
"""

import os
import re
import shutil
import subprocess
import time

import pytest
from conftest import write

from mediasweep.core.drives import drive_for_path, list_drives
from mediasweep.core.dupes.exact import find_exact_duplicates
from mediasweep.core.dupes.rules import apply_rule
from mediasweep.core.dupes.trash_runner import plan_trash, restore_batch, run_trash
from mediasweep.core.history import History
from mediasweep.core.scanner import scan
from mediasweep.core.trash import Trasher, home_trash_dir

pytestmark = pytest.mark.fs

MKFS = {
    "vfat": ["mkfs.vfat", "-n", "MSFAT"],
    "exfat": ["mkfs.exfat", "-L", "MSEXFAT"],
    "ntfs": ["mkfs.ntfs", "-F", "-Q", "-L", "MSNTFS"],
}


def _run(*cmd, check=True):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=check)


@pytest.fixture(params=list(MKFS))
def mounted(request, tmp_path):
    fs = request.param
    if not shutil.which("udisksctl") or not shutil.which(MKFS[fs][0]):
        pytest.skip(f"needs udisksctl and {MKFS[fs][0]}")
    img = tmp_path / f"{fs}.img"
    with open(img, "wb") as fh:
        fh.truncate(64 * 1024 * 1024)
    _run(*MKFS[fs], str(img))
    out = _run("udisksctl", "loop-setup", "--no-user-interaction", "-f", str(img), check=False)
    m = re.search(r"(/dev/loop\d+)", out.stdout)
    if not m:
        pytest.skip(f"loop-setup not allowed: {out.stderr.strip()}")
    dev = m.group(1)
    mp = None
    try:
        for _ in range(50):  # wait for the desktop to automount it
            mp = _run("findmnt", "-n", "-o", "TARGET", dev, check=False).stdout.strip()
            if mp:
                break
            time.sleep(0.1)
        if not mp:
            res = _run("udisksctl", "mount", "--no-user-interaction", "-b", dev, check=False)
            mp = _run("findmnt", "-n", "-o", "TARGET", dev, check=False).stdout.strip()
            if not mp:
                pytest.skip(f"could not mount: {res.stderr.strip()}")
        yield fs, mp
    finally:
        if mp:
            _run("udisksctl", "unmount", "--no-user-interaction", "-b", dev, check=False)
        # loop devices from udisksctl auto-detach on unmount; try anyway if still there
        if os.path.exists(f"/sys/block/{os.path.basename(dev)}/loop/backing_file"):
            _run("udisksctl", "loop-delete", "--no-user-interaction", "-b", dev, check=False)


def test_trash_and_restore_on_real_filesystem(mounted, tmp_path):
    fs, mp = mounted
    drive = drive_for_path(mp, list_drives())
    assert drive is not None and drive.mountpoint == mp, "lsblk should list the mounted image"
    assert drive.fs_family == fs

    data = os.urandom(10_000)
    write(tmp_path / "laptop" / "keep.bin", data, mtime=1_000_000)  # kept copy on the "laptop"
    write(os.path.join(mp, "DCIM", "copy one.bin"), data)
    write(os.path.join(mp, "Other", "copy one.bin"), data)

    drives = list_drives()
    res = scan([str(tmp_path / "laptop"), mp], drives)
    r = find_exact_duplicates(res.entries, drives)
    assert len(r.groups) == 1 and len(r.groups[0].files) == 3
    sel = apply_rule(r.groups, "oldest")
    trasher = Trasher()
    plan = plan_trash(r.groups, sel, drives, trasher=trasher)
    assert plan.drives[drive.uuid].trash_dir == os.path.join(mp, f".Trash-{os.getuid()}")
    history = History(tmp_path / "history.db")
    rep = run_trash(plan, sel, drives, history, trasher=trasher)
    assert rep.trashed == 2, rep.skipped

    tdir = os.path.join(mp, f".Trash-{os.getuid()}")
    assert sorted(os.listdir(os.path.join(tdir, "files"))) == ["copy one.2.bin", "copy one.bin"]
    infos = [open(os.path.join(tdir, "info", n)).read() for n in os.listdir(os.path.join(tdir, "info"))]
    assert any("Path=DCIM/copy%20one.bin" in i for i in infos)  # relative to the drive
    assert not os.path.exists(os.path.join(home_trash_dir(), "files"))  # nothing copied to the laptop
    assert (tmp_path / "laptop" / "keep.bin").read_bytes() == data

    back = restore_batch(history, rep.batch_id, list_drives(), trasher=trasher)
    assert back.restored == 2 and not back.problems
    assert open(os.path.join(mp, "DCIM", "copy one.bin"), "rb").read() == data
    history.close()


def test_cross_drive_move_safe_names_clash_and_undo(mounted, tmp_path):
    from mediasweep.core.executor import apply_plan, undo_batch
    from mediasweep.core.fsnames import family, safe_relpath
    from mediasweep.core.plan import Plan, make_move, validate

    fs, mp = mounted
    drives = list_drives()
    drive = drive_for_path(mp, drives)
    fam = family(drive.fstype)
    data = os.urandom(200_000)
    src = write(tmp_path / "laptop" / "clip.mp4", data, mtime=1_700_000_000)  # FAT can't store pre-1980 dates
    other = write(tmp_path / "laptop" / "photo.jpg", b"new photo")
    write(os.path.join(mp, "Photos", "PHOTO.JPG"), b"already on the stick")

    rel = safe_relpath("Show: Pilot? <1>/clip.mp4", fam)
    assert rel == "Show - Pilot 1/clip.mp4"
    plan = validate(Plan("move", "real fs", [
        make_move(str(src), os.path.join(mp, rel), drives),
        make_move(str(other), os.path.join(mp, "Photos", "photo.jpg"), drives),  # clashes, any case
    ]))
    assert plan.moves[0].ok, plan.moves[0].problems
    assert "already exists" in plan.moves[1].problems[0]

    history = History(tmp_path / "history.db")
    rep = apply_plan(plan, history)
    assert rep.done == 1, rep.failed
    assert open(os.path.join(mp, rel), "rb").read() == data
    assert abs(os.stat(os.path.join(mp, rel)).st_mtime - 1_700_000_000) <= 2  # FAT keeps 2 s precision
    assert not src.exists()
    assert open(os.path.join(mp, "Photos", "PHOTO.JPG"), "rb").read() == b"already on the stick"

    back = undo_batch(history, rep.batch_id, list_drives())
    assert back.undone == 1, back.problems
    assert src.read_bytes() == data
    assert not os.path.exists(os.path.join(mp, rel))
    assert not os.path.exists(os.path.join(mp, "Show - Pilot 1"))  # folder it created is gone
    assert os.listdir(os.path.join(mp, f".Trash-{os.getuid()}", "files")) == ["clip.mp4"]  # copy in stick's Trash
    history.close()
