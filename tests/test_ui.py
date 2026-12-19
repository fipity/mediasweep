"""Smoke tests for the window (run offscreen)."""

import os

import pytest
from conftest import make_drive, present, write
from PySide6.QtCore import Qt

from mediasweep.core.dupes.exact import find_exact_duplicates
from mediasweep.core.scanner import ScanControl, scan
from mediasweep.ui.dupes_view import ROLE_FILE, ExactDupesView
from mediasweep.ui.main_window import MainWindow
from mediasweep.ui.workers import DuplicateScanJob

pytestmark = pytest.mark.ui
DATA = os.urandom(5000)


def dup_result(tmp_path):
    a = make_drive(tmp_path / "laptop", "LAPTOP", label="Laptop")
    b = make_drive(tmp_path / "usb", "USB-1", label="STICK", removable=True)
    write(tmp_path / "laptop" / "a.bin", DATA, mtime=1_000_000)
    write(tmp_path / "laptop" / "sub" / "a.bin", DATA, mtime=2_000_000)
    write(tmp_path / "usb" / "a.bin", DATA, mtime=3_000_000)
    res = scan([str(tmp_path / "laptop"), str(tmp_path / "usb")], [a, b], drive_present=present)
    return [a, b], find_exact_duplicates(res.entries, [a, b], drive_present=present)


def file_items(view):
    g = view.tree.topLevelItem(0)
    return [g.child(i) for i in range(g.childCount())]


def test_main_window_builds(qtbot):
    w = MainWindow()
    qtbot.addWidget(w)
    assert list(w.pages) == ["home", "duplicates", "movies", "photos", "files", "empty", "space", "history", "settings"]
    assert not w.exact.trash_btn.isEnabled()  # trashing is Phase 2


def test_view_blocks_ticking_every_copy(qtbot, tmp_path):
    drives, result = dup_result(tmp_path)
    v = ExactDupesView()
    qtbot.addWidget(v)
    v.set_drives(drives)
    v.set_result(result)
    items = file_items(v)
    assert len(items) == 3
    for it in items:
        it.setCheckState(0, Qt.Checked)
    assert len(v.selected) == 2  # the third tick was refused
    assert sum(it.checkState(0) == Qt.Checked for it in file_items(v)) == 2
    assert "must stay" in v.notice.text()


def test_view_rule_and_unplug(qtbot, tmp_path):
    drives, result = dup_result(tmp_path)
    v = ExactDupesView()
    qtbot.addWidget(v)
    v.set_drives(drives)
    v.set_result(result)
    v.rule.setCurrentIndex(v.rule.findData("newest"))
    v.apply_rule()
    kept = [it.data(0, ROLE_FILE) for it in file_items(v) if it.checkState(0) == Qt.Unchecked]
    assert [k.entry.drive_uuid for k in kept] == ["USB-1"]
    # The USB is pulled: its copy becomes stale and unselectable.
    v.mark_stale({"USB-1"})
    usb_item = next(it for it in file_items(v) if it.data(0, ROLE_FILE).entry.drive_uuid == "USB-1")
    assert not (usb_item.flags() & Qt.ItemIsUserCheckable)
    # Re-running the rule now keeps a laptop copy instead.
    v.apply_rule()
    assert len(v.selected) == 1


def test_background_job_reports_results(qtbot, tmp_path):
    drives, _ = dup_result(tmp_path)
    job = DuplicateScanJob([d.mountpoint for d in drives], drives, [], 1, ScanControl())
    job.setAutoDelete(False)
    with qtbot.waitSignal(job.signals.finished, timeout=10000) as sig:
        job.run()
    scan_res, dup_res = sig.args
    assert len(scan_res.entries) == 3
    assert len(dup_res.groups) == 1 and len(dup_res.groups[0].files) == 3


def test_trash_button_follows_selection_and_trashed_files_disappear(qtbot, tmp_path):
    drives, result = dup_result(tmp_path)
    v = ExactDupesView()
    qtbot.addWidget(v)
    v.set_drives(drives)
    v.set_result(result)
    assert not v.trash_btn.isEnabled()
    v.apply_rule()
    assert v.trash_btn.isEnabled()
    gone = set(list(v.selected)[:1])
    v.remove_paths(gone)
    assert len(v.result.groups[0].files) == 2 and not (v.selected & gone)
    v.remove_paths({f.path for f in v.result.groups[0].files[:1]})
    assert v.result.groups == [] and not v.trash_btn.isEnabled()


