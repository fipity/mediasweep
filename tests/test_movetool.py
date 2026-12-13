import os

from conftest import make_drive, write

from mediasweep.core.movetool import build_move_plan


def test_build_move_plan_structure_names_and_target_inside_source(tmp_path):
    laptop = make_drive(tmp_path / "laptop", "LAPTOP")
    usb = make_drive(tmp_path / "usb", "USB-1", label="STICK", fstype="exfat", removable=True)
    src = tmp_path / "laptop" / "Phone"
    write(src / "a.jpg", "a")
    write(src / "Trip: Day 1" / "b?.jpg", "b")
    write(src / ".Trash-1000" / "files" / "old.jpg", "x")
    os.symlink(src / "a.jpg", src / "link.jpg")

    p = build_move_plan(str(src), str(tmp_path / "usb" / "Phone"), [laptop, usb])
    rels = sorted(m.dst_rel for m in p.moves)
    assert rels == ["Phone/Trip - Day 1/b.jpg", "Phone/a.jpg"]  # safe for exFAT; trash & symlink skipped
    assert all(m.ok and m.cross_drive for m in p.moves)

    flat = build_move_plan(str(src), str(tmp_path / "usb" / "Flat"), [laptop, usb], keep_structure=False)
    assert sorted(m.dst_rel for m in flat.moves) == ["Flat/a.jpg", "Flat/b.jpg"]

    write(src / "x" / "a.jpg", "another a")
    flat = build_move_plan(str(src), str(tmp_path / "usb" / "Flat"), [laptop, usb], keep_structure=False)
    assert sorted(m.dst_rel for m in flat.moves) == ["Flat/a (2).jpg", "Flat/a.jpg", "Flat/b.jpg"]

    inside = build_move_plan(str(src), str(src / "sorted"), [laptop, usb])
    write(src / "sorted" / "already.jpg", "s")
    inside = build_move_plan(str(src), str(src / "sorted"), [laptop, usb])
    assert not any("sorted/" in m.src_rel for m in inside.moves)
