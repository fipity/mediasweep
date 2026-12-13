import os

import pytest
from conftest import fake_topdirs, make_drive, write

from mediasweep.core import executor as ex
from mediasweep.core.fsops import VerifyError, rename_noreplace
from mediasweep.core.history import History
from mediasweep.core.plan import Plan, make_move, validate
from mediasweep.core.trash import Trasher

DATA = os.urandom(50_000)


@pytest.fixture
def w(tmp_path):
    """laptop (posix) at tmp/laptop, usb (exfat rules) at tmp/usb, fat (vfat rules) at tmp/fat."""
    laptop = make_drive(tmp_path / "laptop", "LAPTOP", label="Laptop")
    usb = make_drive(tmp_path / "usb", "USB-1", label="STICK", fstype="exfat", removable=True)
    fat = make_drive(tmp_path / "fat", "FAT-1", label="OLDFAT", fstype="vfat", removable=True)
    trasher = Trasher(topdir_of=fake_topdirs(tmp_path / "laptop", tmp_path / "usb", tmp_path / "fat"), uid=1000)
    hist = History(tmp_path / "_h" / "history.db")

    class W:
        root, drives, t, h = tmp_path, [laptop, usb, fat], trasher, hist

        def plan(self, pairs, **kw):
            p = Plan("move", "test", [make_move(str(s), str(d), self.drives) for s, d in pairs])
            return validate(p, free_space=kw.get("free", lambda d: 10**12))

    yield W()
    hist.close()


def test_same_drive_move_creates_folders_and_undo_removes_them(w):
    src = write(w.root / "laptop" / "in" / "a.jpg", DATA, mtime=1_000_000)
    dst = w.root / "laptop" / "Library" / "2026" / "a.jpg"
    p = w.plan([(src, dst)])
    assert p.moves[0].ok, p.moves[0].problems
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert rep.done == 1 and dst.read_bytes() == DATA and not src.exists()
    assert os.stat(dst).st_mtime_ns == 1_000_000 * 10**9
    kinds = [o.op for o in w.h.ops(rep.batch_id)]
    assert kinds == ["mkdir", "mkdir", "move"]
    undo = ex.undo_batch(w.h, rep.batch_id, w.drives, trasher=w.t)
    assert undo.undone == 1 and not undo.problems
    assert src.read_bytes() == DATA
    assert not (w.root / "laptop" / "Library").exists()  # the folders it created are gone again
    assert w.h.batch(rep.batch_id).status == "restored"


def test_never_overwrites_even_if_target_appears_after_preview(w):
    src = write(w.root / "laptop" / "a.txt", "mine")
    dst = w.root / "laptop" / "b.txt"
    p = w.plan([(src, dst)])
    write(dst, "someone else's")  # appears between preview and apply
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert rep.done == 0 and "now exists" in rep.failed[0][1]
    assert dst.read_text() == "someone else's" and src.read_text() == "mine"


def test_rename_noreplace_refuses_existing(tmp_path):
    a, b = write(tmp_path / "a", "a"), write(tmp_path / "b", "b")
    with pytest.raises(FileExistsError):
        rename_noreplace(str(a), str(b))
    assert a.read_text() == "a" and b.read_text() == "b"


def test_cross_drive_copy_verify_then_trash_original(w):
    src = write(w.root / "laptop" / "Videos" / "clip.mp4", DATA, mtime=1_500_000)
    dst = w.root / "usb" / "Clips" / "clip.mp4"
    p = w.plan([(src, dst)])
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert rep.done == 1, rep.failed
    assert dst.read_bytes() == DATA
    assert os.stat(dst).st_mtime_ns == 1_500_000 * 10**9          # date kept
    assert not src.exists()
    trashed = w.root / "laptop" / ".Trash-1000" / "files" / "clip.mp4"
    assert trashed.read_bytes() == DATA                            # original is in its own drive's Trash
    assert not any(n.startswith(ex.PARTIAL_PREFIX) for n in os.listdir(dst.parent))
    op = [o for o in w.h.ops(rep.batch_id) if o.op == "copy_move"][0]
    assert op.hash and op.trash_rel == ".Trash-1000/files/clip.mp4" and op.dst_drive_uuid == "USB-1"

    undo = ex.undo_batch(w.h, rep.batch_id, w.drives, trasher=w.t)
    assert undo.undone == 1, undo.problems
    assert src.read_bytes() == DATA                                # original back
    assert not dst.exists()
    assert (w.root / "usb" / ".Trash-1000" / "files" / "clip.mp4").exists()  # copy went to the USB's Trash


