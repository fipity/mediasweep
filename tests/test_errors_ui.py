import sys
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtGui import QDesktopServices, QGuiApplication

from mediasweep.core import applog
from mediasweep.ui import errors
from mediasweep.ui.main_window import MainWindow
from test_accessibility import unnamed

pytestmark = pytest.mark.ui
TB = ('Traceback (most recent call last):\n  File "{home}/x/core/scanner.py", line 7, in walk\n'
      "OSError: [Errno 5] Input/output error: '{home}/Pictures/a.jpg'\n")


@pytest.fixture
def reporter(monkeypatch, qtbot):
    """A fresh Reporter, with the app's hooks installed only for this test."""
    applog.setup("t")
    monkeypatch.setattr(errors, "_reporter", None)
    with monkeypatch.context() as m:
        m.setattr(sys, "excepthook", sys.excepthook)
        m.setattr(threading, "excepthook", threading.excepthook)
        r = errors.install()
        yield r
        if r.dialog is not None:
            r.dialog.close()


def _tb(n: int = 7) -> str:
    return TB.format(home=Path.home()).replace("line 7", f"line {n}")


def test_dialog_says_it_plainly_and_copies_redacted_details(qtbot):
    rep = applog.report(_tb(), "scanning for duplicates", "1.2.3")
    dlg = errors.ErrorDialog(rep)
    qtbot.addWidget(dlg)
    dlg.show()
    assert "while scanning for duplicates" in dlg.message.text()
    assert dlg.summary.text().startswith("OSError: [Errno 5]") and "~/Pictures/a.jpg" in dlg.summary.text()
    assert not dlg.details.isVisible()
    dlg.toggle.click()
    assert dlg.details.isVisible() and dlg.toggle.text() == "Hide details"
    dlg.copy.click()
    copied = QGuiApplication.clipboard().text()
    assert "mediasweep 1.2.3" in copied and "~/x/core/scanner.py" in copied
    assert str(Path.home()) + "/" not in copied
    assert not unnamed(dlg)


def test_one_dialog_at_a_time_and_no_repeats(reporter, qtbot):
    reporter.failed(_tb(7), "renaming")
    first = reporter.dialog
    assert first is not None and first.isVisible()
    reporter.failed(_tb(7), "renaming")         # the very same problem: logged, not shown again
    assert len(first.reports) == 1 and not first.more.isVisible()
    reporter.failed(_tb(9), "renaming")         # a different one joins the open dialog
    assert reporter.dialog is first and len(first.reports) == 2
    assert "1 more problem since" in first.more.text()
    assert applog.log_path().read_text().count("Unexpected error while renaming") == 3


@pytest.mark.qt_no_exception_capture
def test_errors_in_slots_and_threads_reach_the_dialog(reporter, qtbot):
    def slot():
        raise ValueError("from a slot")

    QTimer.singleShot(0, slot)
    qtbot.waitUntil(lambda: reporter.dialog is not None)
    assert reporter.dialog.summary.text() == "ValueError: from a slot"
    t = threading.Thread(target=lambda: {}["missing"], name="thumbs")
    t.start()
    t.join()
    qtbot.waitUntil(lambda: len(reporter.dialog.reports) == 2)   # delivered on the UI thread
    assert reporter.dialog.reports[1].where == "running thumbs"
    assert "ValueError: from a slot" in applog.log_path().read_text()


def test_job_failure_shows_dialog_and_menu_opens_log_folder(reporter, qtbot, monkeypatch):
    w = MainWindow()
    qtbot.addWidget(w)
    reporter.window = w
    w.renamer._failed(_tb(), "review")
    assert reporter.dialog is not None and reporter.dialog.parent() is w.renamer
    assert "while renaming" in reporter.dialog.message.text()
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    action = next(a for a in w.sidebar.menu_btn.menu().actions() if a.text() == "Open error log folder")
    action.trigger()
    assert opened == [str(applog.log_dir())] and applog.log_dir().is_dir()


def test_failed_crash_recovery_is_shown_once(reporter, qtbot, monkeypatch):
    from mediasweep.ui import main_window as mw

    w = MainWindow()
    qtbot.addWidget(w)
    reporter.window = w

    def broken(history, drives, trasher=None):
        raise RuntimeError("history.db is locked")

    with monkeypatch.context() as m:
        m.setattr(mw, "recover_interrupted", broken)
        w._on_drives_changed([])
        assert reporter.dialog is not None
        assert "while checking a change that was interrupted last time" in reporter.dialog.message.text()
        assert reporter.dialog.summary.text() == "RuntimeError: history.db is locked"
        w._on_drives_changed([])                       # every drive plug-in retries: still one dialog, one report
        assert len(reporter.dialog.reports) == 1
    assert applog.log_path().read_text().count("history.db is locked") >= 2   # but each try is in the log


def test_thumbnail_errors_are_logged_once(qtbot, monkeypatch, tmp_path):
    from mediasweep.core.media import thumbs
    from mediasweep.ui import thumb_loader

    applog.setup()
    applog._warned.discard("thumb:ZeroDivisionError")
    with monkeypatch.context() as m:
        m.setattr(thumbs, "make", lambda p: 1 / 0)
        sig = thumb_loader._Signals()
        got = []
        sig.done.connect(lambda p, out: got.append(out))
        for name in ("a.mp4", "b.mp4"):
            thumb_loader._Job(str(tmp_path / name), sig).run()
    assert got == [None, None]
    log = applog.log_path().read_text()
    assert log.count("Couldn't make a thumbnail") == 1 and "ZeroDivisionError" in log
