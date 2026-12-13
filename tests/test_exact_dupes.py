import os

import pytest
from conftest import make_drive, present, write

from mediasweep.core.cache import HashCache
from mediasweep.core.dupes.exact import find_exact_duplicates
from mediasweep.core.dupes.rules import (
    LastCopyError, apply_rule, can_select, choose_keeper, validate_selection,
)
from mediasweep.core.hashing import full_hash, quick_hash
from mediasweep.core.scanner import scan

BIG = os.urandom(300_000)  # > 3 x 64 KiB so the sampled quick hash is used


def run(roots, drives, cache=None, **kw):
    res = scan(roots, drives, drive_present=present)
    return find_exact_duplicates(res.entries, drives, cache=cache, drive_present=present, **kw)


def test_groups_identical_content_only(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "D1")
    write(root / "a.bin", BIG)
    write(root / "copy" / "a.bin", BIG)
    write(root / "x" / "a-again.bin", BIG)
    # Same size, same head/tail, different middle: quick hash differs or full hash does.
    tweaked = bytearray(BIG); tweaked[150_000] ^= 0xFF
    write(root / "near.bin", bytes(tweaked))
    write(root / "small1.txt", "same")
    write(root / "small2.txt", "same")
    write(root / "other.txt", "diff")

    r = run([str(root)], [d])
    groups = sorted(sorted(os.path.basename(f.path) for f in g.files) for g in r.groups)
    assert groups == [["a-again.bin", "a.bin", "a.bin"], ["small1.txt", "small2.txt"]]
    big = next(g for g in r.groups if g.size == len(BIG))
    assert big.wasted == 2 * len(BIG)
    assert r.total_wasted == 2 * len(BIG) + 4


def test_same_head_and_tail_different_middle_not_duplicates(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "D1")
    a = bytearray(BIG); b = bytearray(BIG)
    b[100_000] ^= 1  # outside the sampled windows
    write(root / "a.bin", bytes(a))
    write(root / "b.bin", bytes(b))
    assert quick_hash(str(root / "a.bin"), len(a)) == quick_hash(str(root / "b.bin"), len(b))
    assert run([str(root)], [d]).groups == []


def test_hard_links_are_not_duplicates(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "D1")
    write(root / "orig.bin", BIG)
    os.link(root / "orig.bin", root / "hardlink.bin")
    assert run([str(root)], [d]).groups == []


def test_hard_link_plus_real_copy(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "D1")
    write(root / "orig.bin", BIG)
    os.link(root / "orig.bin", root / "hardlink.bin")
    write(root / "copy.bin", BIG)
    r = run([str(root)], [d])
    assert len(r.groups) == 1
    g = r.groups[0]
    assert len(g.files) == 2  # one entry per inode
    assert g.wasted == len(BIG)
    linked = next(f for f in g.files if f.aliases)
    assert {linked.path, *linked.aliases} == {str(root / "orig.bin"), str(root / "hardlink.bin")}


def test_symlinks_are_ignored(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "D1")
    write(root / "real.bin", BIG)
    os.symlink(root / "real.bin", root / "link.bin")
    assert run([str(root)], [d]).groups == []


def test_cross_drive_duplicates_are_labelled(tmp_path):
    laptop = make_drive(tmp_path / "laptop", "LAPTOP")
    usb = make_drive(tmp_path / "usb", "USB-1", label="STICK", fstype="exfat", removable=True)
    write(tmp_path / "laptop" / "Pictures" / "p.jpg", BIG)
    write(tmp_path / "usb" / "DCIM" / "p.jpg", BIG)
    r = run([str(tmp_path / "laptop"), str(tmp_path / "usb")], [laptop, usb])
    assert len(r.groups) == 1
    assert r.groups[0].drive_uuids == {"LAPTOP", "USB-1"}
    rels = {(f.entry.drive_uuid, f.entry.relpath) for f in r.groups[0].files}
    assert rels == {("LAPTOP", "Pictures/p.jpg"), ("USB-1", "DCIM/p.jpg")}


