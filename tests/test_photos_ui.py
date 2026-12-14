import pytest
from conftest import make_drive
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QMessageBox

from mediasweep.core.config import Config
from mediasweep.core.photos import metadata
from mediasweep.ui.photos_view import PhotosView

pytestmark = pytest.mark.ui


class Panel:
    def __init__(self, drives, roots):
        self.drives, self._roots = drives, roots

    def selected_roots(self):
        return self._roots


def _jpeg(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QImage(64, 48, QImage.Format_RGB32)
    img.fill(QColor("steelblue"))
    assert img.save(str(path), "JPG")


def test_find_group_slide_and_sort(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(metadata, "exiftool_path", lambda: None)  # dates from file names only
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1", label="Photos")
    for n in ("IMG_20240105_101112.jpg", "IMG_20240105_121112.jpg", "IMG_20240210_080000.jpg"):
        _jpeg(root / "Camera" / n)
    (root / "Downloads").mkdir()
    (root / "Downloads" / "The.Matrix.1999.mkv").write_text("movie")
    cfg = Config(photo_library_drive="DISK-1", photo_library_rel="Library", event_gap_hours=6)
    v = PhotosView(Panel([d], [str(root)]), cfg, open_settings=lambda: None)
    qtbot.addWidget(v)
    v.find()
    qtbot.waitUntil(lambda: v.preview.model is not None, timeout=10000)
    text = v.status.text()
    assert "3 photos/videos in 2 event folders" in text   # 10:11 and 12:11 are 2 h apart: same event
    assert "3 have a guessed date (from the file name)" in text
    assert "1 video looks like movies/TV and was left alone" in text
    assert "exiftool isn't installed" in text
    assert v.preview.model.data(v.preview.model.index(0, 0), 1) is not None  # thumbnail
    v.gap.setValue(1)  # two events on 5 January, but with no place name they share the day's folder
    assert v.events.topLevelItemCount() == 1 + 2
    assert Config.load().event_gap_hours == 1
    v.events.setCurrentItem(v.events.topLevelItem(1))
    assert v.preview.proxy.rowCount() == 2
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    with qtbot.waitSignal(v.applied, timeout=10000):
        v.preview.apply_btn.click()
    assert (root / "Library" / "2024" / "2024-01-05" / "2024-01-05_12-11-12.jpg").exists()
    assert (root / "Library" / "2024" / "2024-02-10" / "2024-02-10_08-00-00.jpg").exists()
    assert "Sorted 3 files" in v.status.text()
