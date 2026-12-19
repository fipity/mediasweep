"""Space: the read-only look (sizes per folder, biggest files, what can be ticked, hard links)."""

import os

import numpy as np
import pytest
from conftest import make_drive, present, write

from mediasweep.core import space
from mediasweep.core.config import Config
from mediasweep.core.scanner import Cancelled, ScanControl

MiB = 1 << 20


def blob(path, n):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x01" * n)
    return path


def near(a, b, slack=64 * 1024):
    return abs(a - b) <= slack


@pytest.fixture
def disk(tmp_path):
    root = tmp_path / "disk"
    return root, make_drive(root, "DISK-1", label="Data")


def look(root, d, config=None, **kw):
    kw.setdefault("drive_present", present)
    return space.look_space([str(root)], [d], config or Config(), **kw)


def by_name(res, root, rel):
    hit = res.find(str(root / rel) if rel else str(root))
    assert hit is not None, rel
    return hit


def test_totals_and_order(disk):
    root, d = disk
    blob(root / "A" / "big", 3 * MiB)
    blob(root / "A" / "sub" / "x", 2 * MiB)
    blob(root / "B" / "y", MiB)
    write(root / "tiny", "0123456789")
    res = look(root, d)
    top = res.folders[res.roots[0]]
    assert [os.path.basename(f.path) for f in res.children(top.id)] == ["A", "B"]
    assert top.small_files == 1
    a = by_name(res, root, "A")
    assert near(a.bytes, 5 * MiB) and a.files == 2
    assert [os.path.relpath(f.path, root) for f in res.biggest_files(top.id)] == ["A/big", "A/sub/x", "B/y"]
    assert [os.path.relpath(f.path, root) for f in res.files_in(a.id)] == ["A/big"]
    assert near(top.bytes, 6 * MiB) and top.files == 4


def test_categories(disk):
    root, d = disk
    blob(root / "V" / "a.mp4", 2 * MiB)
    blob(root / "V" / "b.jpg", MiB)
    v = by_name(look(root, d), root, "V")
    assert near(v.cats["Videos"], 2 * MiB) and near(v.cats["Photos"], MiB)


def test_symlinks_not_followed_and_other_fs_not_entered(disk, tmp_path, monkeypatch):
    root, d = disk
    blob(tmp_path / "elsewhere" / "huge", 5 * MiB)
    (root / "L").mkdir()
    os.symlink(tmp_path / "elsewhere" / "huge", root / "L" / "link")
    blob(root / "M" / "mnt" / "inside", 2 * MiB)
    real = space._lstat
    mnt = str(root / "M" / "mnt")

    def fake(p):
        st = real(p)
        if str(p) == mnt:
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1) + tuple(st)[3:])
        return st
    with monkeypatch.context() as m:
        m.setattr(space, "_lstat", fake)
        res = look(root, d)
    assert by_name(res, root, "L").bytes < 64 * 1024
    assert by_name(res, root, "M").why_not == space.MOUNTED
    assert by_name(res, root, "M/mnt").bytes == 0
    assert by_name(res, root, "L").why_not == ""


