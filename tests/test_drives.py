from conftest import FIXTURES

from mediasweep.core.drives import drive_for_path, parse_lsblk, relpath_on_drive


def drives():
    return parse_lsblk((FIXTURES / "lsblk_sample.json").read_text())


def test_lists_only_mounted_user_filesystems():
    ds = drives()
    mps = [d.mountpoint for d in ds]
    assert "/" in mps
    assert "/media/tester/TESTSTICK" in mps
    assert "/media/tester/Backup Disk" in mps
    assert "/boot/efi" not in mps          # system partition hidden
    assert not any(d.uuid == "5555-6666" for d in ds)  # not mounted
    assert not any(d.fstype == "swap" for d in ds)


def test_identity_label_and_removable():
    by_uuid = {d.uuid: d for d in drives()}
    stick = by_uuid["ABCD-1234"]
    assert stick.label == "TESTSTICK" and stick.fstype == "exfat" and stick.removable
    disk = by_uuid["0123456789ABCDEF"]
    assert disk.removable  # USB transport inherited from the parent disk
    assert disk.fs_family == "ntfs"
    root = by_uuid["00000000-1111-2222-3333-444444444444"]
    assert not root.removable and root.display_name == "Internal disk"
    assert root.mountpoint == "/"  # bind mount ignored, shortest path wins


def test_drive_for_path_uses_longest_mountpoint():
    ds = drives()
    assert drive_for_path("/media/tester/TESTSTICK/DCIM/a.jpg", ds).uuid == "ABCD-1234"
    assert drive_for_path("/home/tester/a.jpg", ds).mountpoint == "/"
    assert drive_for_path("/media/tester/TESTSTICKER/x", ds).mountpoint == "/"
    d = drive_for_path("/media/tester/Backup Disk/Movies/x.mkv", ds)
    assert relpath_on_drive("/media/tester/Backup Disk/Movies/x.mkv", d) == "Movies/x.mkv"
