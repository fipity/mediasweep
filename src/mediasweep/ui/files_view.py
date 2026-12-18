"""Files: move everything in one folder into another, as a step-by-step page (Choose → Look → Review → Move → Done).

The plan comes from core.movetool.build_move_plan and goes through the journaled executor like every other tool;
this module only arranges the steps. Same signals as the Movies & Photos views (stage/progressed/said), so the main
window drives its ToolWizard the same way."""

from __future__ import annotations

import os
import shutil
import traceback

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QFileDialog, QHBoxLayout, QMessageBox, QStackedWidget, QVBoxLayout, QWidget,
)

from ..core.drives import drive_for_path
from ..core.fsnames import family
from ..core.movetool import build_move_plan
from ..core.plan import Plan, UnknownDrive
from ..core.scanner import ScanControl
from . import errors, theme, widgets
from .fmt import human_size
from .plan_views import BeforeAfter
from .preview_table import PreviewTable
from .workers import ApplyJob

HINT = ("Looking only reads the folder. You'll see every file's new place first, and nothing moves until you say so. "
        "Moves can be undone from History.")


def _existing(path: str) -> str:
    while path and not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


class FolderPicker(QWidget):
    """A folder with the drive it's on and its free space, plus Choose…."""

    changed = Signal(str)

    def __init__(self, title: str, icon_name: str, dialog_title: str, drives, parent=None):
        super().__init__(parent)
        self.drives, self.dialog_title = drives, dialog_title
        self.path = ""
        self.title = widgets.label(title, "heading")
        self.where = widgets.label("No folder chosen yet", "muted")
        self.where.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.drive = widgets.label("", "small")
        self.drive.setVisible(False)
        self.btn = widgets.button("Choose…", "", "folder-open")
        self.btn.setAccessibleName(f"Choose: {title}")
        self.btn.clicked.connect(self.choose)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self.title)
        text.addWidget(self.where)
        text.addWidget(self.drive)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(theme.SPACE["m"])
        lay.addWidget(widgets.IconLabel(icon_name, "accent", 26), 0, Qt.AlignTop)
        lay.addLayout(text, 1)
        lay.addWidget(self.btn, 0, Qt.AlignTop)

    def choose(self) -> None:
        path = QFileDialog.getExistingDirectory(self, self.dialog_title, self.path or os.path.expanduser("~"))
        if path:
            self.set_path(path)

    def set_path(self, path: str) -> None:
        self.path = os.path.abspath(path) if path else ""
        home = os.path.expanduser("~")
        shown = ("~" + self.path[len(home):]) if self.path.startswith(home + os.sep) or self.path == home else self.path
        self.where.setText(shown or "No folder chosen yet")
        theme.set_role(self.where, "" if self.path else "muted")
        d = drive_for_path(self.path, self.drives()) if self.path else None
        if d is not None:
            try:
                free = f" · {human_size(shutil.disk_usage(_existing(self.path)).free)} free"
            except OSError:
                free = ""
            fs = f" · {d.fstype}" if d.fstype else ""
            self.drive.setText(f"On {d.display_name}{fs}{free}")
        self.drive.setVisible(d is not None)
        self.changed.emit(self.path)


class _BuildSignals(QObject):
    finished = Signal(object, int)   # Plan, token
    failed = Signal(str, int)


class _BuildJob(QRunnable):
    """build_move_plan only reads (walks the folder, checks names and space), but a big folder takes a while."""

    def __init__(self, token: int, *args):
        super().__init__()
        self.setAutoDelete(True)
        self.token, self.args = token, args
        self.signals = _BuildSignals()

    def run(self) -> None:
        try:
            self.signals.finished.emit(build_move_plan(*self.args), self.token)
        except UnknownDrive as exc:
            self.signals.failed.emit(str(exc), self.token)
        except Exception:
            self.signals.failed.emit(traceback.format_exc(), self.token)


