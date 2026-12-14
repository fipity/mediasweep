import pytest
from conftest import make_drive
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QInputDialog, QMessageBox

from mediasweep.core.config import Config
from mediasweep.core.photos import metadata
from mediasweep.ui.photos_view import PhotosView

pytestmark = pytest.mark.ui


class Panel:
    def __init__(self, drives, roots):
        self.drives, self._roots = drives, roots

    def selected_roots(self):
        return self._roots


def _jpeg(path, colour="steelblue"):
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QImage(64, 48, QImage.Format_RGB32)
    img.fill(QColor(colour))
    assert img.save(str(path), "JPG")


def test_find_group_slide_and_sort(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(metadata, "exiftool_path", lambda: None)  # dates from file names only
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1", label="Photos")
    for n, c in (("IMG_20240105_101112.jpg", "red"), ("IMG_20240105_121112.jpg", "green"),
                 ("IMG_20240210_080000.jpg", "blue")):
        _jpeg(root / "Camera" / n, c)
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
    assert v.events.topLevelItemCount() == 1 + 2
    v.gap.setValue(1)  # two events on 5 January (they share the day's folder: no place names)
    assert v.events.topLevelItemCount() == 1 + 3
    assert Config.load().event_gap_hours == 1

    # merge the two January events back into one
    v.events.topLevelItem(1).setSelected(True)
    v.events.topLevelItem(2).setSelected(True)
    assert v.merge_btn.isEnabled() and not v.rename_btn.isEnabled()
    v.merge_btn.click()
    assert v.events.topLevelItemCount() == 1 + 2
    v.gap.setValue(2)  # the merge survives moving the slider
    assert v.events.topLevelItemCount() == 1 + 2

    # split it again at the 12:11 photo, then rename that event
    v.events.setCurrentItem(v.events.topLevelItem(1))
    assert v.preview.proxy.rowCount() == 2
    v.preview.view.setCurrentIndex(v.preview.proxy.index(1, 1))
    v.split_btn.click()
    assert v.events.topLevelItemCount() == 1 + 3
    v.events.clearSelection()
    v.events.setCurrentItem(v.events.topLevelItem(2))
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Beach / picnic", True))
    v.rename_btn.click()
    assert v.events.topLevelItem(2).text(0) == "2024-01-05 Beach - picnic"   # made safe for a folder name
    assert v.events.currentItem() is v.events.topLevelItem(2)                  # selection kept
    assert v.preview.proxy.rowCount() == 1
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    with qtbot.waitSignal(v.applied, timeout=10000):
        v.preview.apply_btn.click()
    assert (root / "Library" / "2024" / "2024-01-05" / "2024-01-05_10-11-12.jpg").exists()
    assert (root / "Library" / "2024" / "2024-01-05 Beach - picnic" / "2024-01-05_12-11-12.jpg").exists()
    assert (root / "Library" / "2024" / "2024-02-10" / "2024-02-10_08-00-00.jpg").exists()
    assert "Sorted 3 files" in v.status.text()


def test_duplicates_left_alone_and_map(qtbot, tmp_path, monkeypatch):
    from mediasweep.core.photos import events as ev_mod

    recs = {"a.jpg": {"EXIF:DateTimeOriginal": "2024:03:08 10:00:00", "Composite:GPSLatitude": -41.0,
                      "Composite:GPSLongitude": 151.5},
            "b.jpg": {"EXIF:DateTimeOriginal": "2024:03:08 11:00:00", "Composite:GPSLatitude": -41.01,
                      "Composite:GPSLongitude": 151.51}}
    monkeypatch.setattr(metadata, "exiftool_path", lambda: "/fake/exiftool")
    monkeypatch.setattr(metadata, "run_exiftool", lambda paths, exe=None: [
        {"SourceFile": p, **recs.get(p.rsplit("/", 1)[-1].replace("copy-", ""), {})} for p in paths])
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1", label="Photos")
    _jpeg(root / "Camera" / "a.jpg")
    (root / "Camera" / "b.jpg").write_bytes(b"different" * 100)
    (root / "Old" / "copy-a.jpg").parent.mkdir()
    (root / "Old" / "copy-a.jpg").write_bytes((root / "Camera" / "a.jpg").read_bytes())  # same bytes
    lib = root / "Library" / "2024" / "2024-03-08"
    lib.mkdir(parents=True)
    (lib / "2024-03-08_11-00-00.jpg").write_bytes((root / "Camera" / "b.jpg").read_bytes())  # already sorted
    cfg = Config(photo_library_drive="DISK-1", photo_library_rel="Library")
    v = PhotosView(Panel([d], [str(root / "Camera"), str(root / "Old")]), cfg, open_settings=lambda: None)
    qtbot.addWidget(v)
    v.find()
    qtbot.waitUntil(lambda: v.preview.model is not None, timeout=10000)
    moves = {m.src.rsplit("/", 1)[-1]: m for m in v.preview.model.plan.moves}
    assert moves["a.jpg"].checked and not moves["a.jpg"].problems
    assert not moves["copy-a.jpg"].checked and "Exact copy of a.jpg" in moves["copy-a.jpg"].problems[0]
    assert not moves["b.jpg"].checked and "already in your library" in moves["b.jpg"].problems[0]
    assert "2 exact copies" in v.status.text()
    # map: one dot for the event, selecting the event shows its photos' points
    assert len(v.map._markers) == 1
    v.events.setCurrentItem(v.events.topLevelItem(1))
    assert len(v.map._points) == 3
    assert not v.map.online.isChecked() and v.map._tiles == {}   # offline by default: no tiles
    # turning the option off lets the copies be sorted too
    v.skip_dupes.setChecked(False)
    moves = {m.src.rsplit("/", 1)[-1]: m for m in v.preview.model.plan.moves}
    assert not moves["copy-a.jpg"].problems
    assert not any("Exact copy" in p for p in moves["b.jpg"].problems)  # still can't overwrite the library file
    assert ev_mod.EventEdits().names == {}


def test_import_from_phone(qtbot, tmp_path, monkeypatch):
    import os

    monkeypatch.setattr(metadata, "exiftool_path", lambda: None)  # dates from file names only
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    lib_root = tmp_path / "disk"
    d = make_drive(lib_root, "DISK-1", label="Photos")
    cfg = Config(photo_library_drive="DISK-1", photo_library_rel="Library")
    v = PhotosView(Panel([d], []), cfg, open_settings=lambda: None)
    qtbot.addWidget(v)
    v.import_phone()
    assert "No phone found" in v.status.text()
    phone = tmp_path / "_gvfs" / "mtp:host=Google_Pixel_8_1A2B3C4D5E"   # conftest's fake gvfs folder
    phone.mkdir(parents=True)
    v.import_phone()
    assert "Google Pixel 8 is connected but shows no storage" in v.status.text()
    camera = phone / "Internal shared storage" / "DCIM" / "Camera"
    _jpeg(camera / "PXL_20240105_101112.jpg", "red")
    _jpeg(camera / "PXL_20240105_121112.jpg", "green")

    def run_import():
        v.import_phone()
        qtbot.waitUntil(lambda: v.preview.model is not None and v.found is not None, timeout=10000)
        return {os.path.basename(m.src): m for m in v.preview.model.plan.moves}

    rows = run_import()
    assert v.preview.apply_btn.text() == "Import"
    assert all(m.action == "copy" and m.checked and m.ok for m in rows.values())
    assert v.status.text().startswith("On Google Pixel 8: 2 photos/videos")
    with qtbot.waitSignal(v.applied, timeout=10000):
        v.preview.apply_btn.click()
    day = lib_root / "Library" / "2024" / "2024-01-05"
    assert sorted(os.listdir(day)) == ["2024-01-05_10-11-12.jpg", "2024-01-05_12-11-12.jpg"]
    assert sorted(os.listdir(camera)) == ["PXL_20240105_101112.jpg", "PXL_20240105_121112.jpg"]  # phone untouched
    assert "Imported 2 files from Google Pixel 8; the phone wasn't changed" in v.status.text()
    assert v.preview.apply_btn.text() == "Sort" and v.phone is None

    # Next time: both are already in the library (same bytes), so nothing is ticked.
    rows = run_import()
    assert all(not m.checked and "already in your library" in m.problems[0] for m in rows.values())
    assert "2 are already in your library" in v.status.text()
    # Deleted one from the library since? It was imported before, so it stays unticked (tick to bring it back).
    (day / "2024-01-05_10-11-12.jpg").unlink()
    rows = run_import()
    m = rows["PXL_20240105_101112.jpg"]
    assert not m.checked and m.ok and "imported on" in m.info["details"]
    assert "1 was imported before and is left unticked" in v.status.text()


class _FakePlaces:
    ready = True

    def search(self, text, limit=20):
        towns = [("Fakeham, Nowhere", -41.0, 151.49), ("Testville, Nowhere", -41.02, 151.53)]
        return [t for t in towns if t[0].lower().startswith(text.lower())]


def test_area_dialog_and_settings_save(qtbot, tmp_path):
    from PySide6.QtWidgets import QDialogButtonBox

    from mediasweep.core.config import Config
    from mediasweep.ui.area_names import AreaDialog, AreaNamesEditor, describe
    from mediasweep.ui.settings_dialog import SettingsDialog

    dlg = AreaDialog(_FakePlaces(), taken={"Fake Lake"})
    qtbot.addWidget(dlg)
    ok = dlg.buttons.button(QDialogButtonBox.Ok)
    assert not ok.isEnabled()
    dlg.name.setText("fake lake")                      # taken (case doesn't matter)
    dlg.search.setText("fake")
    dlg._add(dlg.results.item(0))
    dlg._add(dlg.results.item(0))                      # the same place twice: once
    assert not ok.isEnabled() and "already" in dlg.problem.text()
    dlg.name.setText("Fake Isle")
    dlg.search.setText("test")
    dlg._add(dlg.results.item(0))
    assert ok.isEnabled()
    area = dlg.result_area()
    assert area["name"] == "Fake Isle" and [p["name"] for p in area["places"]] == ["Fakeham", "Testville"]
    assert describe(area) == "Fake Isle  ←  Fakeham, Testville"

    cfg = Config()
    s = SettingsDialog(cfg, [])
    qtbot.addWidget(s)
    assert isinstance(s.area_editor, AreaNamesEditor)
    s.area_editor._dialog = lambda area, skip: dict(area or {}, name="Fake Isle", places=[
        {"name": "Fakeham", "lat": -41.0, "lon": 151.49}])
    s.area_editor.add()
    s._save()
    assert Config.load().area_names == [{"name": "Fake Isle", "places": [{"name": "Fakeham", "lat": -41.0,
                                                                             "lon": 151.49}]}]