def test_cache_reused_and_invalidated(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "D1")
    write(root / "a.bin", BIG, mtime=1_000_000)
    write(root / "b.bin", BIG, mtime=1_000_000)
    cache = HashCache(tmp_path / "cache.db")
    calls = {"full": 0}

    def counting_full(path, checkpoint=None):
        calls["full"] += 1
        return full_hash(path, checkpoint)

    assert len(run([str(root)], [d], cache=cache, hasher_full=counting_full).groups) == 1
    assert calls["full"] == 2
    assert len(run([str(root)], [d], cache=cache, hasher_full=counting_full).groups) == 1
    assert calls["full"] == 2  # second scan: all from cache

    write(root / "b.bin", BIG[:-1] + b"Z", mtime=1_000_000)  # same size+mtime trick is not possible: size same, content diff
    os.utime(root / "b.bin", (2_000_000, 2_000_000))         # mtime changed -> must re-hash
    assert run([str(root)], [d], cache=cache, hasher_full=counting_full).groups == []
    cache.close()


def test_cache_keyed_by_uuid_not_mount_path(tmp_path):
    """A USB stick mounted at a different path still hits the cache."""
    write(tmp_path / "mnt1" / "a.bin", BIG, mtime=1_000_000)
    write(tmp_path / "mnt1" / "b.bin", BIG, mtime=1_000_000)
    cache = HashCache(tmp_path / "cache.db")
    run([str(tmp_path / "mnt1")], [make_drive(tmp_path / "mnt1", "STICK")], cache=cache)
    os.rename(tmp_path / "mnt1", tmp_path / "mnt2")  # "remounted" elsewhere
    calls = {"n": 0}

    def counting(path, checkpoint=None):
        calls["n"] += 1
        return full_hash(path, checkpoint)

    r = run([str(tmp_path / "mnt2")], [make_drive(tmp_path / "mnt2", "STICK")], cache=cache, hasher_full=counting)
    assert len(r.groups) == 1 and calls["n"] == 0
    cache.close()


# --- keep rules and the last-copy guard --------------------------------------

def three_copies(tmp_path):
    a = make_drive(tmp_path / "laptop", "LAPTOP")
    b = make_drive(tmp_path / "usb", "USB-1")
    write(tmp_path / "laptop" / "old" / "deep" / "x.bin", BIG, mtime=1_000_000)
    write(tmp_path / "laptop" / "n.bin", BIG, mtime=3_000_000)
    write(tmp_path / "usb" / "mid.bin", BIG, mtime=2_000_000)
    r = run([str(tmp_path / "laptop"), str(tmp_path / "usb")], [a, b])
    assert len(r.groups) == 1
    return r.groups[0]


def test_keep_rules(tmp_path):
    g = three_copies(tmp_path)
    name = lambda f: os.path.basename(f.path)
    assert name(choose_keeper(g, "newest")) == "n.bin"
    assert name(choose_keeper(g, "oldest")) == "x.bin"
    assert name(choose_keeper(g, "shortest_path")) == "n.bin"
    assert name(choose_keeper(g, "drive", preferred_drive="USB-1")) == "mid.bin"
    sel = apply_rule([g], "oldest")
    assert len(sel) == 2 and not any(p.endswith("x.bin") for p in sel)


def test_never_select_every_copy(tmp_path):
    g = three_copies(tmp_path)
    paths = [f.path for f in g.files]
    validate_selection(g, set(paths[:2]))
    with pytest.raises(LastCopyError):
        validate_selection(g, set(paths))
    assert not can_select(g, set(paths[:2]), paths[2])
    assert can_select(g, {paths[0]}, paths[1])


def test_kept_copy_must_be_on_a_connected_drive(tmp_path):
    g = three_copies(tmp_path)
    laptop = [f.path for f in g.files if f.entry.drive_uuid == "LAPTOP"]
    # Keeping only the USB copy while the USB is unplugged is not allowed.
    with pytest.raises(LastCopyError):
        validate_selection(g, set(laptop), stale={"USB-1"})
    # Stale copies are never picked by a rule, and never selected.
    sel = apply_rule([g], "drive", preferred_drive="USB-1", stale={"USB-1"})
    assert len(sel) == 1 and all(p in laptop for p in sel)
