"""The Space page: Choose → Look → Review (block map, biggest folders / files) → Trash → Done, Undo."""

import os
import time

import pytest
from conftest import make_drive
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QLabel, QMessageBox, QToolButton

from mediasweep.core import space
from mediasweep.core.history import History
from mediasweep.core.scanstats import DriveStats, StatsStore
from mediasweep.ui import errors, space_dialog
from mediasweep.ui import main_window as mw
from mediasweep.ui.fmt import human_size
from mediasweep.ui.shortcuts import SHORTCUTS
from mediasweep.ui.sidebar import PAGES
from mediasweep.ui.wizard import CHOOSE, DONE, REVIEW

MiB = 1 << 20


def blob(path, n):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x01" * n)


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
    blob(root / "Old" / "a", 2 * MiB)
    blob(root / "Old" / "b", MiB)
    blob(root / "Videos" / "2021" / "big.mov", 5 * MiB)


def look(win, qtbot, roots=None):
    win.show_page("space")
    win.space.find(roots or [str(win.root)])
    qtbot.waitUntil(lambda: win.space_wizard.step == REVIEW, timeout=10000)
    return win.space


def row_of(model, name):
    for r in range(model.rowCount()):
        if model.index(r, 0).data() == name:
            return r
    raise AssertionError(name)


def test_page_shortcut_and_home_button(win, qtbot):
    keys = [p[0] for p in PAGES]
    assert keys.index("space") == keys.index("empty") + 1
    assert "space" in win.pages and "space" in win.drop_zones
    qtbot.keyClick(win, Qt.Key_7, Qt.ControlModifier)
    assert win.current_page() == "space"
    qtbot.keyClick(win, Qt.Key_9, Qt.ControlModifier)
    assert win.current_page() == "settings"
    assert any("Space" in text for _, items in SHORTCUTS for _, text in items)
    make_tree(win.root)
    win.show_page("home")
    card = win.home.cards[0]
    btn = next(b for b in card.findChildren(QToolButton) if b.toolTip() == "What's using space on this drive")
    btn.click()
    assert win.current_page() == "space"
    qtbot.waitUntil(lambda: win.space_wizard.step == REVIEW, timeout=10000)


def test_look_map_tabs_and_drill_down(win, qtbot):
    make_tree(win.root)
    view = look(win, qtbot)
    assert [b.label for b in view.map.blocks] == ["Videos", "Old"]
    assert view.path_bar.text() == "Data"
    view.tabs.set("files")
    fm = view.files_list.model()
    assert fm.index(0, 0).data() == "big.mov" and fm.index(0, 1).data() == "Videos/2021"
    view.open_folder(view.result.find(str(win.root / "Videos")).id)
    assert view.path_bar.text() == "Data ▸ Videos"
    assert [b.label for b in view.map.blocks] == ["2021"]
    view.map.opened.emit(str(win.root / "Videos" / "2021"))
    assert view.path_bar.text() == "Data ▸ Videos ▸ 2021"
    view.go_up()
    assert view.path_bar.text() == "Data ▸ Videos"


def test_ticks_shared_between_map_lists_and_footer(win, qtbot):
    make_tree(win.root)
    view = look(win, qtbot)
    fl = view.folders_list.model()
    r = row_of(fl, "Old")
    old = str(win.root / "Old")
    fl.setData(fl.index(r, 0), Qt.Checked, Qt.CheckStateRole)
    assert view.ticked() == [old]
    assert next(b for b in view.map.blocks if b.key == old).ticked
    assert view.footer.text().startswith(f"1 ticked · {human_size(view.result.freed_bytes([old]))}")
    assert "Data would have" in view.footer.text()
    view.map.setFocus()
    view.map._set_current(next(i for i, b in enumerate(view.map.blocks) if b.key == old))
    qtbot.keyClick(view.map, Qt.Key_Space)
    assert view.ticked() == [] and view.footer.text() == "Nothing ticked"
    assert fl.index(r, 0).data(Qt.CheckStateRole) == Qt.Unchecked
    view.tabs.set("files")
    ff = view.files_list.model()
    ff.setData(ff.index(0, 0), Qt.Checked, Qt.CheckStateRole)
    assert view.ticked() == [str(win.root / "Videos" / "2021" / "big.mov")]


def test_protected_row_not_tickable(win, qtbot):
    make_tree(win.root)
    blob(win.root / ".hidden" / "x", MiB)
    view = look(win, qtbot, [str(win.root / "Old"), str(win.root / "Videos")])
    fl = view.folders_list.model()
    assert fl.rowCount() == 2                                   # two chosen folders: they're the top level
    for r in range(2):
        assert not (fl.flags(fl.index(r, 0)) & Qt.ItemIsUserCheckable)
        assert fl.index(r, 0).data(Qt.ToolTipRole) == space.PROTECTED
    view = look(win, qtbot)
    fl = view.folders_list.model()
    r = row_of(fl, ".hidden")
    assert not (fl.flags(fl.index(r, 0)) & Qt.ItemIsUserCheckable)
    assert fl.index(r, 0).data(Qt.ToolTipRole) == space.HIDDEN
    view.set_ticked(str(win.root / ".hidden"), True)           # refused here too
    assert view.ticked() == []


