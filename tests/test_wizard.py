"""The step-by-step tool pages: Choose -> Scan -> Review -> Apply -> Done (UI only; the work is the tools' own)."""

import pytest
from conftest import make_drive, write
from PySide6.QtWidgets import QLabel, QMessageBox, QPushButton

from mediasweep.ui import main_window as mw
from mediasweep.ui.trash_dialog import ConfirmTrashDialog
from mediasweep.ui.wizard import APPLY, CHOOSE, DONE, REVIEW, SCAN, ToolWizard

pytestmark = pytest.mark.ui

DATA = "x" * 1536


@pytest.fixture
def win(qtbot, tmp_path, monkeypatch):
    disk = make_drive(tmp_path / "disk", "DISK-1", label="Data")
    monkeypatch.setattr(mw.DrivesPanel, "refresh", lambda self: (setattr(self, "drives", [disk]),
                                                                  self.drives_changed.emit([disk])))
    w = mw.MainWindow()
    qtbot.addWidget(w)
    w.resize(1300, 800)
    w.show()
    w.disk = disk
    return w


def test_stepper_only_offers_steps_you_can_go_back_to(qtbot):
    review = QLabel("results")
    wiz = ToolWizard(["Choose", "Scan", "Review", "Apply", "Done"], None, [QPushButton("Go")], review, "hint")
    qtbot.addWidget(wiz)
    steps = wiz.stepper.steps
    assert wiz.step == CHOOSE and steps[0].state == "current" and not any(s.isEnabled() for s in steps)
    wiz.go(SCAN)
    assert wiz.busy and not any(s.isEnabled() for s in steps)       # no wandering off mid-scan
    wiz.has_results = True
    wiz.go(REVIEW)
    assert [s.state for s in steps] == ["done", "done", "current", "future", "future"]
    assert steps[0].isEnabled() and not steps[1].isEnabled() and not steps[3].isEnabled()
    assert "Step 3 of 5: Review, current" == steps[2].accessibleName()
    steps[0].click()
    assert wiz.step == CHOOSE and steps[2].isEnabled()               # results kept: Review is one click away
    steps[2].click()
    assert wiz.step == REVIEW


def test_duplicates_choose_scan_review_trash_done_undo(win, qtbot, tmp_path, monkeypatch):
    w = win.dup_wizard
    win.show_page("duplicates")
    assert w.step == CHOOSE and win.drives_panel.isVisibleTo(w.choose)   # drives are picked in step 1
    with monkeypatch.context() as m:   # never monkeypatch.undo(): that would also undo the temp-dir isolation
        m.setattr(win.drives_panel, "selected_roots", lambda: [])
        win.scan_btn.click()
    assert w.step == CHOOSE and "Tick at least one" in w.choose.note.text() and w.choose.note.isVisibleTo(win)

    a = write(tmp_path / "disk" / "a.jpg", DATA)
    b = write(tmp_path / "disk" / "copy" / "a.jpg", DATA)
    win.start_scan([str(tmp_path / "disk")])
    assert w.step == SCAN and w.progress.title.text() == "Looking for duplicates" and win.pause_btn.isVisibleTo(win)
    qtbot.waitUntil(lambda: w.step == REVIEW, timeout=10000)
    assert len(win.exact.result.groups) == 1
    win.exact.apply_rule()
    assert len(win.exact.selected) == 1
    trashed = next(p for p in (a, b) if str(p) in win.exact.selected)

    monkeypatch.setattr(ConfirmTrashDialog, "exec", lambda self: ConfirmTrashDialog.Accepted)
    win.trash_selected(win.exact)
    assert w.step == APPLY or w.step == DONE
    qtbot.waitUntil(lambda: w.step == DONE, timeout=10000)
    assert not trashed.exists()
    assert w.done.title.text() == "Moved 1 file to the Trash"
    assert set(w.done.buttons) >= {"Undo", "Open Trash", "See in History", "Scan again"}
    assert not w.has_results                                         # nothing left to review

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    w.done.buttons["Undo"].click()
    assert trashed.exists() and w.step == CHOOSE and "Undone" in w.choose.note.text()


def test_cancelled_scan_goes_back_to_choose(win):
    w = win.dup_wizard
    w.go(SCAN)
    win._on_cancelled()
    assert w.step == CHOOSE and "Nothing was changed" in w.choose.note.text()


def test_movies_steps_follow_the_renamer(win, qtbot, tmp_path, monkeypatch):
    write(tmp_path / "disk" / "dl" / "The.Matrix.1999.1080p.mkv", "m")
    win.config.tmdb_api_key = "goodkey"
    win.config.library_roots = {"DISK-1": "Library"}
    w = win.movie_wizard
    win.show_page("movies")
    assert w.step == CHOOSE and win.drives_panel.isVisibleTo(w.choose)
    win.renamer.find([str(tmp_path / "disk" / "dl")])
    qtbot.waitUntil(lambda: w.step == REVIEW, timeout=10000)
    assert win.renamer.preview.model.plan.active()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    win.renamer.preview.apply_btn.click()
    qtbot.waitUntil(lambda: w.step == DONE, timeout=10000)
    assert w.done.title.text().startswith("Renamed 1 file")
    moved = tmp_path / "disk" / "Library" / "Movies" / "The Matrix (1999)" / "The Matrix (1999).mkv"
    assert moved.exists()
    w.done.buttons["Undo"].click()
    assert not moved.exists() and (tmp_path / "disk" / "dl" / "The.Matrix.1999.1080p.mkv").exists()
    assert w.step == CHOOSE


def test_photos_find_without_folders_says_so_on_choose(win, monkeypatch):
    w = win.photo_wizard
    win.show_page("photos")
    monkeypatch.setattr(win.drives_panel, "selected_roots", lambda: [])
    win.photos.find_btn.click()
    assert w.step == CHOOSE and "Tick at least one" in w.choose.note.text()
