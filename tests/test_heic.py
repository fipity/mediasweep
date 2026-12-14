"""HEIC (iPhone photos) through the bundled pillow-heif: thumbnails, similar photos, compare."""

import pytest
from conftest import make_drive, present
from test_similar_versions import _scene

from mediasweep.core.dupes import similar as sim
from mediasweep.core.media import thumbs
from mediasweep.core.scanner import scan

def _heic(img, path):
    assert thumbs.enable_heif()
    img.save(path, format="HEIF", quality=80)
    return path

def test_heic_and_jpeg_of_one_picture_are_similar(tmp_path):
    d = make_drive(tmp_path / "disk", "DISK")
    pic = _scene(3, (1200, 900))
    pic.save(tmp_path / "disk" / "IMG_0001.jpg", quality=90)
    _heic(pic, tmp_path / "disk" / "IMG_0001.HEIC")
    _scene(9).save(tmp_path / "disk" / "other.jpg")
    res = sim.find_similar(scan([str(tmp_path / "disk")], [d], []).entries, [d], None, drive_present=present)
    assert [sorted(f.path.rsplit("/", 1)[1] for f in g.files) for g in res.groups] == [["IMG_0001.HEIC", "IMG_0001.jpg"]]
    heic = next(f for f in res.groups[0].files if f.path.endswith(".HEIC"))
    assert heic.details.startswith("1200 × 900")

def test_heic_thumbnail(tmp_path):
    (tmp_path / "photos").mkdir()
    src = _heic(_scene(4, (1600, 1200)), tmp_path / "photos" / "x.heic")
    out = thumbs.make(str(src))
    assert out
    from PIL import Image
    with Image.open(out) as im:
        assert im.format == "JPEG" and im.height <= thumbs.HEIGHT and im.width > im.height

@pytest.mark.ui
def test_compare_opens_heic_at_full_size(qtbot, tmp_path):
    from mediasweep.ui.compare_dialog import load_image, sharpness

    path = _heic(_scene(5, (1400, 1000)), tmp_path / "IMG_0002.HEIC")
    pix, real = load_image(str(path))
    assert (real.width(), real.height()) == (1400, 1000)
    assert (pix.width(), pix.height()) == (1400, 1000)     # not a small thumbnail
    assert sharpness(str(path)) > 0
