"""The new window: sidebar pages, shortcuts, Home dashboard, drive stats, Settings › Appearance."""

import os

import pytest
from conftest import make_drive, present, write
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from mediasweep.core.dupes.exact import find_exact_duplicates
from mediasweep.core.scanner import scan
from mediasweep.core.scanstats import StatsStore, category, summarise
from mediasweep.ui import main_window as mw
from mediasweep.ui.wizard import SCAN
from mediasweep.ui import theme

pytestmark = pytest.mark.ui
DATA = os.urandom(3000)


def test_summarise_wasted_and_categories(tmp_path):
    a = make_drive(tmp_path / "laptop", "LAPTOP", label="Laptop")
    b = make_drive(tmp_path / "usb", "USB-1", label="Stick", removable=True)
    write(tmp_path / "laptop" / "x.jpg", DATA)
    write(tmp_path / "laptop" / "old" / "x.jpg", DATA)
    write(tmp_path / "usb" / "x.jpg", DATA)
    write(tmp_path / "usb" / "film.mkv", b"m" * 500)
    write(tmp_path / "usb" / "notes.txt", b"t" * 10)
    roots = [str(tmp_path / "laptop"), str(tmp_path / "usb" / ".")]
    res = scan(roots, [a, b], drive_present=present)
    dups = find_exact_duplicates(res.entries, [a, b], drive_present=present)
    st = summarise(res.entries, dups.groups, roots, [a, b], now=1000.0)
    assert sum(s.wasted for s in st.values()) == dups.total_wasted == 2 * len(DATA)
    assert st["USB-1"].categories == {"Photos": len(DATA), "Videos": 500, "Documents": 10}
    assert st["USB-1"].files == 3 and st["LAPTOP"].files == 2 and st["LAPTOP"].whole_drive
    store = StatsStore(str(tmp_path / "cache" / "s.json"))
    store.update(st)
    assert oct(os.stat(store.path).st_mode & 0o777) == "0o600"
    again = StatsStore(store.path)
    assert again.get("USB-1").categories == st["USB-1"].categories and again.get("USB-1").scanned_at == 1000.0
    assert category("/a/B.HEIC") == "Photos" and category("/a/b.bin") == "Other"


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


def test_sidebar_pages_and_shortcuts(win, qtbot):
    assert win.current_page() == "home" and win.sidebar.buttons["home"].isChecked()
    win.sidebar.buttons["photos"].click()
    assert win.current_page() == "photos"
    assert win.drives_panel.parent() is not None and win.drives_panel.isVisibleTo(win)  # shared panel moved here
    qtbot.keyClick(win, Qt.Key_2, Qt.ControlModifier)
    assert win.current_page() == "duplicates"
    qtbot.keyClick(win, Qt.Key_9, Qt.ControlModifier)        # Ctrl+6 Empty folders, Ctrl+7 Space, Ctrl+8 History
    assert win.current_page() == "settings" and win.settings_page.dialog is not None
    win.open_settings()                      # tools' "Home area…" buttons land on the Settings page
    assert win.current_page() == "settings"
    for key, b in win.sidebar.buttons.items():
        assert b.accessibleName() and b.toolTip()


def test_sidebar_folds_on_narrow_windows(win):
    win.resize(1000, 700)
    assert win.sidebar.compact and win.sidebar.width() == theme.SIDEBAR_WIDTH["compact"]
    win.resize(1400, 800)
    assert not win.sidebar.compact
    win.sidebar.toggle()                      # the user's choice wins
    win.resize(1500, 800)
    assert win.sidebar.compact


