"""The Empty folders page: Choose → Look → Review → Remove → Done, Undo, History, shortcut."""

import os
import time

import pytest
from conftest import make_drive, write
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from mediasweep.core import emptydirs
from mediasweep.core.history import History
from mediasweep.ui import empty_view, errors
from mediasweep.ui import main_window as mw
from mediasweep.ui.shortcuts import SHORTCUTS
from mediasweep.ui.sidebar import PAGES
from mediasweep.ui.main_tidy import TidyMixin
from mediasweep.ui.wizard import CHOOSE, DONE, REVIEW, SCAN

OLD = time.time() - 30 * 86400


@pytest.fixture
def win(qtbot, tmp_path, monkeypatch):
    disk = make_drive(tmp_path / "disk", "DISK-1", label="Data")
    monkeypatch.setattr(mw.DrivesPanel, "refresh", lambda self: (setattr(self, "drives", [disk]),
                                                                  self.drives_changed.emit([disk])))
    w = mw.MainWindow()
    qtbot.addWidget(w)
    w.resize(1300, 800)
    w.show()
    w.disk, w.root = disk, tmp_path / "disk"
    return w


def make_tree(root):
    (root / "A").mkdir()
    write(root / "B" / "Thumbs.db", "t")
    write(root / "keep.txt", "k")
    for p in (root / "A", root / "B"):
        os.utime(p, (OLD, OLD))


def test_page_and_shortcut(win, qtbot):
    keys = [p[0] for p in PAGES]
    assert keys.index("empty") == keys.index("files") + 1
    assert "empty" in win.pages and "empty" in win.drop_zones
    qtbot.keyClick(win, Qt.Key_6, Qt.ControlModifier)
    assert win.current_page() == "empty"
    assert any("Empty folders" in text for _, items in SHORTCUTS for _, text in items)


def test_find_review_remove_done_undo(win, qtbot, monkeypatch):
    make_tree(win.root)
    view, wiz = win.empty, win.empty_wizard
    win.show_page("empty")
    view.find([str(win.root)])
    qtbot.waitUntil(lambda: wiz.step == REVIEW, timeout=10000)
    model = view.preview.model
    assert model.rowCount() == 2
    assert [model.plan.moves[r].checked for r in range(2)] == [True, True]
    assert model.index(0, 2).data() == "Removed"
    with monkeypatch.context() as m:
        m.setattr(empty_view.QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
        view.apply(model.plan)
        qtbot.waitUntil(lambda: wiz.step == DONE, timeout=10000)
    assert not (win.root / "A").exists() and not (win.root / "B").exists()
    assert view.last_message.startswith("Removed 2 folders (1 leftover file to the Trash)")
    h = History()
    b = h.batches()[0]
    h.close()
    assert b.kind == "empty-folders" and b.folders == 2
    win.history_view.reload()
    assert win.history_view.batches.topLevelItem(0).text(2) == "2 folders"
    with monkeypatch.context() as m:
        m.setattr(mw.QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
        win._undo_from(wiz, view.last_report.batch_id)
    assert (win.root / "A").is_dir() and (win.root / "B" / "Thumbs.db").exists()
    assert wiz.step == CHOOSE


def test_option_saved(win, qtbot):
    make_tree(win.root)
    view = win.empty
    view.leftovers.setChecked(False)
    view.find([str(win.root)])
    qtbot.waitUntil(lambda: win.empty_wizard.step == REVIEW, timeout=10000)
    assert win.config.empty_folders_leftovers is False
    assert view.preview.model.rowCount() == 1          # B holds Thumbs.db: not empty without the option


def test_failure_shows_error_dialog(win, qtbot, monkeypatch):
    shown = []
    with monkeypatch.context() as m:
        m.setattr(emptydirs, "find_empty_dirs", lambda *a, **k: 1 / 0)
        m.setattr(errors, "show_failure", lambda tb, where, parent=None: shown.append(where))
        win.empty.find([str(win.root)])
        qtbot.waitUntil(lambda: bool(shown), timeout=10000)
    assert shown == ["looking for empty folders"]
    assert win.empty_wizard.step == CHOOSE


def test_tidy_ends_with_empty_folders(win, qtbot):
    make_tree(win.root)
    assert len(TidyMixin.TIDY) == 4 and TidyMixin.TIDY[-1] == ("empty", "Empty folders")
    win.tidy = {"drive": win.disk, "step": 2}
    win.tidy_next()
    assert win.current_page() == "empty" and win.tidy["step"] == 3
    qtbot.waitUntil(lambda: win.empty_wizard.step == REVIEW, timeout=10000)
    assert win.empty.preview.model.rowCount() == 2      # looked on that drive
    labels = [a[0] for a in win._tidy_action()]
    assert labels == ["Finish tidying"]
    win.tidy_stop()
    assert win.empty_wizard.step != SCAN


def test_unplugged_drive_is_said(win, qtbot, monkeypatch):
    said = []
    win.empty.said.connect(said.append)
    with monkeypatch.context() as m:
        m.setattr(emptydirs, "find_empty_dirs",
                  lambda *a, **k: emptydirs.EmptyResult(stale_drives={"DISK-1"}))
        win.empty.find([str(win.root)])
        qtbot.waitUntil(lambda: bool(said), timeout=10000)
    assert said == ["Data was unplugged while looking, so nothing was found on it. Plug it in and look again."]


def test_done_counts_every_folder(win, qtbot, monkeypatch):
    (win.root / "A" / "x" / "y").mkdir(parents=True)
    for p in (win.root / "A", win.root / "A" / "x", win.root / "A" / "x" / "y"):
        os.utime(p, (OLD, OLD))
    view, wiz = win.empty, win.empty_wizard
    view.find([str(win.root)])
    qtbot.waitUntil(lambda: wiz.step == REVIEW, timeout=10000)
    assert view.preview.model.rowCount() == 1
    with monkeypatch.context() as m:
        m.setattr(empty_view.QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
        view.apply(view.preview.model.plan)
        qtbot.waitUntil(lambda: wiz.step == DONE, timeout=10000)
    assert view.last_message.startswith("Removed 3 folders.")    # as History counts them, not 1 row


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write into read-only folders")
def test_read_only_folder_explained_in_review(win, qtbot, tmp_path, monkeypatch):
    ntfs = make_drive(tmp_path / "win", "NTFS-1", label="Windows disk", fstype="ntfs3")
    (tmp_path / "win" / "Pictures" / "Old").mkdir(parents=True)
    os.chmod(tmp_path / "win" / "Pictures", 0o555)
    try:
        row = emptydirs.EmptyDir(str(tmp_path / "win" / "Pictures" / "Old"), ntfs, [], [], 0)
        with monkeypatch.context() as m:
            m.setattr(emptydirs, "find_empty_dirs", lambda *a, **k: emptydirs.EmptyResult(dirs=[row]))
            win.empty.find([str(tmp_path / "win")])
            qtbot.waitUntil(lambda: win.empty_wizard.step == REVIEW, timeout=10000)
        text = win.empty.status.text()
        assert "1 folder is in a read-only folder" in text and "Windows marks folders it has customised" in text
    finally:
        os.chmod(tmp_path / "win" / "Pictures", 0o755)