def test_why_not(disk, monkeypatch):
    root, d = disk
    home = root / "home"
    (home / ".config").mkdir(parents=True)
    (home / ".config" / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/Descargas"\n')
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    blob(home / "Descargas" / "a.iso", MiB)
    blob(home / "Old" / "b", MiB)
    blob(root / ".hidden" / "deep" / "c", MiB)
    for name in (".cache", "node_modules", ".venv"):
        blob(root / "w" / name / "d", MiB)
    blob(root / "w" / "node_modules" / "pkg" / "g", MiB)
    blob(root / "Skipped" / "e", MiB)
    blob(root / "proj" / "src" / "f", MiB)
    write(root / "proj" / "pyproject.toml", "[project]")
    config = Config()
    config.excluded = config.excluded + [str(root / "Skipped")]
    res = look(root, d, config)
    why = {rel: by_name(res, root, rel).why_not for rel in (
        "", "home", "home/Descargas", "home/Old", ".hidden", ".hidden/deep", "w/.cache", "w/node_modules",
        "w/.venv", "Skipped", "proj", "proj/src")}
    assert why == {"": space.PROTECTED, "home": space.PROTECTED, "home/Descargas": space.PROTECTED,
                   "home/Old": "", ".hidden": space.HIDDEN, ".hidden/deep": space.HIDDEN, "w/.cache": "",
                   "w/node_modules": "", "w/.venv": "", "Skipped": space.EXCLUDED, "proj": "",
                   "proj/src": space.PROTECTED}
    assert by_name(res, root, "w/node_modules/pkg").why_not == space.WHOLE_ONLY
    assert by_name(res, root, "Skipped").files == 1            # excluded folders are still sized
    tick = {rel: by_name(res, root, rel).files_tickable for rel in (
        "home/Descargas", ".hidden", "w/.cache", "w/node_modules", "Skipped", "proj/src", "")}
    assert tick == {"home/Descargas": True, ".hidden": False, "w/.cache": False, "w/node_modules": False,
                    "Skipped": False, "proj/src": True, "": True}


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read anything")
def test_unreadable_parent_still_tickable(disk):
    root, d = disk
    blob(root / "Old" / "locked" / "secret", MiB)
    blob(root / "Old" / "seen", MiB)
    os.chmod(root / "Old" / "locked", 0)
    try:
        res = look(root, d)
    finally:
        os.chmod(root / "Old" / "locked", 0o755)
    assert by_name(res, root, "Old/locked").why_not == space.UNREADABLE
    old = by_name(res, root, "Old")
    assert old.why_not == "" and old.unreadable == 1 and old.files == 1
    assert [p for p, _ in res.errors] == [str(root / "Old" / "locked")]


def test_hard_links_full_per_folder_freed_only_when_all_ticked(disk):
    root, d = disk
    blob(root / "snap1" / "f", 4 * MiB)
    (root / "snap2").mkdir()
    os.link(root / "snap1" / "f", root / "snap2" / "f")
    res = look(root, d)
    s1, s2 = by_name(res, root, "snap1"), by_name(res, root, "snap2")
    assert near(s1.bytes, 4 * MiB) and near(s2.bytes, 4 * MiB)
    assert near(res.folders[res.roots[0]].bytes, 4 * MiB)      # counted once for the drive
    assert res.freed_bytes([s1.path]) < 64 * 1024
    assert near(res.freed_bytes([s1.path, s2.path]), 4 * MiB)
    assert near(res.freed_bytes([str(root / "snap1" / "f"), str(root / "snap2" / "f")]), 4 * MiB)


def test_freed_bytes_ignores_paths_inside_other_ticked_folders(disk):
    root, d = disk
    blob(root / "A" / "x", 2 * MiB)
    res = look(root, d)
    assert near(res.freed_bytes([str(root / "A"), str(root / "A" / "x")]), 2 * MiB)


def test_unplugged_mid_look(disk, monkeypatch):
    root, d = disk
    blob(root / "a" / "keep", MiB)
    blob(root / "second" / "x" / "y", MiB)
    gone = {"now": False}
    real = space._scandir

    def scandir(p):
        if str(p).startswith(str(root / "second")):
            gone["now"] = True
            raise OSError(5, "Input/output error")
        return real(p)
    with monkeypatch.context() as m:
        m.setattr(space, "_scandir", scandir)
        res = space.look_space([str(root / "a"), str(root / "second")], [d], Config(),
                               drive_present=lambda drive: not gone["now"])
    assert res.stale_drives == {"DISK-1"} and res.folders == [] and res.roots == []


def test_cancel(disk):
    root, d = disk
    for i in range(600):
        (root / f"d{i:03}").mkdir()
    control = ScanControl()
    with pytest.raises(Cancelled):
        look(root, d, control=control, progress=lambda p: control.cancel())


def test_phone_and_gvfs_not_walked(tmp_path, monkeypatch):
    phone_root = tmp_path / "phone"
    phone = make_drive(phone_root, "phone:p1", fstype="mtp")
    blob(phone_root / "DCIM" / "a.jpg", MiB)
    gvfs = tmp_path / "gvfs"
    monkeypatch.setenv("MEDIASWEEP_GVFS_DIR", str(gvfs))
    sys_disk = make_drive(tmp_path / "sys", "SYS-1")
    blob(gvfs / "mtp:host=P" / "DCIM" / "b.jpg", MiB)
    res = space.look_space([str(phone_root), str(gvfs / "mtp:host=P")], [phone, sys_disk], Config(),
                           drive_present=present)
    assert res.folders == []


def test_forget_after_trashing(disk):
    root, d = disk
    blob(root / "A" / "x", 2 * MiB)
    blob(root / "A" / "sub" / "y", 3 * MiB)
    blob(root / "B" / "z.mov", 4 * MiB)
    res = look(root, d)
    top = res.folders[res.roots[0]]
    before = top.bytes
    a, sub = by_name(res, root, "A"), by_name(res, root, "A/sub")
    res.forget([sub.path, str(root / "B" / "z.mov")])
    assert res.find(sub.path) is None and res.find(str(root / "B" / "z.mov")) is None
    assert [f.name for f in res.children(a.id)] == []
    assert near(a.bytes, 2 * MiB) and a.files == 1
    assert near(top.bytes, before - 7 * MiB) and top.files == 1
    assert top.cats.get("Videos", 0) == 0
    assert [os.path.basename(f.path) for f in res.biggest_files(top.id)] == ["x"]


def test_second_drive_gone_before_its_turn(tmp_path, monkeypatch):
    a_root, b_root = tmp_path / "a", tmp_path / "b"
    a, b = make_drive(a_root, "A-1", label="A"), make_drive(b_root, "B-1", label="B")
    blob(a_root / "x" / "f", MiB)
    blob(b_root / "y" / "g", MiB)
    real = space._lstat

    def lstat(p):
        if str(p).startswith(str(b_root)):
            raise FileNotFoundError(2, "No such file or directory")
        return real(p)
    with monkeypatch.context() as m:
        m.setattr(space, "_lstat", lstat)
        res = space.look_space([str(a_root), str(b_root)], [a, b], Config(),
                               drive_present=lambda d: d.uuid == "A-1")
        assert res.stale_drives == {"B-1"} and res.find(str(a_root / "x")) is not None
        res = space.look_space([str(a_root), str(b_root)], [a, b], Config(), drive_present=present)
    assert res.stale_drives == set() and res.find(str(a_root / "x")) is not None
    assert [p for p, _ in res.errors] == [str(b_root)]


def test_forget_keeps_the_folder_recheck_right(disk, tmp_path):
    root, d = disk
    blob(root / "P" / "old", MiB)
    os.utime(root / "P" / "old", (1_000_000, 1_000_000))
    blob(root / "P" / "new" / "f", 2 * MiB)
    res = look(root, d)
    os.rename(root / "P" / "new", tmp_path / "trashed")         # what the Trash did
    res.forget([str(root / "P" / "new")])
    p = res.find(str(root / "P"))
    plan = space.build_plan(res, [p.path])
    assert tuple(plan.moves[0].info["folder"]) == space.folder_summary(p.path)[:3]


def test_hidden_files_not_tickable(disk):
    root, d = disk
    blob(root / "Docs" / ".swap", 2 * MiB)
    blob(root / "Docs" / "seen.iso", 2 * MiB)
    res = look(root, d)
    assert res.file_why_not(res.find(str(root / "Docs" / ".swap"))) == space.HIDDEN
    assert res.file_why_not(res.find(str(root / "Docs" / "seen.iso"))) == ""
    with pytest.raises(ValueError):
        space.build_plan(res, [str(root / "Docs" / ".swap")])


def test_rebuildable_holding_our_own_cache_or_in_a_trash_not_tickable(disk, monkeypatch):
    root, d = disk
    monkeypatch.setenv("MEDIASWEEP_CACHE_DIR", str(root / "home" / ".cache" / "mediasweep"))
    blob(root / "home" / ".cache" / "mediasweep" / "cache.db", MiB)
    blob(root / "home" / ".cache" / "thumbnails" / "t", MiB)
    blob(root / ".Trash-1000" / "files" / "proj" / "node_modules" / "m", MiB)
    res = look(root, d)
    assert by_name(res, root, "home/.cache").why_not == space.PROTECTED
    assert by_name(res, root, "home/.cache/thumbnails").why_not == ""
    assert by_name(res, root, ".Trash-1000/files/proj/node_modules").why_not != ""


def test_freed_bytes_fast_with_many_hard_links(disk):
    import time
    root, d = disk
    blob(root / "snap1" / "f", MiB)
    (root / "snap2").mkdir()
    os.link(root / "snap1" / "f", root / "snap2" / "f")
    res = look(root, d)
    n = 2_000_000                                                # a big snapshot drive
    k = len(res.l_size)
    res.l_dev = np.resize(res.l_dev, n)
    res.l_ino = np.arange(n, dtype=np.uint64)
    res.l_nlink = np.full(n, 2, np.int64)
    res.l_size = np.full(n, 4096, np.int64)
    res.l_folder = np.resize(res.l_folder, n)
    res.l_name = res.l_name + ["x"] * (n - k)
    res.l_gone = np.zeros(n, bool)
    s1 = by_name(res, root, "snap1")
    t = time.perf_counter()
    res.freed_bytes([s1.path, str(root / "snap2" / "f") if res.find(str(root / "snap2" / "f")) else s1.path])
    assert time.perf_counter() - t < 0.5
