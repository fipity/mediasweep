"""Phone import: detection under gvfs, copy-only plans, the copy op (apply, undo, recovery)."""

import os

import pytest
from conftest import fake_topdirs, make_drive, write

from mediasweep.core import executor as ex
from mediasweep.core import phones
from mediasweep.core.history import FAILED, History
from mediasweep.core.plan import Plan, make_move, validate
from mediasweep.core.trash import Trasher

DATA = os.urandom(40_000)
HOST = "Google_Pixel_8_1A2B3C4D5E"


def _phone(gvfs, host=HOST, storages=("Internal shared storage",)):
    base = gvfs / f"mtp:host={host}"
    base.mkdir(parents=True)
    for s in storages:
        (base / s).mkdir()
    return base


def test_labels():
    assert phones.label_for("Google_Pixel_8_1A2B3C4D5E") == "Google Pixel 8"
    assert phones.label_for("SAMSUNG_SAMSUNG_Android_R58M12ABCDE") == "SAMSUNG Android"
    assert phones.label_for("[usb:003,012]") == "Phone (USB 003,012)"
    assert phones.label_for("") == "Phone"


def test_list_phones(tmp_path):
    gvfs = tmp_path / "gvfs"
    base = _phone(gvfs, storages=("Internal shared storage", "SD card"))
    (base / "Internal shared storage" / "DCIM").mkdir()
    (base / "SD card" / "Pictures").mkdir()
    (base / "SD card" / "Music").mkdir()
    _phone(gvfs, host="OnePlus_Nord_9F8E7D6C", storages=())  # locked: no storage shown
    (gvfs / "gphoto2:host=Canon_Inc._EOS_R6").mkdir()
    (gvfs / "smb-share:server=nas,share=photos").mkdir()   # not a phone
    found = phones.list_phones(str(gvfs))
    assert [p.name for p in found] == ["Canon Inc. EOS R6", "Google Pixel 8", "OnePlus Nord"]
    camera, pixel, oneplus = found
    assert pixel.drive.uuid == f"phone:{HOST}" and pixel.drive.fstype == "mtp" and phones.is_phone(pixel.drive)
    assert pixel.media_roots() == [str(base / "Internal shared storage" / "DCIM"), str(base / "SD card" / "Pictures")]
    assert oneplus.locked and not pixel.locked
    assert camera.drive.fstype == "ptp"
    assert phones.list_phones(str(tmp_path / "nothing-here")) == []


def test_gvfs_dir_follows_the_runtime_dir(monkeypatch):
    monkeypatch.delenv("MEDIASWEEP_GVFS_DIR")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/4242")
    assert phones.gvfs_dir() == "/run/user/4242/gvfs"


@pytest.fixture
def w(tmp_path):
    gvfs = tmp_path / "gvfs"
    _phone(gvfs)
    phone = phones.list_phones(str(gvfs))[0]
    lib = make_drive(tmp_path / "lib", "LIB-1", label="Photos")
    trasher = Trasher(topdir_of=fake_topdirs(tmp_path / "lib"), uid=1000)
    hist = History(tmp_path / "_h" / "history.db")

    class W:
        root, drives, t, h = tmp_path, [lib, phone.drive], trasher, hist
        camera = gvfs / f"mtp:host={HOST}" / "Internal shared storage" / "DCIM" / "Camera"

        def plan(self, pairs, action="copy"):
            p = Plan("sort", "test", [make_move(str(s), str(d), self.drives) for s, d in pairs])
            for m in p.moves:
                m.action = action
            return validate(p, free_space=lambda d: 10**12)

    w = W()
    w.phone = phone
    yield w
    hist.close()


def test_copy_leaves_the_phone_alone_and_undo_trashes_the_copy(w):
    src = write(w.camera / "PXL_20240105_101112.jpg", DATA, mtime=1_700_000_000)
    dst = w.root / "lib" / "2024" / "2024-01-05" / "2024-01-05_10-11-12.jpg"
    p = w.plan([(src, dst)])
    assert p.moves[0].ok, p.moves[0].problems
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert rep.done == 1 and not rep.failed
    assert dst.read_bytes() == DATA and src.read_bytes() == DATA      # copied; the phone's file is untouched
    assert os.stat(dst).st_mtime == 1_700_000_000                      # keeps the photo's file date
    assert [o.op for o in w.h.ops(rep.batch_id)] == ["mkdir", "mkdir", "copy"]
    assert not [n for n in os.listdir(dst.parent) if n.startswith(ex.PARTIAL_PREFIX)]
    rel = os.path.relpath(src, w.phone.drive.mountpoint)
    assert set(w.h.copied_from(w.phone.drive.uuid)) == {(rel, len(DATA))}

    # Undo works with the phone unplugged: only the library drive is needed.
    undo = ex.undo_batch(w.h, rep.batch_id, [w.drives[0]], trasher=w.t)
    assert undo.undone == 1 and not undo.problems
    assert not dst.exists() and src.read_bytes() == DATA
    trashed = w.root / "lib" / ".Trash-1000" / "files" / dst.name
    assert trashed.read_bytes() == DATA                                # the copy is in the Trash, not deleted
    assert w.h.copied_from(w.phone.drive.uuid) == {}                   # undone imports can be imported again


