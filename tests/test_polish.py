"""Phase 7: toasts, Quick Look, right-click menus, shortcuts, drops on tool pages, welcome, remembered state."""

import os

import pytest
from conftest import make_drive, write
from PySide6.QtCore import QMimeData, QPoint, Qt, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QApplication, QMessageBox
from test_ui import dup_result

from mediasweep.ui import main_window as mw
from mediasweep.ui import quick_look as ql
from mediasweep.ui import ui_state
from mediasweep.ui.dupes_view import ExactDupesView
from mediasweep.ui.file_actions import file_menu

pytestmark = pytest.mark.ui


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


@pytest.fixture(autouse=True)
def no_quick_look_left():
    yield
    if ql._open is not None:
        try:
            ql._open.close()
        except RuntimeError:
            pass
        ql._open = None


def test_toasts_stack_dismiss_and_run_their_action(win, qtbot):
    hit = []
    t1 = win.toaster.show("First")
    t2 = win.toaster.show("Second", "ok", ("Do it", lambda: hit.append(1)))
    assert win.toaster.live() == [t1, t2] and t2.geometry().bottom() > t1.geometry().bottom()
    for i in range(3):
        win.toaster.show(f"More {i}")
    assert len(win.toaster.live()) == 3 and t1.gone           # at most three at a time
    t2.action_btn.click()
    assert hit == [1] and t2.gone


def test_quick_look_in_duplicate_cards_follows_the_list(qtbot, tmp_path):
    drives, result = dup_result(tmp_path)
    v = ExactDupesView()
    qtbot.addWidget(v)
    v.resize(1100, 700)
    v.show()
    v.set_drives(drives)
    v.set_result(result)
    v.cards.setFocus()
    v.cards.set_current(0, 0)
    qtbot.keyClick(v.cards, Qt.Key_Space)
    look = ql._open
    assert look is not None and look.isVisible() and len(look.paths) == 3
    assert look.path == v.cards.current_file().path
    qtbot.keyClick(look, Qt.Key_Right)
    assert tuple(v.cards.current) == (0, 1) and look.path == v.cards.current_file().path
    assert "of 3" in look.count.text() and "modified" in look.facts.text()
    qtbot.keyClick(look, Qt.Key_Space)
    assert not look.isVisible()
    assert v.selected == set()                               # looking never marks anything


def test_quick_look_says_when_a_file_is_gone(qtbot, tmp_path):
    p = tmp_path / "gone.jpg"
    look = ql.quick_look(None, [str(p)], 0)
    qtbot.addWidget(look)
    assert "not there any more" in look.facts.text()


def test_file_menu_offers_open_show_copy(qtbot, tmp_path):
    write(tmp_path / "a.txt", b"x")
    seen = []
    m = file_menu(None, str(tmp_path / "a.txt"), quick_look=lambda: seen.append("ql"),
                  extra=[("Mark for the Trash", "trash-2", lambda: seen.append("trash"))])
    texts = [a.text() for a in m.actions() if not a.isSeparator()]
    assert texts == ["Mark for the Trash", "Quick Look", "Open", "Show in folder", "Copy path"]
    next(a for a in m.actions() if a.text() == "Copy path").trigger()
    assert QApplication.clipboard().text() == str(tmp_path / "a.txt")
    next(a for a in m.actions() if a.text() == "Mark for the Trash").trigger()
    assert seen == ["trash"]
    gone = file_menu(None, str(tmp_path / "nope.txt"))
    assert not next(a for a in gone.actions() if a.text() == "Open").isEnabled()


def test_ctrl_z_asks_before_undoing(win, qtbot, monkeypatch):
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a) or QMessageBox.No)
    win.undo_last()                                          # nothing done yet
    assert not asked and any("Nothing to undo" in t.label.text() for t in win.toaster.live())
    win.files.src.set_path(str(win.disk.mountpoint))
    write(win.disk.mountpoint + "/in/a.txt", b"a")
    from mediasweep.core.executor import apply_plan
    from mediasweep.core.movetool import build_move_plan

    plan = build_move_plan(win.disk.mountpoint + "/in", win.disk.mountpoint + "/out", [win.disk])
    apply_plan(plan, win.history)
    win.undo_last()
    assert asked and "Undo “" in asked[-1][2]
    assert os.path.exists(win.disk.mountpoint + "/out/a.txt")  # said No: nothing undone


def test_shortcuts_window_and_filter_focus(win, qtbot):
    win.show_shortcuts()
    assert win._shortcuts.isVisible() and win._shortcuts.windowTitle() == "Keyboard shortcuts"
    win._shortcuts.close()
    win.show_page("duplicates", animate=False)
    win.dup_wizard.go(2, animate=False)                      # Review
    win.focus_filter()
    assert QApplication.focusWidget() is win.exact.filter
    menu = win.sidebar.menu_btn.menu()
    assert "Undo the last change…" in [a.text() for a in menu.actions()]


def drop(win, key, paths):
    """Qt only delivers drops during a real drag, so hand the event to the page's drop zone like Qt would."""
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    ev = QDropEvent(QPoint(10, 10).toPointF(), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    ev.setAccepted(False)
    win.drop_zones[key].eventFilter(win.pages[key], ev)
    return ev


def test_dropping_folders_starts_the_tool(win, qtbot, tmp_path):
    folder = tmp_path / "disk" / "Movies to sort"
    write(folder / "x.txt", b"x")
    calls = []
    win.renamer.find = lambda roots=None: calls.append(("movies", roots))
    win.drop_zones["movies"].on_drop = lambda f: win._drop_on("movies", win.renamer.find, f)
    drop(win, "movies", [folder])
    assert calls == [("movies", [str(folder)])] and win.current_page() == "movies"
    drop(win, "files", [folder, tmp_path / "disk"])
    assert win.current_page() == "files"
    assert win.files.src.path == str(folder) and win.files.dst.path == str(tmp_path / "disk")
    ev = drop(win, "photos", [folder / "x.txt"])        # a file, not a folder: ignored
    assert not ev.isAccepted() and win.current_page() == "files"


def test_state_is_remembered_and_welcome_shown_once(win, qtbot, tmp_path):
    win.show_page("photos", animate=False)
    win.exact.set_mode("list")
    win.renamer.show_view("tree")
    win.files.src.set_path(str(tmp_path / "disk"))
    win.save_state()
    st = ui_state.load()
    assert st["page"] == "photos" and st["dup_mode"] == "list" and st["movies_view"] == "tree"
    assert oct(os.stat(ui_state.path()).st_mode & 0o777) == "0o600"
    w2 = mw.MainWindow()
    qtbot.addWidget(w2)
    got = w2.restore_state()
    assert w2.current_page() == "photos" and w2.exact.mode() == "list" and w2.similar.mode() == "list"
    assert w2.renamer.switch.value() == "tree" and w2.files.src.path == str(tmp_path / "disk")
    assert not got.get("welcome_seen")
    w2.show_welcome()
    w2._welcome.buttons["duplicates"].click()
    assert w2.current_page() == "duplicates" and ui_state.load()["welcome_seen"] is True