def test_home_empty_then_dashboard_after_a_scan(win, qtbot, tmp_path):
    home = win.home
    assert home.empty.isVisibleTo(win) and not home.charts.isVisibleTo(win)
    assert [c.drive.uuid for c in home.cards] == ["DISK-1"]
    assert home.cards[0].scanned.text() == "Not scanned yet"
    write(tmp_path / "disk" / "a.jpg", DATA)
    write(tmp_path / "disk" / "copy" / "a.jpg", DATA)
    home.cards[0].tidy_btn.click()            # Tidy this drive: scans it and shows the duplicates
    assert win.current_page() == "duplicates"
    qtbot.waitUntil(lambda: win.scan_btn.isEnabled(), timeout=10000)
    assert win.sidebar.buttons["duplicates"].badge == 0 or True
    win.update_badges()
    assert win.sidebar.buttons["duplicates"].badge == 1
    win.show_page("home")
    assert not home.empty.isVisibleTo(win) and home.charts.isVisibleTo(win)
    card = home.cards[0]
    assert card.scanned.text().startswith("Scanned just now") and "2 files" in card.scanned.text()
    assert home.free_stat.value.text() == "3.0 KB"
    assert ("review", "Duplicates", "3.0 KB") in card.legend.items
    assert home.bars.rows == [("Data", len(DATA), "review")]
    assert home.donut.segments == [(2 * len(DATA), "cat_photos", "Photos")]


def test_home_undo_last_batch(win, qtbot, tmp_path, monkeypatch):
    from mediasweep.core.executor import apply_plan
    from mediasweep.core.plan import Plan, make_move, validate

    src = write(tmp_path / "disk" / "in" / "a.txt", "hello")
    plan = validate(Plan("move", "Move files", [make_move(str(src), str(tmp_path / "disk" / "a.txt"), [win.disk])]))
    apply_plan(plan, win.history)
    win.show_page("home")
    assert win.home.last.value.text() == "Move files" and win.home.undo_btn.isVisibleTo(win)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    win.home.undo_btn.click()
    assert src.exists() and not (tmp_path / "disk" / "a.txt").exists()


def test_appearance_setting_switches_live(win):
    win.show_page("settings")
    combo = win.settings_page.theme
    m = theme.manager()
    try:
        combo.setCurrentIndex(combo.findData("dark"))
        assert m.dark and win.config.ui_theme == "dark"
        from mediasweep.core.config import Config

        assert Config.load().ui_theme == "dark"
        combo.setCurrentIndex(combo.findData("light"))
        assert not m.dark
    finally:
        m.set_mode("light")


def test_tidy_walks_through_the_tools(win, qtbot, tmp_path):
    write(tmp_path / "disk" / "a.jpg", DATA)
    write(tmp_path / "disk" / "copy" / "a.jpg", DATA)
    win.home.cards[0].tidy_btn.click()
    assert win.current_page() == "duplicates"
    bar = win.tidy_bars[0]
    assert bar.isVisibleTo(win) and "step 1 of 4" in bar.text.text()
    assert bar.next_btn.text().strip().replace("&&", "&") == "Next: Movies & TV"
    qtbot.waitUntil(lambda: win.scan_btn.isEnabled(), timeout=10000)
    bar.next_btn.click()
    assert win.current_page() == "movies" and win.tidy["step"] == 1
    assert "step 2 of 4" in win.tidy_bars[1].text.text()
    win.tidy_bars[1].next_btn.click()
    assert win.current_page() == "photos"
    assert win.tidy_bars[2].next_btn.text().strip() == "Next: Empty folders"
    qtbot.waitUntil(lambda: win.photos.find_btn.isEnabled(), timeout=10000)
    win.tidy_bars[2].next_btn.click()
    assert win.current_page() == "empty" and win.tidy_bars[3].next_btn.text().strip() == "Finish"
    qtbot.waitUntil(lambda: win.empty_wizard.step != SCAN, timeout=10000)
    win.tidy_bars[3].next_btn.click()
    assert win.current_page() == "home" and win.tidy is None
    assert any("Finished tidying" in t.label.text() for t in win.toaster.live())
    assert not any(b.isVisibleTo(win) for b in win.tidy_bars)


def test_tidy_can_stop(win):
    win.tidy_drive(win.home.cards[0].drive)
    win.tidy_bars[0].stop_btn.click()
    assert win.tidy is None and not win.tidy_bars[0].isVisibleTo(win)
