"""Finding empty folders: what counts as empty, what is never offered, what starts unticked."""

import os
import time

import pytest
from conftest import make_drive, present, write

from mediasweep.core import emptydirs as ed
from mediasweep.core.config import Config
from mediasweep.core.scanner import Cancelled, ScanControl

DAY = 86400 * 10**9
LATER = time.time_ns() + 30 * DAY        # "now" a month ahead: every folder made by the test is old


@pytest.fixture
def disk(tmp_path):
    root = tmp_path / "disk"
    return root, make_drive(root, "DISK-1", label="Disk")


def find(root, d, config=None, **kw):
    kw.setdefault("now_ns", LATER)
    kw.setdefault("drive_present", present)
    return ed.find_empty_dirs([str(root)], [d], config or Config(), **kw)


def names(res, root):
    return [os.path.relpath(x.path, root) for x in res.dirs]


def test_plain_and_nested_empty(disk):
    root, d = disk
    (root / "A").mkdir()
    (root / "B" / "x" / "y").mkdir(parents=True)
    write(root / "keep.txt", "x")
    res = find(root, d)
    assert names(res, root) == ["A", "B"]
    b = res.dirs[1]
    assert b.inner == [str(root / "B" / "x" / "y"), str(root / "B" / "x")]
    assert b.drive is d and b.leftovers == [] and b.unticked == ""
    assert res.looked >= 4


def test_real_file_anywhere_below_means_not_empty(disk):
    root, d = disk
    write(root / "C" / "x" / "photo.jpg", "jpg")
    (root / "C" / "empty").mkdir()
    res = find(root, d)
    assert names(res, root) == ["C/empty"]


def test_leftovers_count_as_empty_only_with_option(disk):
    root, d = disk
    write(root / "D" / "Thumbs.db", "t")
    write(root / "D" / "sub" / ".DS_Store", "m")
    write(root / "D" / "._a.jpg", b"x" * 100)
    write(root / "E" / "folder.jpg", "a real picture")
    write(root / "F" / "._big", b"x" * 5000)
    res = find(root, d, leftovers=True)
    assert names(res, root) == ["D"]
    assert sorted(res.dirs[0].leftovers) == sorted(str(root / p) for p in ("D/Thumbs.db", "D/sub/.DS_Store", "D/._a.jpg"))
    assert names(find(root, d, leftovers=False), root) == []
    assert ed.is_leftover("DESKTOP.INI", 10) and ed.is_leftover("ehthumbs.db", 10)
    assert not ed.is_leftover("folder.jpg", 10) and not ed.is_leftover("._x", ed.APPLEDOUBLE_MAX + 1)


def test_symlink_is_content_and_not_followed(disk, tmp_path, monkeypatch):
    root, d = disk
    target = tmp_path / "elsewhere" / "dir"
    (target / "deep").mkdir(parents=True)
    (root / "G").mkdir()
    os.symlink(target, root / "G" / "link")
    seen = []
    real = os.scandir

    def spy(p):
        seen.append(str(p))
        return real(p)
    monkeypatch.setattr(ed.os, "scandir", spy)
    res = find(root, d)
    assert names(res, root) == []
    assert not any(str(tmp_path / "elsewhere") in s or s.endswith("/link") for s in seen)


def test_hidden_folders_are_content_and_never_entered(disk):
    root, d = disk
    (root / "H" / ".config").mkdir(parents=True)
    (root / ".hidden-empty").mkdir()
    assert names(find(root, d), root) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read anything")
def test_unreadable_is_not_empty(disk):
    root, d = disk
    (root / "I" / "locked").mkdir(parents=True)
    os.chmod(root / "I" / "locked", 0)
    try:
        res = find(root, d)
    finally:
        os.chmod(root / "I" / "locked", 0o755)
    assert names(res, root) == []
    assert [p for p, _ in res.errors] == [str(root / "I" / "locked")]


def test_never_offered(tmp_path, monkeypatch):
    home = tmp_path / "home"
    d = make_drive(tmp_path, "HOME-DISK")                       # the drive root holds home and the rest
    (home / ".config").mkdir(parents=True)
    (home / ".config" / "user-dirs.dirs").write_text(
        '# written by xdg-user-dirs-update\nXDG_DOWNLOAD_DIR="$HOME/Descargas"\nXDG_PICTURES_DIR="$HOME/Imágenes"\n')
    for n in ("Descargas", "Downloads", "Imágenes", "Desktop", "snap"):
        (home / n).mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))   # CI runners set their own
    lib = make_drive(tmp_path / "media", "MEDIA-1", label="Media")
    (tmp_path / "media" / "Library" / "Movies").mkdir(parents=True)
    (tmp_path / "media" / "Photos").mkdir()
    (tmp_path / "media" / "proj" / "build").mkdir(parents=True)
    write(tmp_path / "media" / "proj" / "pyproject.toml", "[project]")
    (tmp_path / "media" / "$RECYCLE.BIN").mkdir()
    (tmp_path / "media" / ".Trash-1000").mkdir()
    (tmp_path / "media" / "Skipped" / "inner").mkdir(parents=True)
    (tmp_path / "media" / "chosen").mkdir()
    own = tmp_path / "media" / "ms-data"
    own.mkdir()
    monkeypatch.setenv("MEDIASWEEP_DATA_DIR", str(own))
    (tmp_path / "media" / "Plain").mkdir()                       # the only one that may go
    config = Config()
    config.library_roots = {"MEDIA-1": "Library"}
    config.photo_library_drive, config.photo_library_rel = "MEDIA-1", "Photos"
    config.excluded = config.excluded + [str(tmp_path / "media" / "Skipped")]
    assert {"Descargas", "Downloads", "Imágenes", "Desktop", "snap"} <= {
        os.path.basename(p) for p in ed.special_dirs(str(home))}
    res = ed.find_empty_dirs([str(home), str(tmp_path / "media"), str(tmp_path / "media" / "chosen")], [d, lib],
                             config, now_ns=LATER, drive_present=present)
    assert names(res, tmp_path) == ["media/Plain"]