def test_failed_verification_leaves_original_and_no_partial(w):
    src = write(w.root / "laptop" / "x.bin", DATA)
    dst = w.root / "usb" / "x.bin"
    p = w.plan([(src, dst)])
    rep = ex.apply_plan(p, w.h, trasher=w.t, hasher=lambda path, cp=None: "corrupt")
    assert rep.done == 0 and "verification" in rep.failed[0][1]
    assert src.read_bytes() == DATA and not dst.exists()
    assert os.listdir(w.root / "usb") == []  # no partial copy left behind
    assert w.h.ops(rep.batch_id)[-1].status == "failed"


def test_copy_verified_raises_and_cleans_up(tmp_path):
    from mediasweep.core.fsops import copy_verified
    src = write(tmp_path / "s", DATA)
    with pytest.raises(VerifyError):
        copy_verified(str(src), str(tmp_path / "d"), hasher=lambda p, c=None: "nope")
    assert not (tmp_path / "d").exists()
    with pytest.raises(FileExistsError):
        copy_verified(str(src), str(src))  # never writes over an existing file
    assert src.read_bytes() == DATA


def test_plan_problems(w):
    a = write(w.root / "laptop" / "a.txt", "a")
    b = write(w.root / "laptop" / "b.txt", "b")
    c = write(w.root / "laptop" / "c.txt", "c")
    write(w.root / "usb" / "Existing.TXT", "already here")
    os.symlink(a, w.root / "laptop" / "link.txt")
    p = w.plan([
        (a, w.root / "usb" / "existing.txt"),            # case-insensitive clash on exFAT
        (b, w.root / "usb" / "new.txt"),
        (c, w.root / "usb" / "NEW.txt"),                  # clashes with b's target on exFAT
        (w.root / "laptop" / "link.txt", w.root / "usb" / "l.txt"),
        (w.root / "laptop" / "missing.txt", w.root / "usb" / "m.txt"),
        (b, w.root / "usb" / "bad:name.txt"),
    ])
    probs = [m.problems for m in p.moves]
    assert "already exists" in probs[0][0]
    assert probs[1] == []
    assert "also going to" in probs[2][0]
    assert "symlink" in probs[3][0]
    assert "missing" in probs[4][0]
    assert "valid name" in probs[5][0]
    assert len(p.active()) == 1


def test_case_sensitive_drive_allows_case_variants(w):
    write(w.root / "laptop" / "dst" / "Photo.JPG", "x")
    a = write(w.root / "laptop" / "a.jpg", "a")
    p = w.plan([(a, w.root / "laptop" / "dst" / "photo.jpg")])
    assert p.moves[0].ok


def test_case_only_rename_on_case_insensitive_drive(w):
    a = write(w.root / "usb" / "IMG_0001.JPG", "a")
    p = w.plan([(a, w.root / "usb" / "IMG_0001.jpg")])
    assert p.moves[0].ok, p.moves[0].problems


def test_fat32_size_limit_and_free_space(w):
    big = w.root / "laptop" / "big.mkv"
    with open(big, "wb") as fh:
        fh.truncate(5 * 1024**3)  # sparse, takes no space
    p = w.plan([(big, w.root / "fat" / "big.mkv")])
    assert "FAT32" in p.moves[0].problems[0]
    small = [write(w.root / "laptop" / f"s{i}.bin", DATA) for i in range(3)]
    p = w.plan([(s, w.root / "usb" / s.name) for s in small], free=lambda d: 120_000)
    assert [m.ok for m in p.moves] == [True, True, False]
    assert "free space" in p.moves[2].problems[0]


def test_swap_or_chain_is_refused(w):
    a = write(w.root / "laptop" / "a.txt", "a")
    b = write(w.root / "laptop" / "b.txt", "b")
    p = w.plan([(a, b), (b, w.root / "laptop" / "c.txt")])
    assert any("another file in this batch" in x for x in p.moves[0].problems + p.moves[1].problems) \
        or "already exists" in p.moves[0].problems[0]
    assert not p.moves[0].ok


