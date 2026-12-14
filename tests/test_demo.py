"""The demo folder builder (demo/make_demo.py) keeps producing what the README promises."""

import sys
from pathlib import Path

import pytest
from conftest import make_drive, present

from mediasweep.core.dupes.exact import find_exact_duplicates
from mediasweep.core.dupes.similar import find_similar
from mediasweep.core.dupes.versions import find_versions
from mediasweep.core.photos.metadata import MetaReader, kind_of
from mediasweep.core.scanner import scan

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "demo"))
import make_demo  # noqa: E402


def test_demo_folder(tmp_path):
    root = tmp_path / "demo"
    make_demo.main(str(root))
    d = make_drive(root, "DEMO-1")
    entries = scan([str(root)], [d], []).entries
    exact = find_exact_duplicates(entries, [d], drive_present=present)
    assert len(exact.groups) == 5            # 3 backed-up photos, a downloaded photo, report.pdf
    extra = {f.path for g in exact.groups for f in g.files[1:]}
    sim = find_similar(entries, [d], None, exclude=extra, drive_present=present)
    assert [len(g.files) for g in sim.groups] == [3]
    assert [g.title for g in find_versions(entries, [d], prober=lambda p: {}).groups] == ["The Matrix (1999)"]
    with pytest.raises(SystemExit):
        make_demo.main(str(root))            # never writes into a folder that has things in it


def test_demo_photos_carry_dates_and_gps(tmp_path):
    from PIL import Image

    root = tmp_path / "demo"
    make_demo.main(str(root))
    photo = root / "Phone/DCIM/Camera/PXL_20250412_101112.jpg"
    ex = Image.open(photo).getexif()
    assert ex.get_ifd(0x8769)[0x9003] == "2025:04:12 10:11:12"
    gps = ex.get_ifd(0x8825)
    lat = gps[2][0] + gps[2][1] / 60 + gps[2][2] / 3600
    assert gps[1] == "N" and abs(lat - make_demo.SINTRA[0]) < 0.001
    assert kind_of(str(photo)) == "photo" and MetaReader is not None
