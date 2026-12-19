"""Space: only-copy marks from the duplicate scan's cache and per-drive stats."""

import os
import time

from conftest import make_drive, present

from mediasweep.core import space
from mediasweep.core.cache import HashCache
from mediasweep.core.config import Config
from mediasweep.core.scanstats import DriveStats, StatsStore

MiB = 1 << 20
DEC12 = time.mktime((2026, 12, 12, 10, 0, 0, 0, 0, -1))


def blob(path, n, fill=b"\x01"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(fill * n)
    return path


def near(a, b, slack=64 * 1024):
    return abs(a - b) <= slack


def remember(cache, drive, path, full):
    st = os.stat(path)
    cache.store(drive.uuid, os.path.relpath(path, drive.mountpoint), st.st_size, st.st_mtime_ns, "q", full)


def setup(tmp_path, scanned_with=None, scanned_at=None):
    d = make_drive(tmp_path / "d", "D-1", label="Backup")
    lap = make_drive(tmp_path / "l", "L-1", label="Laptop")
    (tmp_path / "_c").mkdir()
    cache = HashCache(tmp_path / "_c" / "cache.db")
    stats = StatsStore(str(tmp_path / "_c" / "drive-stats.json"))
    when = scanned_at if scanned_at is not None else time.time() + 3600   # "after" the test's files
    stats.update({"D-1": DriveStats("D-1", "Backup", when, roots=["."], scanned_with=scanned_with or ["D-1", "L-1"]),
                  "L-1": DriveStats("L-1", "Laptop", when, roots=["."], scanned_with=scanned_with or ["D-1", "L-1"])})
    return d, lap, cache, stats


def test_marks_from_cache(tmp_path):
    d, lap, cache, stats = setup(tmp_path)
    a = blob(tmp_path / "d" / "a.mov", 2 * MiB)
    a2 = blob(tmp_path / "l" / "a.mov", 2 * MiB)
    b = blob(tmp_path / "d" / "b.mov", MiB, b"\x02")
    remember(cache, d, a, "H1")
    remember(cache, lap, a2, "H1")
    cache.flush()
    idx = space.CopyIndex.build(cache, stats, [d, lap], [str(tmp_path / "d")])
    sa, sb = os.stat(a), os.stat(b)
    assert idx.mark(d, "a.mov", sa.st_size, sa.st_mtime_ns) == space.COPY
    assert idx.twins(d, "a.mov") == [str(a2)]
    assert idx.mark(d, "b.mov", sb.st_size, sb.st_mtime_ns) == space.NO_COPY
    other = make_drive(tmp_path / "o", "O-1", label="Other")
    blob(tmp_path / "o" / "c", MiB)
    idx2 = space.CopyIndex.build(cache, stats, [other], [str(tmp_path / "o")])
    assert idx2.mark(other, "c", MiB, 0) == space.UNKNOWN and idx2.scan_words(other) == ""


def test_twin_missing_or_drive_unplugged(tmp_path):
    d, lap, cache, stats = setup(tmp_path)
    a = blob(tmp_path / "d" / "a.mov", 2 * MiB)
    a2 = blob(tmp_path / "l" / "a.mov", 2 * MiB)
    remember(cache, d, a, "H1")
    remember(cache, lap, a2, "H1")
    cache.flush()
    sa = os.stat(a)
    unplugged = space.CopyIndex.build(cache, stats, [d], [str(tmp_path / "d")])
    assert unplugged.mark(d, "a.mov", sa.st_size, sa.st_mtime_ns) == space.UNKNOWN   # a copy may be on Laptop
    os.remove(a2)
    gone = space.CopyIndex.build(cache, stats, [d, lap], [str(tmp_path / "d")])
    assert gone.mark(d, "a.mov", sa.st_size, sa.st_mtime_ns) == space.NO_COPY


def test_changed_since_the_scan_is_unknown(tmp_path):
    d, lap, cache, stats = setup(tmp_path, scanned_at=time.time() - 3600)
    b = blob(tmp_path / "d" / "new.mov", MiB)
    sb = os.stat(b)
    idx = space.CopyIndex.build(cache, stats, [d, lap], [str(tmp_path / "d")])
    assert idx.mark(d, "new.mov", sb.st_size, sb.st_mtime_ns) == space.UNKNOWN


def test_scanned_with_words_and_old_files(tmp_path):
    d, lap, cache, stats = setup(tmp_path, scanned_at=DEC12)
    idx = space.CopyIndex.build(cache, stats, [d, lap], [str(tmp_path / "d")])
    assert idx.scan_words(d) == "the duplicate scan of Backup and Laptop on 12 Dec"
    old = tmp_path / "_c" / "old.json"
    old.write_text('{"X-1": {"uuid": "X-1", "label": "X", "scanned_at": 1.0, "roots": ["."]}}')
    assert StatsStore(str(old)).get("X-1").scanned_with == []


def test_summarise_records_drives_scanned_together(tmp_path):
    from mediasweep.core.scanstats import summarise
    d = make_drive(tmp_path / "d", "D-1", label="Backup")
    lap = make_drive(tmp_path / "l", "L-1", label="Laptop")
    out = summarise([], [], [str(tmp_path / "d"), str(tmp_path / "l")], [d, lap])
    assert out["D-1"].scanned_with == ["D-1", "L-1"] == out["L-1"].scanned_with


def test_folder_sums(tmp_path):
    d, lap, cache, stats = setup(tmp_path)
    a = blob(tmp_path / "d" / "F" / "copy.mov", 3 * MiB)
    a2 = blob(tmp_path / "l" / "copy.mov", 3 * MiB)
    blob(tmp_path / "d" / "F" / "only.mov", 2 * MiB, b"\x02")
    remember(cache, d, a, "H1")
    remember(cache, lap, a2, "H1")
    cache.flush()
    idx = space.CopyIndex.build(cache, stats, [d, lap], [str(tmp_path / "d")])
    res = space.look_space([str(tmp_path / "d")], [d, lap], Config(), copies=idx, drive_present=present)
    f = res.find(str(tmp_path / "d" / "F"))
    assert near(f.copy_bytes, 3 * MiB) and near(f.no_copy_bytes, 2 * MiB)


def test_both_copies_ticked_count_as_no_copy(tmp_path):
    d, lap, cache, stats = setup(tmp_path)
    x = blob(tmp_path / "d" / "X" / "a", 2 * MiB)
    y = blob(tmp_path / "d" / "Y" / "a", 2 * MiB)
    remember(cache, d, x, "H1")
    remember(cache, d, y, "H1")
    cache.flush()
    idx = space.CopyIndex.build(cache, stats, [d, lap], [str(tmp_path / "d")])
    res = space.look_space([str(tmp_path / "d")], [d, lap], Config(), copies=idx, drive_present=present)
    X, Y = str(tmp_path / "d" / "X"), str(tmp_path / "d" / "Y")
    assert res.only_copy_bytes([X]) == 0
    assert near(res.only_copy_bytes([X, Y]), 4 * MiB)
    assert near(res.only_copy_bytes([str(x), str(y)]), 4 * MiB)


def test_many_identical_copies_stay_fast(tmp_path):
    d, lap, cache, stats = setup(tmp_path)
    n = 2000                                                     # desktop.ini-style: one hash, thousands of files
    for i in range(n):
        p = tmp_path / "d" / "B" / f"c{i:04}" / "desktop.ini"
        p.parent.mkdir(parents=True)
        p.write_bytes(b"[x]")
        remember(cache, d, p, "SAME")
    cache.flush()
    t = time.perf_counter()
    idx = space.CopyIndex.build(cache, stats, [d, lap], [str(tmp_path / "d")])
    res = space.look_space([str(tmp_path / "d")], [d, lap], Config(), copies=idx, drive_present=present)
    b = res.find(str(tmp_path / "d" / "B"))
    assert b.copy_bytes == b.bytes and b.no_copy_bytes == 0
    assert res.only_copy_bytes([b.path]) == b.bytes              # every copy is going
    half = [c.path for c in res.children(b.id)[: n // 2]]
    assert res.only_copy_bytes(half) == 0                        # the other half stays
    assert time.perf_counter() - t < 5


def test_copy_trashed_earlier_is_gone(tmp_path):
    d, lap, cache, stats = setup(tmp_path)
    x = blob(tmp_path / "d" / "X" / "a", 2 * MiB)
    y = blob(tmp_path / "d" / "Y" / "a", 2 * MiB)
    remember(cache, d, x, "H1")
    remember(cache, d, y, "H1")
    cache.flush()
    idx = space.CopyIndex.build(cache, stats, [d, lap], [str(tmp_path / "d")])
    res = space.look_space([str(tmp_path / "d")], [d, lap], Config(), copies=idx, drive_present=present)
    Y = str(tmp_path / "d" / "Y")
    assert res.only_copy_bytes([Y]) == 0
    os.rename(tmp_path / "d" / "X", tmp_path / "gone")           # trashed, then Keep looking
    res.forget([str(tmp_path / "d" / "X")])
    assert near(res.only_copy_bytes([Y]), 2 * MiB)              # Y is now the last copy