def test_undo_refuses_changed_files_and_occupied_paths(w):
    a = write(w.root / "laptop" / "a.txt", "a", mtime=1_000_000)
    b = write(w.root / "laptop" / "b.txt", "b", mtime=1_000_000)
    p = w.plan([(a, w.root / "laptop" / "A2.txt"), (b, w.root / "laptop" / "B2.txt")])
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    write(w.root / "laptop" / "A2.txt", "edited after the move")   # changed since
    write(a, "a new a.txt")                                        # original path occupied too
    undo = ex.undo_batch(w.h, rep.batch_id, w.drives, trasher=w.t)
    assert undo.undone == 1 and len(undo.problems) == 1
    assert (w.root / "laptop" / "A2.txt").read_text() == "edited after the move"
    assert b.read_text() == "b"
    assert w.h.batch(rep.batch_id).status == "partly restored"


def test_undo_selected_only_and_missing_drive(w):
    a = write(w.root / "laptop" / "a.txt", "a")
    b = write(w.root / "laptop" / "b.txt", "b")
    p = w.plan([(a, w.root / "usb" / "a.txt"), (b, w.root / "laptop" / "z" / "b.txt")])
    rep = ex.apply_plan(p, w.h, trasher=w.t)
    assert rep.done == 2
    ops = {o.op: o for o in w.h.ops(rep.batch_id)}
    undo = ex.undo_batch(w.h, rep.batch_id, [w.drives[0]], trasher=w.t)  # USB unplugged
    assert undo.undone == 1 and "Plug in STICK" in undo.problems[0][1]
    assert b.exists() and not (w.root / "laptop" / "z").exists()
    undo = ex.undo_batch(w.h, rep.batch_id, w.drives, trasher=w.t, op_ids={ops["copy_move"].id})
    assert undo.undone == 1 and a.read_text() == "a"


def test_cancel_mid_batch(w):
    from mediasweep.core.scanner import ScanControl
    srcs = [write(w.root / "laptop" / f"{i}.txt", str(i)) for i in range(4)]
    p = w.plan([(s, w.root / "laptop" / "out" / s.name) for s in srcs])
    c = ScanControl()
    rep = ex.apply_plan(p, w.h, trasher=w.t, control=c,
                        progress=lambda i, n, path: c.cancel() if i == 2 else None)
    assert rep.cancelled and rep.done == 2
    assert w.h.batch(rep.batch_id).status == "partly done" or w.h.batch(rep.batch_id).status == "done"


def test_recover_interrupted_moves(w):
    a = write(w.root / "laptop" / "a.txt", "a")
    b = write(w.root / "laptop" / "b.txt", "b")
    batch = w.h.start_batch("move", "crashed")
    not_done = w.h.add_op(batch, 1, "move", "LAPTOP", "Laptop", "a.txt", 1, dst_rel="a2.txt")
    done = w.h.add_op(batch, 2, "move", "LAPTOP", "Laptop", "b.txt", 1, dst_rel="b2.txt")
    os.rename(b, w.root / "laptop" / "b2.txt")  # the rename happened, the "done" write didn't
    t = w.t.trash(str(write(w.root / "laptop" / "c.txt", "c")))
    write(w.root / "usb" / "c.txt", "c")
    cm = w.h.add_op(batch, 3, "copy_move", "LAPTOP", "Laptop", "c.txt", 1, dst_rel="c.txt", dst_drive_uuid="USB-1")
    partial = write(w.root / "usb" / f"{ex.PARTIAL_PREFIX}999", "half")
    cm2 = w.h.add_op(batch, 4, "copy_move", "LAPTOP", "Laptop", "a.txt", 1, dst_rel="aa.txt", dst_drive_uuid="USB-1")
    os.rename(partial, w.root / "usb" / f"{ex.PARTIAL_PREFIX}{cm2}")
    assert ex.recover_interrupted(w.h, w.drives, trasher=w.t) == 4
    ops = {o.id: o for o in w.h.ops(batch)}
    assert ops[not_done].status == "failed" and a.exists()
    assert ops[done].status == "done"
    assert ops[cm].status == "done" and ops[cm].trash_rel == os.path.relpath(t.trashed_path, w.root / "laptop")
    assert ops[cm2].status == "failed"
    assert not (w.root / "usb" / f"{ex.PARTIAL_PREFIX}{cm2}").exists()
    assert w.h.batch(batch).status != "running"