def test_unticked_reasons(disk):
    root, d = disk
    now = time.time_ns()
    for n, age_days in (("recent", 2), ("ours", 2), ("old", 30)):
        (root / n).mkdir()
        t = (now - age_days * DAY) / 1e9
        os.utime(root / n, (t, t))
    write(root / "icon" / "desktop.ini", "[.ShellClassInfo]\r\nIconResource=C:\\x.ico,0\r\n")
    t = (now - 30 * DAY) / 1e9
    os.utime(root / "icon", (t, t))
    res = find(root, d, now_ns=now, recently_emptied={str(root / "ours")})
    why = {os.path.basename(x.path): x.unticked for x in res.dirs}
    assert why == {"recent": "Changed this week", "ours": "", "old": "", "icon": "Has a custom Windows icon"}


def test_unplugged_drive_mid_scan(disk, monkeypatch):
    root, d = disk
    for n in "abc":
        (root / n / "x").mkdir(parents=True)
    gone = {"now": False}
    real = os.scandir

    def flaky(p):
        if str(p) != str(root):
            gone["now"] = True
            raise OSError(5, "Input/output error")
        return real(p)
    monkeypatch.setattr(ed.os, "scandir", flaky)
    res = find(root, d, drive_present=lambda dr: not gone["now"])
    assert res.stale_drives == {"DISK-1"} and res.dirs == []


def test_cancel(disk):
    root, d = disk
    for i in range(600):
        (root / f"f{i}").mkdir()
    control = ScanControl()
    with pytest.raises(Cancelled):
        find(root, d, control=control, progress=lambda p: control.cancel())


def test_phone_drive_skipped(tmp_path, monkeypatch):
    phone = make_drive(tmp_path / "phone", "phone:abc", label="Pixel", fstype="mtp")
    (tmp_path / "phone" / "DCIM" / "empty").mkdir(parents=True)
    walked = []
    real = os.scandir
    monkeypatch.setattr(ed.os, "scandir", lambda p: walked.append(p) or real(p))
    res = ed.find_empty_dirs([str(tmp_path / "phone")], [phone], Config(), now_ns=LATER, drive_present=present)
    assert res.dirs == [] and walked == []


def test_phone_folder_under_gvfs_never_offered(tmp_path, monkeypatch):
    """A phone added as an extra folder lies on the system disk as far as lsblk knows: still never touched."""
    gvfs = tmp_path / "gvfs"
    monkeypatch.setenv("MEDIASWEEP_GVFS_DIR", str(gvfs))
    d = make_drive(tmp_path, "SYS-1")
    (gvfs / "mtp:host=Phone_123" / "Internal" / "DCIM").mkdir(parents=True)
    (tmp_path / "plain").mkdir()
    assert names(find(gvfs / "mtp:host=Phone_123", d), tmp_path) == []
    assert names(find(tmp_path, d), tmp_path) == ["plain"]     # gvfs below a root is content, never entered


def test_code_project_above_the_chosen_folder(tmp_path):
    d = make_drive(tmp_path, "DISK-1")
    write(tmp_path / "webapp" / "package.json", "{}")
    (tmp_path / "webapp" / "src" / "uploads").mkdir(parents=True)
    write(tmp_path / "webapp" / "src" / "main.js", "x")
    assert names(find(tmp_path / "webapp" / "src", d), tmp_path) == []


def test_drive_gone_on_second_root_drops_its_first_rows_too(tmp_path, monkeypatch):
    d = make_drive(tmp_path, "DISK-1")      # roots go shortest first: "a" is walked before "second" fails
    (tmp_path / "a" / "empty").mkdir(parents=True)
    (tmp_path / "second" / "x").mkdir(parents=True)
    gone = {"now": False}
    real = os.scandir

    def scandir(p):
        if str(p).startswith(str(tmp_path / "second")):
            gone["now"] = True
            raise OSError(5, "Input/output error")
        return real(p)
    with monkeypatch.context() as m:
        m.setattr(ed.os, "scandir", scandir)
        res = ed.find_empty_dirs([str(tmp_path / "a"), str(tmp_path / "second")], [d], Config(), now_ns=LATER,
                                 drive_present=lambda drive: not gone["now"])
    assert res.stale_drives == {"DISK-1"}
    assert res.dirs == [], [x.path for x in res.dirs]
