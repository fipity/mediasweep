import errno
import os
import stat

import pytest
from conftest import fake_topdirs, write

from mediasweep.core.trash import Trasher, TrashError, home_trash_dir, read_trashinfo


@pytest.fixture
def env(tmp_path):
    """tmp_path is the 'home' filesystem; tmp_path/usb is a separate removable 'drive'."""
    usb = tmp_path / "usb"
    usb.mkdir()
    t = Trasher(topdir_of=fake_topdirs(tmp_path, usb), uid=1000)
    return tmp_path, usb, t


def info_text(path):
    return open(path, encoding="utf-8").read()


def test_home_file_goes_to_home_trash(env):
    home, _, t = env
    f = write(home / "Pictures" / "a.jpg", "x")
    item = t.trash(str(f))
    assert not f.exists()
    assert item.location.is_home
    assert item.trashed_path == os.path.join(home_trash_dir(), "files", "a.jpg")
    assert os.path.exists(item.trashed_path)
    text = info_text(item.info_path)
    assert text.startswith("[Trash Info]\n")
    assert f"Path={f}" in text  # absolute in the home trash
    assert "DeletionDate=" in text


def test_removable_file_stays_on_its_drive(env):
    home, usb, t = env
    f = write(usb / "DCIM" / "b.jpg", "x")
    item = t.trash(str(f))
    assert item.trashed_path == str(usb / ".Trash-1000" / "files" / "b.jpg")
    assert "Path=DCIM/b.jpg\n" in info_text(item.info_path)  # relative to the drive
    assert not os.path.exists(os.path.join(home_trash_dir(), "files", "b.jpg"))
    path, _ = read_trashinfo(item.info_path, str(usb))
    assert path == str(f)


def test_name_clashes_get_numbered(env):
    _, usb, t = env
    a = t.trash(str(write(usb / "one" / "photo.jpg", "1")))
    b = t.trash(str(write(usb / "two" / "photo.jpg", "2")))
    c = t.trash(str(write(usb / "three" / "photo.jpg", "3")))
    names = [os.path.basename(i.trashed_path) for i in (a, b, c)]
    assert names == ["photo.jpg", "photo.2.jpg", "photo.3.jpg"]
    assert open(b.trashed_path).read() == "2"


def test_admin_trash_with_sticky_bit_is_used(env):
    _, usb, t = env
    admin = usb / ".Trash"
    admin.mkdir()
    os.chmod(admin, 0o1777)
    item = t.trash(str(write(usb / "c.txt", "c")))
    assert item.trashed_path == str(admin / "1000" / "files" / "c.txt")


def test_admin_trash_without_sticky_bit_is_ignored(env):
    _, usb, t = env
    (usb / ".Trash").mkdir(mode=0o777)
    os.chmod(usb / ".Trash", 0o777)
    item = t.trash(str(write(usb / "c.txt", "c")))
    assert item.trashed_path == str(usb / ".Trash-1000" / "files" / "c.txt")


def test_symlinked_trash_is_refused(env, tmp_path):
    _, usb, t = env
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.symlink(elsewhere, usb / ".Trash-1000")
    f = write(usb / "d.txt", "d")
    with pytest.raises(TrashError):
        t.trash(str(f))
    assert f.exists() and not any(elsewhere.iterdir())


def test_read_only_drive_is_refused_without_fallback(env):
    _, usb, t = env
    f = write(usb / "e.txt", "e")
    os.chmod(usb, 0o555)
    try:
        assert "read-only" in t.check_writable(str(f))
        with pytest.raises(OSError):
            t.trash(str(f))
        assert f.exists()
        assert not os.path.exists(os.path.join(home_trash_dir(), "files", "e.txt"))
    finally:
        os.chmod(usb, 0o755)


def test_failed_rename_leaves_file_and_cleans_up_info(env, monkeypatch):
    _, usb, t = env
    f = write(usb / "f.txt", "f")

    def boom(src, dst):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    from mediasweep.core import trash as trash_mod
    with monkeypatch.context() as m:
        m.setattr(trash_mod, "rename_noreplace", boom)
        with pytest.raises(OSError):
            t.trash(str(f))
    assert f.read_text() == "f"
    assert list((usb / ".Trash-1000" / "info").iterdir()) == []


def test_folders_are_not_trashed_here(env):
    _, usb, t = env
    (usb / "folder").mkdir()
    with pytest.raises(TrashError):
        t.trash(str(usb / "folder"))


def test_restore_round_trip_and_no_overwrite(env):
    _, usb, t = env
    f = write(usb / "g" / "h.txt", "original")
    item = t.trash(str(f))
    t.restore(item.trashed_path, item.info_path, str(f))
    assert f.read_text() == "original"
    assert not os.path.exists(item.info_path)
    item2 = t.trash(str(f))
    write(f, "a new file took its place")
    with pytest.raises(TrashError):
        t.restore(item2.trashed_path, item2.info_path, str(f))
    assert f.read_text() == "a new file took its place"
    assert os.path.exists(item2.trashed_path)


def test_restore_recreates_missing_folder(env):
    _, usb, t = env
    f = write(usb / "gone" / "deep" / "i.txt", "i")
    item = t.trash(str(f))
    os.rmdir(usb / "gone" / "deep")
    os.rmdir(usb / "gone")
    t.restore(item.trashed_path, item.info_path, str(f))
    assert f.read_text() == "i"


def test_odd_filenames_round_trip(env):
    _, usb, t = env
    weird = usb / "a folder" / "50% off #1 ünïcode?.txt"
    write(weird, "w")
    item = t.trash(str(weird))
    assert "%25" in info_text(item.info_path) and "%20" in info_text(item.info_path)
    assert read_trashinfo(item.info_path, str(usb))[0] == str(weird)
    raw = os.fsdecode(b"bad-\xff-name.txt")
    write(usb / raw, "b")
    item = t.trash(str(usb / raw))
    assert read_trashinfo(item.info_path, str(usb))[0] == str(usb / raw)


def test_only_trashinfo_files_are_ever_unlinked(env, monkeypatch):
    _, usb, t = env
    removed = []
    real_unlink = os.unlink
    monkeypatch.setattr(os, "unlink", lambda p, *a, **k: (removed.append(str(p)), real_unlink(p, *a, **k)))
    monkeypatch.setattr(os, "remove", lambda p, *a, **k: (removed.append(str(p)), real_unlink(p, *a, **k)))
    f = write(usb / "j.txt", "j")
    item = t.trash(str(f))
    t.restore(item.trashed_path, item.info_path, str(f))
    assert f.read_text() == "j"
    assert removed and all(p.endswith(".trashinfo") for p in removed)


def test_trash_dirs_are_private(env):
    _, usb, t = env
    t.trash(str(write(usb / "k.txt", "k")))
    assert stat.S_IMODE(os.stat(usb / ".Trash-1000").st_mode) == 0o700