class MoveView(QWidget):
    """The Review step (Before & after | All files); .where, .options and .find_btn go on the Choose step."""

    stage = Signal(str)
    progressed = Signal(str, int, int, str)
    said = Signal(str)
    applied = Signal()

    def __init__(self, drives, parent=None):
        super().__init__(parent)
        self.drives = drives            # callable -> current list of Drive
        self.control: ScanControl | None = None
        self.last_report = None
        self.last_message = ""
        self._token = 0
        self._busy = False

        # Choose step: from, into, options
        self.src = FolderPicker("Move the files in", "folder", "Folder to move files from", drives)
        self.dst = FolderPicker("Into", "folder-input", "Folder to move files into", drives)
        self.swap_btn = widgets.tool_button("arrow-up-down", "Swap the two folders")
        self.swap_btn.clicked.connect(self.swap)
        self.how = widgets.label("", "muted", wrap=True)
        self.how.setTextFormat(Qt.RichText)
        self.where = QWidget()
        wl = QVBoxLayout(self.where)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(theme.SPACE["l"])
        wl.addWidget(widgets.label("What to move", "heading"))
        wl.addWidget(self.src)
        mid = QHBoxLayout()
        mid.addSpacing(4)
        mid.addWidget(widgets.IconLabel("arrow-down", "muted", 18))
        mid.addStretch(1)
        mid.addWidget(self.swap_btn)
        wl.addLayout(mid)
        wl.addWidget(self.dst)
        wl.addWidget(self.how)
        wl.addStretch(1)
        for p in (self.src, self.dst):
            p.changed.connect(self._explain)

        self.subfolders = QCheckBox("Include subfolders")
        self.subfolders.setChecked(True)
        self.keep = QCheckBox("Keep the subfolder structure")
        self.keep.setChecked(True)
        self.keep.setToolTip("Off: every file goes straight into the target folder; clashing names get a number.")
        self.subfolders.toggled.connect(self.keep.setEnabled)
        self.options = QWidget()
        ol = QVBoxLayout(self.options)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.addWidget(self.subfolders)
        ol.addWidget(self.keep)
        ol.addWidget(widgets.label("Names are adjusted to suit the target drive (for example no ':' or '?' on "
                                   "FAT, exFAT or NTFS). Existing files are never overwritten.", "muted", wrap=True))
        self.find_btn = widgets.button("Show what will move", "big", "eye")
        self.find_btn.clicked.connect(self.find)

        # Review step
        self.status = widgets.label("", "", wrap=True)
        self.preview = PreviewTable(apply_label="Move")
        self.preview.apply_requested.connect(self.apply)
        self.before_after = BeforeAfter()
        self.views = QStackedWidget()
        self.views.addWidget(self.before_after)
        self.views.addWidget(self.preview)
        self.switch = widgets.Segmented([("tree", "Before && after", "folder-tree"), ("files", "All files", "list")])
        self.switch.changed.connect(self.show_view)
        self._tree_dirty = True
        tools = QHBoxLayout()
        tools.addWidget(self.switch)
        tools.addStretch(1)
        self.summary = widgets.label("", "")
        self.summary.setTextFormat(Qt.RichText)
        bottom = QHBoxLayout()
        bottom.addWidget(widgets.label("Nothing moves until you click Move. Undo any time from History.", "muted",
                                       wrap=True), 1)
        bottom.addWidget(self.summary)
        bottom.addWidget(self.preview.apply_btn)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.status)
        lay.addLayout(tools)
        lay.addWidget(self.views, 1)
        lay.addLayout(bottom)
        self._explain()

    # --- choose --------------------------------------------------------------------------------------------

    def swap(self) -> None:
        a, b = self.src.path, self.dst.path
        self.src.set_path(b)
        self.dst.set_path(a)

    def _explain(self, *_) -> None:
        a, b = self.src.path, self.dst.path
        if not (a and b):
            text = "Choose both folders. Then you'll see where every file goes before anything moves."
        else:
            da = drive_for_path(a, self.drives())
            db = drive_for_path(b, self.drives())
            if da is not None and db is not None and da.uuid == db.uuid:
                text = ("<b>Same drive:</b> each file is simply moved, which is instant and needs no extra space.")
            else:
                text = ("<b>Another drive:</b> each file is copied, the copy is checked byte for byte, and only then "
                        "does the original go to its drive's Trash.")
                if db is not None and family(db.fstype) == "vfat":
                    text += " FAT32 can't hold files over 4 GB: those will be left where they are."
        self.how.setText(text)

    def problem(self) -> str:
        a, b = self.src.path, self.dst.path
        if not a or not b:
            return "Choose a folder to move from and a folder to move into."
        if not os.path.isdir(a):
            return "The folder to move from isn't there any more."
        if a == b:
            return "Those are the same folder."
        if a.startswith(b + os.sep):
            return "The target folder holds the one you're moving from: choose a folder outside it."
        return ""

    def find(self) -> None:
        if self._busy:
            return
        why = self.problem()
        if why:
            self.said.emit(why)
            return
        self.said.emit("")
        self._token += 1
        job = _BuildJob(self._token, self.src.path, self.dst.path, self.drives(), self.subfolders.isChecked(),
                        self.keep.isChecked())
        job.signals.finished.connect(self._found)
        job.signals.failed.connect(self._find_failed)
        self._job = job
        self._busy = True
        self.find_btn.setEnabled(False)
        self.stage.emit("scan")
        self.progressed.emit("Looking at the files", 0, 0, self.src.path)
        QThreadPool.globalInstance().start(job)

    def cancel(self) -> None:
        if self.control is not None:   # moving: stop after the current file
            self.control.cancel()
            return
        if self._busy:                 # looking: just forget the result
            self._token += 1
            self._busy = False
            self.find_btn.setEnabled(True)
            self.said.emit("Stopped. Nothing was moved.")
            self.stage.emit("choose")

    def _found(self, plan: Plan, token: int) -> None:
        if token != self._token:
            return
        self._busy = False
        self.find_btn.setEnabled(True)
        if not plan.moves:
            self.said.emit("There are no files in that folder" + (" or its subfolders." if self.subfolders.isChecked()
                                                                   else "."))
            self.stage.emit("choose")
            return
        self._set_plan(plan)
        ok = sum(1 for m in plan.moves if m.ok)
        size = sum(m.size for m in plan.moves if m.ok)
        msg = f"{len(plan.moves):,} file{'s' if len(plan.moves) != 1 else ''} found, {ok:,} ready to move " \
              f"({human_size(size)})."
        if ok < len(plan.moves):
            msg += f" {len(plan.moves) - ok:,} can't be moved: see All files for why."
        self.status.setText(msg)
        self.show_view("tree")
        self.stage.emit("review")

    def _find_failed(self, text: str, token: int) -> None:
        if token != self._token:
            return
        self._busy = False
        self.find_btn.setEnabled(True)
        if "\n" in text.strip():
            errors.show_failure(text, "looking at the files", self)
            text = "Something went wrong: " + text.strip().splitlines()[-1]
        self.said.emit(text)
        self.stage.emit("choose")

    # --- review --------------------------------------------------------------------------------------------

    def show_view(self, key: str) -> None:
        self.views.setCurrentWidget(self.before_after if key == "tree" else self.preview)
        if self.switch.value() != key:
            self.switch.set(key)
        if key == "tree" and self._tree_dirty:
            self.before_after.set_plan(self.preview.model.plan if self.preview.model else None)
            self._tree_dirty = False

    def _set_plan(self, plan: Plan | None) -> None:
        self.preview.set_plan(plan)
        if self.preview.model is not None:
            self.preview.model.modelReset.connect(self._ticks_changed)
            self.preview.model.dataChanged.connect(self._ticks_changed)
        self._tree_dirty = True
        self._ticks_changed()

    def _ticks_changed(self, *_) -> None:
        self.summary.setText(self.preview.summary.text() if self.preview.model else "")
        self._tree_dirty = True
        if self.views.currentWidget() is self.before_after:
            self.show_view("tree")

    # --- apply ---------------------------------------------------------------------------------------------

    def apply(self, plan: Plan) -> None:
        active = plan.active()
        n = len(active)
        if not n:
            return
        if QMessageBox.question(
                self, "Move files",
                f"Move {n:,} file{'s' if n != 1 else ''} ({human_size(sum(m.size for m in active))}) now?\n\n"
                f"From: {self.src.path}\nInto: {self.dst.path}\n\nYou can undo the whole batch from History.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.control = ScanControl()
        job = ApplyJob(plan, self.control)
        job.signals.progress.connect(lambda i, k, p: self.progressed.emit("Moving", i + 1, k, p))
        job.signals.finished.connect(self._applied)
        job.signals.failed.connect(self._apply_failed)
        self._job = job
        self.stage.emit("apply")
        QThreadPool.globalInstance().start(job)

    def _applied(self, report) -> None:
        self.control = None
        msg = f"Moved {report.done:,} file{'s' if report.done != 1 else ''}"
        if report.cancelled:
            msg = "Stopped part way. " + msg
        msg += ". Undo any time from History."
        problems = report.failed + report.notes
        if problems:
            msg += f" {len(report.failed):,} left alone: " + "; ".join(
                f"{os.path.basename(p)}: {why}" for p, why in problems[:5])
        self._set_plan(None)
        self.status.setText(msg)
        self.last_report, self.last_message = report, msg
        self.applied.emit()
        self.stage.emit("done")

    def _apply_failed(self, tb: str) -> None:
        self.control = None
        errors.show_failure(tb, "moving files", self)
        self.stage.emit("review")
