import pytest
from conftest import make_drive, write
from PySide6.QtWidgets import QDialog, QMessageBox

from mediasweep.core.config import Config
from mediasweep.ui.renamer_view import MatchDialog, RenamerView
from mediasweep.ui.settings_dialog import SettingsDialog

pytestmark = pytest.mark.ui


class Panel:
    def __init__(self, drives, roots):
        self.drives, self._roots = drives, roots

    def selected_roots(self):
        return self._roots


@pytest.fixture
def setup(tmp_path):
    d = make_drive(tmp_path / "disk", "DISK-1", label="Media")
    write(tmp_path / "disk" / "dl" / "The.Matrix.1999.1080p.mkv", "m")
    write(tmp_path / "disk" / "dl" / "Breaking.Bad.S01E01.mkv", "b")
    write(tmp_path / "disk" / "dl" / "Some.Obscure.Film.mkv", "o")
    cfg = Config(tmdb_api_key="goodkey", library_roots={"DISK-1": "Library"})
    return d, cfg, Panel([d], [str(tmp_path / "disk" / "dl")]), tmp_path


def test_find_preview_and_apply(qtbot, setup, monkeypatch):
    d, cfg, panel, root = setup
    v = RenamerView(panel, cfg, open_settings=lambda: None)
    qtbot.addWidget(v)
    v.find()
    qtbot.waitUntil(lambda: v.preview.model is not None, timeout=10000)
    plan = v.preview.model.plan
    assert len(plan.moves) == 3
    assert "2 ready, 1 unsure" in v.status.text()
    matrix = next(m for m in plan.moves if "Matrix" in m.src)
    assert matrix.info["match"].poster_file  # poster fetched from the (fake) TMDB
    assert v.preview.model.data(v.preview.model.index(plan.moves.index(matrix), 0), 1) is not None  # decoration

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    with qtbot.waitSignal(v.applied, timeout=10000):
        v.preview.apply_btn.click()
    assert (root / "disk" / "Library" / "Movies" / "The Matrix (1999)" / "The Matrix (1999).mkv").exists()
    assert (root / "disk" / "dl" / "Some.Obscure.Film.mkv").exists()  # unsure row was not ticked


def test_match_dialog_search_and_pick(qtbot, setup):
    d, cfg, panel, root = setup
    v = RenamerView(panel, cfg, open_settings=lambda: None)
    qtbot.addWidget(v)
    v.find()
    qtbot.waitUntil(lambda: v.preview.model is not None, timeout=10000)
    plan = v.preview.model.plan
    move = next(m for m in plan.moves if "Obscure" in m.src)
    dlg = MatchDialog(move, cfg)
    qtbot.addWidget(dlg)
    assert dlg.results.count() == 2  # the two candidates
    dlg.query.setText("The Matrix")
    dlg.search()
    assert "The Matrix (1999)" in dlg.results.item(0).text()
    dlg.results.setCurrentRow(0)
    dlg._ok()
    assert dlg.result() == QDialog.Accepted and dlg.chosen.tmdb_id == 603


def test_settings_save_and_test_key(qtbot, monkeypatch, tmp_path):
    d = make_drive(tmp_path / "usb", "USB-1", label="STICK")
    cfg = Config()
    dlg = SettingsDialog(cfg, [d])
    qtbot.addWidget(dlg)
    dlg.key.setText("goodkey")
    shown = {}
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown.setdefault("ok", a[2]))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.setdefault("bad", a[2]))
    dlg._test_key()
    assert shown == {"ok": "The key works."}
    dlg.key.setText("wrong")
    dlg._test_key()
    assert "rejected" in shown["bad"]
    dlg.key.setText("goodkey")
    dlg.roots["USB-1"] = "Media"
    dlg._save()
    again = Config.load()
    assert again.tmdb_api_key == "goodkey" and again.library_roots == {"USB-1": "Media"}


def test_options_rebuild_preview_and_apply_summary(qtbot, tmp_path, monkeypatch):
    d = make_drive(tmp_path / "disk", "DISK-1", label="Media")
    rel = tmp_path / "disk" / "dl" / "The.Matrix.1999.1080p"
    write(rel / "The.Matrix.1999.1080p.mkv", "m")
    write(rel / "The.Matrix.1999.1080p.en.srt", "s")
    write(rel / "info.nfo", "n")
    cfg = Config(tmdb_api_key="goodkey", library_roots={"DISK-1": "Library"})
    v = RenamerView(Panel([d], [str(tmp_path / "disk" / "dl")]), cfg, open_settings=lambda: None)
    qtbot.addWidget(v)
    assert not v.opt_junk.isChecked() and v.opt_subs.isChecked() and v.opt_dirs.isChecked()
    v.find()
    qtbot.waitUntil(lambda: v.preview.model is not None, timeout=10000)
    assert "1 subtitle file goes with them" in v.status.text()
    assert not any(m.action == "trash" for m in v.preview.model.plan.moves)
    v.opt_junk.setChecked(True)
    assert Config.load().clean_junk is True
    assert sum(m.action == "trash" for m in v.preview.model.plan.moves) == 1
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    with qtbot.waitSignal(v.applied, timeout=10000):
        v.preview.apply_btn.click()
    assert "Renamed 2 files, 1 junk file to the Trash, 1 empty folder removed" in v.status.text()
    assert (tmp_path / "disk" / "Library" / "Movies" / "The Matrix (1999)" / "The Matrix (1999).en.srt").exists()
    assert not rel.exists()