def test_phone_files_are_never_moved_or_trashed(w):
    src = write(w.camera / "a.jpg", DATA)
    dst = w.root / "lib" / "a.jpg"
    for action in ("move", "trash"):
        p = w.plan([(src, dst if action == "move" else src)], action=action)
        assert p.moves[0].problems == ["Files on a phone are only ever copied off it"]
        p.moves[0].problems = []  # even if a bug skipped validation, the executor refuses
        rep = ex.apply_plan(p, w.h, trasher=w.t)
        assert rep.done == 0 and "only ever copied" in rep.failed[0][1]
        assert src.read_bytes() == DATA and not dst.exists()
    # ... and nothing is ever written to a phone
    lib_file = write(w.root / "lib" / "b.jpg", DATA)
    p = w.plan([(lib_file, w.camera / "b.jpg")], action="move")
    assert p.moves[0].problems == ["Files on a phone are only ever copied off it"]


def test_recover_interrupted_copies(w):
    batch = w.h.start_batch("sort", "test")
    folder = w.root / "lib" / "2024"
    folder.mkdir()
    lib = w.drives[0]
    # 1: crashed while copying: only our partial file exists -> removed, failed
    op1 = w.h.add_op(batch, 1, "copy", w.phone.drive.uuid, "Pixel", "DCIM/a.jpg", 10, dst_rel="2024/a.jpg",
                     dst_drive_uuid=lib.uuid)
    write(folder / f"{ex.PARTIAL_PREFIX}{op1}", b"half")
    # 2: crashed after the verified copy took its name -> done
    op2 = w.h.add_op(batch, 2, "copy", w.phone.drive.uuid, "Pixel", "DCIM/b.jpg", 10, dst_rel="2024/b.jpg",
                     dst_drive_uuid=lib.uuid)
    write(folder / "b.jpg", b"0123456789")
    # the phone isn't connected: recovery only needs the library drive
    assert ex.recover_interrupted(w.h, [lib], trasher=w.t) == 2
    ops = {o.id: o for o in w.h.ops(batch)}
    assert ops[op1].status == FAILED and os.listdir(folder) == ["b.jpg"]
    assert ops[op2].status == "done" and w.h.batch(batch).status != "running"


def test_sort_plan_copies_from_a_phone_and_skips_earlier_imports(w):
    from datetime import datetime

    from mediasweep.core.photos import sorter
    from mediasweep.core.photos.events import Event, Item, Member
    from mediasweep.core.photos.metadata import EXIF
    from mediasweep.core.scanner import FileEntry

    a = write(w.camera / "a.jpg", DATA)
    b = write(w.camera / "b.jpg", DATA[:100])
    items = [Item([Member(str(p), "main", os.path.getsize(p))], datetime(2024, 1, 5, 10, n), EXIF, False)
             for n, p in enumerate((a, b))]
    found = sorter.PhotoScan(items=items, entries={str(p): FileEntry(w.phone.drive.uuid, "", str(p), os.path.getsize(p),
                                                                        0, 0, 0, 1) for p in (a, b)})
    rel_b = os.path.relpath(b, w.phone.drive.mountpoint)
    assert sorter.mark_imported(found, w.phone.drive, {(rel_b, 100): datetime(2024, 2, 1, 9).timestamp()}) == 1
    ev = Event(items=items, place="Lisbon")
    plan = sorter.build_sort_plan([ev], str(w.root / "lib"), w.drives)
    rows = {os.path.basename(m.src): m for m in plan.moves}
    assert all(m.action == "copy" for m in plan.moves)
    assert rows["a.jpg"].checked and rows["a.jpg"].ok
    assert not rows["b.jpg"].checked and rows["b.jpg"].ok
    assert "imported on 2024-02-01" in rows["b.jpg"].info["details"]


def test_ordinary_photo_thumbnail(tmp_path):
    from PIL import Image

    from mediasweep.core.media import thumbs

    src = tmp_path / "phone" / "a.jpg"
    src.parent.mkdir()
    Image.new("RGB", (1200, 900), "teal").save(src)
    out = thumbs.make(str(src))
    with Image.open(out) as im:
        assert im.height == thumbs.HEIGHT and im.width == 320
    assert os.path.exists(src)  # read-only: the thumbnail lives in the cache
    assert not out.startswith(str(tmp_path / "phone"))