def test_confirm_dialog_and_trash_job_and_history_restore(qtbot, tmp_path, monkeypatch):
    from mediasweep.core.dupes.rules import apply_rule
    from mediasweep.core.dupes.trash_runner import plan_trash
    from mediasweep.core.history import History
    from mediasweep.core.trash import Trasher
    from mediasweep.ui.history_view import HistoryView
    from PySide6.QtWidgets import QTableWidget
    from mediasweep.ui.trash_dialog import ConfirmTrashDialog
    from mediasweep.ui.workers import TrashJob
    from conftest import fake_topdirs

    drives, result = dup_result(tmp_path)
    sel = apply_rule(result.groups, "oldest")
    plan = plan_trash(result.groups, sel, drives,
                      trasher=Trasher(topdir_of=fake_topdirs(tmp_path / "laptop", tmp_path / "usb")))
    dlg = ConfirmTrashDialog(plan)
    qtbot.addWidget(dlg)
    assert dlg.ok.text() == "Move 2 to Trash"

    job = TrashJob(plan, sel, drives, set(), ScanControl())
    job.setAutoDelete(False)
    with qtbot.waitSignal(job.signals.finished, timeout=10000) as sig:
        job.run()
    report = sig.args[0]
    assert report.trashed == 2, report.skipped
    assert (tmp_path / "laptop" / "a.bin").exists()  # oldest copy kept
    assert "→" in dlg.findChild(QTableWidget).item(0, 3).text()        # free now -> once emptied

    from PySide6.QtGui import QDesktopServices
    from mediasweep.ui.trash_dialog import TrashDoneDialog
    done = TrashDoneDialog(report)
    qtbot.addWidget(done)
    t = done.table
    assert t.rowCount() == len(report.space) >= 1
    assert "1 file" in t.item(0, 1).text() and t.item(0, 4).text() not in ("", "—")
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)
    done.open_trash.click()
    assert opened == ["trash:///"]

    hv = HistoryView(History())
    qtbot.addWidget(hv)
    hv.set_drives(drives)
    assert hv.batches.topLevelItemCount() == 1
    assert hv.ops.topLevelItemCount() == 2
    hv._restore(selected_only=False)
    assert (tmp_path / "laptop" / "sub" / "a.bin").exists() and (tmp_path / "usb" / "a.bin").exists()
    assert hv.batches.topLevelItem(0).text(4) == "restored"


def test_preview_table_ticks_problems_and_apply(qtbot, tmp_path):
    from mediasweep.core.plan import Plan, make_move, validate
    from mediasweep.ui.preview_table import PreviewTable

    d = make_drive(tmp_path / "disk", "D1")
    a = write(tmp_path / "disk" / "a.txt", "a")
    b = write(tmp_path / "disk" / "b.txt", "b")
    write(tmp_path / "disk" / "taken.txt", "t")
    plan = validate(Plan("rename", "t", [
        make_move(str(a), str(tmp_path / "disk" / "A1.txt"), [d]),
        make_move(str(b), str(tmp_path / "disk" / "taken.txt"), [d]),
    ]))
    t = PreviewTable(plan)
    qtbot.addWidget(t)
    m = t.model
    assert m.flags(m.index(1, 0)) & Qt.ItemIsUserCheckable == Qt.NoItemFlags  # problem rows can't be ticked
    assert "1</b> of 2" in t.summary.text() and t.apply_btn.isEnabled()
    m.setData(m.index(0, 0), Qt.Unchecked.value, Qt.CheckStateRole)
    assert not t.apply_btn.isEnabled()
    t.model.set_all(True)
    with qtbot.waitSignal(t.apply_requested) as sig:
        t.apply_btn.click()
    assert sig.args[0] is plan
    t.show_combo.setCurrentIndex(t.show_combo.findData("problems"))
    assert t.proxy.rowCount() == 1


def test_move_view_previews_and_applies(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from mediasweep.ui.files_view import MoveView

    d = make_drive(tmp_path / "disk", "D1")
    write(tmp_path / "disk" / "in" / "a.txt", "a")
    v = MoveView(lambda: [d])
    qtbot.addWidget(v)
    stages = []
    v.stage.connect(stages.append)
    v.src.set_path(str(tmp_path / "disk" / "in"))
    v.dst.set_path(str(tmp_path / "disk" / "out"))
    assert "Same drive" in v.how.text()
    v.find()
    qtbot.waitUntil(lambda: v.preview.model is not None, timeout=5000)
    assert stages == ["scan", "review"] and len(v.preview.model.plan.moves) == 1
    assert len(v.before_after.after.files) == 1
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    v.preview.apply_btn.click()
    qtbot.waitUntil(lambda: v.last_report is not None, timeout=5000)
    assert (tmp_path / "disk" / "out" / "a.txt").read_text() == "a"
    assert stages[-2:] == ["apply", "done"] and "Moved 1 file" in v.last_message


def test_move_view_refuses_bad_folders(qtbot, tmp_path):
    from mediasweep.ui.files_view import MoveView

    d = make_drive(tmp_path / "disk", "D1")
    (tmp_path / "disk" / "a" / "b").mkdir(parents=True)
    v = MoveView(lambda: [d])
    qtbot.addWidget(v)
    said = []
    v.said.connect(said.append)
    v.find()
    assert "Choose a folder" in said[-1]
    v.src.set_path(str(tmp_path / "disk" / "a" / "b"))
    v.dst.set_path(str(tmp_path / "disk" / "a"))
    v.find()
    assert "holds the one you're moving from" in said[-1]
    v.swap()
    assert v.src.path.endswith(os.sep + "a") and v.dst.path.endswith("b")
    v.find()                                   # an empty folder: back to Choose with a note
    qtbot.waitUntil(lambda: "no files" in said[-1], timeout=5000)


def test_signals_carry_sizes_over_2_gib(qtbot):
    """Qt's int is 32-bit; byte counts must survive values like 13 GB."""
    from mediasweep.ui.dupes_view import ExactDupesView
    from mediasweep.ui.workers import ScanSignals

    sig = ScanSignals()
    got = []
    sig.progress.connect(lambda *a: got.append(a))
    sig.progress.emit("Comparing contents", 5_000_000_000, 13_435_856_856, "x", 9_000_000_000, 13_435_856_856)
    assert got == [("Comparing contents", 5_000_000_000, 13_435_856_856, "x", 9_000_000_000, 13_435_856_856)]

    view = ExactDupesView()
    qtbot.addWidget(view)
    seen = []
    view.selection_changed.connect(lambda n, b: seen.append((n, b)))
    view.selection_changed.emit(3, 9_000_000_000)
    assert seen == [(3, 9_000_000_000)]