def test_trash_confirm_done_undo(win, qtbot, monkeypatch):
    make_tree(win.root)
    StatsStore().update({"DISK-1": DriveStats("DISK-1", "Data", time.time() + 3600, roots=["."],
                                              scanned_with=["DISK-1"])})
    view, wiz = look(win, qtbot), win.space_wizard
    old = str(win.root / "Old")
    size = view.result.freed_bytes([old])
    view.set_ticked(old, True)
    shown = []

    def accept(dlg):
        shown.append((" ".join(l.text() for l in dlg.findChildren(QLabel)), dlg.cancel_btn.isDefault()))
        return QDialog.Accepted
    with monkeypatch.context() as m:
        m.setattr(space_dialog.ConfirmSpaceDialog, "exec", accept)
        view.apply()
        qtbot.waitUntil(lambda: wiz.step == DONE, timeout=10000)
    text, cancel_default = shown[0]
    assert cancel_default
    assert "a" in text and "b" in text                         # the biggest things inside
    assert "no copy found" in text and "the duplicate scan of Data" in text
    assert "free now" in text and "once the Trash is emptied" in text
    assert view.last_message.startswith(f"Moved 1 item ({human_size(size)}) to the Trash")
    assert not os.path.exists(old)
    h = History()
    b = h.batches()[0]
    h.close()
    assert b.kind == "space"
    with monkeypatch.context() as m:
        m.setattr(mw.QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
        win._undo_from(wiz, view.last_report.batch_id)
    assert (win.root / "Old" / "a").exists() and wiz.step == CHOOSE


def test_cancel_in_confirm_changes_nothing(win, qtbot, monkeypatch):
    make_tree(win.root)
    view = look(win, qtbot)
    view.set_ticked(str(win.root / "Old"), True)
    with monkeypatch.context() as m:
        m.setattr(space_dialog.ConfirmSpaceDialog, "exec", lambda dlg: QDialog.Rejected)
        view.apply()
    assert (win.root / "Old").is_dir() and win.space_wizard.step == REVIEW


def test_unplugged_is_said(win, qtbot, monkeypatch):
    said = []
    win.space.said.connect(said.append)
    res = space.SpaceResult()
    res.stale_drives = {"DISK-1"}
    with monkeypatch.context() as m:
        m.setattr(space, "look_space", lambda *a, **k: res)
        win.space.find([str(win.root)])
        qtbot.waitUntil(lambda: bool(said), timeout=10000)
    assert said == ["Data was unplugged while looking, so nothing was found on it. Plug it in and look again."]
    assert win.space_wizard.step == CHOOSE


def test_failure_shows_error_dialog(win, qtbot, monkeypatch):
    shown = []
    with monkeypatch.context() as m:
        m.setattr(space, "look_space", lambda *a, **k: 1 / 0)
        m.setattr(errors, "show_failure", lambda tb, where, parent=None: shown.append(where))
        win.space.find([str(win.root)])
        qtbot.waitUntil(lambda: bool(shown), timeout=10000)
    assert shown == ["looking at what takes space"]
    assert win.space_wizard.step == CHOOSE


def test_trash_never_measured_on_the_ui_thread(win, qtbot, monkeypatch):
    import threading
    make_tree(win.root)
    calls = []
    real = space_dialog.trash_size
    with monkeypatch.context() as m:
        m.setattr(space_dialog, "trash_size",
                  lambda d: calls.append(threading.current_thread() is threading.main_thread()) or real(d))
        view = look(win, qtbot)
        view.set_ticked(str(win.root / "Old"), True)
        m.setattr(space_dialog.ConfirmSpaceDialog, "exec", lambda dlg: QDialog.Rejected)
        view.apply()
    assert calls and not any(calls)
    assert "free once the Trash is emptied" in view.footer.text()


def test_folders_tab_lists_files_and_smaller(win, qtbot):
    make_tree(win.root)
    blob(win.root / "big.iso", 2 * MiB)
    for i in range(3):
        blob(win.root / f"note{i}.txt", 100)
    view = look(win, qtbot)
    fl = view.folders_list.model()
    names = [fl.index(r, 0).data() for r in range(fl.rowCount())]
    assert "big.iso" in names and "3 smaller files" in names
    small = names.index("3 smaller files")
    assert not (fl.flags(fl.index(small, 0)) & Qt.ItemIsUserCheckable)
    assert "3 smaller files" in [b.label for b in view.map.blocks]
    r = names.index("big.iso")
    fl.setData(fl.index(r, 0), Qt.Checked, Qt.CheckStateRole)
    assert view.ticked() == [str(win.root / "big.iso")]
