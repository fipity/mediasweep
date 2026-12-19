"""Empty folders page: the Review step (a list of top-most empty folders); .options and .find_btn go on Choose.

Looking only reads. Removing goes through the journaled executor: leftovers to the Trash, folders os.rmdir'd, all of
it in History with Undo.
"""

from __future__ import annotations

import os

from PySide6.QtCore import QThreadPool, Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QMessageBox, QVBoxLayout, QWidget

from ..core import fsops
from ..core.config import Config
from ..core.plan import Plan
from ..core.scanner import ScanControl
from . import errors, widgets
from .preview_table import PreviewTable
from .workers import ApplyJob, EmptyScanJob

HINT = ("Looking only reads your folders. You'll see every empty folder first, and nothing is removed until you say "
        "so. Anything removed can be put back from History.")


def plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


class EmptyFoldersView(QWidget):
    stage = Signal(str)                    # scan / review / apply / done / choose
    progressed = Signal(str, int, int, str)
    said = Signal(str)
    applied = Signal()

    def __init__(self, drives_panel, config: Config, parent=None):
        super().__init__(parent)
        self.drives_panel = drives_panel
        self.config = config
        self.control: ScanControl | None = None
        self.last_report = None
        self.last_message = ""
        self._token = 0
        # Choose step
        self.leftovers = QCheckBox("Count folders with only Windows or Mac leftovers as empty")
        self.leftovers.setToolTip("desktop.ini, Thumbs.db, .DS_Store and small ._ files. They go to the Trash with "
                                  "their folder, so they can be put back.")
        self.leftovers.setChecked(config.empty_folders_leftovers)
        self.options = QWidget()
        ol = QVBoxLayout(self.options)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.addWidget(self.leftovers)
        ol.addWidget(widgets.label(
            "Never touched: drive tops, the folders you chose, your home folders (Desktop, Downloads, …), libraries, "
            "hidden folders and code projects. Folders changed this week start unticked.", "muted", wrap=True))
        self.find_btn = widgets.button("Look for empty folders", "big", "folder-x")
        self.find_btn.clicked.connect(lambda: self.find())
        # Review step
        self.status = widgets.label("", "", wrap=True)
        self.preview = PreviewTable(apply_label="Remove", details=lambda m: m.info.get("details", ""))
        self.preview.apply_requested.connect(self.apply)
        bottom = QHBoxLayout()
        bottom.addStretch(1)            # the table's own line already says nothing changes until Remove
        bottom.addWidget(self.preview.apply_btn)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.status)
        lay.addWidget(self.preview, 1)
        lay.addLayout(bottom)

    # --- look ----------------------------------------------------------------------------------------------

    def find(self, roots: list[str] | None = None) -> None:
        roots = roots or self.drives_panel.selected_roots()
        if not roots:
            self.said.emit("Tick a drive or folder first.")
            return
        self.config.empty_folders_leftovers = self.leftovers.isChecked()
        self.config.save()
        self._token += 1
        token = self._token
        self._roots = roots
        self.control = ScanControl()
        job = EmptyScanJob(roots, self.drives_panel.drives, self.config, self.leftovers.isChecked(), self.control)
        job.signals.progress.connect(lambda *a: token == self._token and self.progressed.emit(*a))
        job.signals.finished.connect(lambda plan, gone: self._found(plan, gone, token))
        job.signals.cancelled.connect(lambda: self._stopped(token))
        job.signals.failed.connect(lambda tb: self._find_failed(tb, token))
        self._job = job
        self.stage.emit("scan")
        QThreadPool.globalInstance().start(job)

    def cancel(self) -> None:
        if self.control:
            self.control.cancel()

    def _found(self, plan: Plan, gone: list[str], token: int) -> None:
        if token != self._token:
            return
        self.control = None
        unplugged = ""
        if gone:
            one = len(gone) == 1
            unplugged = (f"{' and '.join(gone)} {'was' if one else 'were'} unplugged while looking, so nothing was "
                         f"found on {'it' if one else 'them'}. Plug {'it' if one else 'them'} in and look again.")
        if not plan.moves:
            self.preview.set_plan(None)
            self.said.emit(unplugged or "No empty folders found there. Nothing to do.")
            self.stage.emit("choose")
            return
        drives = {m.src_drive.uuid for m in plan.moves}
        self.preview.set_plan(plan)
        text = (f"{plural(len(plan.moves), 'empty folder')} on {plural(len(drives), 'drive')}. "
                "Untick any you want to keep.")
        locked = [m for m in plan.moves if fsops.READ_ONLY_FOLDER in m.problems]
        if locked:
            ntfs = next((m.src_drive.fstype for m in locked if "ntfs" in m.src_drive.fstype.lower()), "")
            text += (f" {plural(len(locked), 'folder')} {'is' if len(locked) == 1 else 'are'} in a read-only folder "
                     f"and will be left alone. {fsops.read_only_hint(ntfs or locked[0].src_drive.fstype)}")
        if unplugged:
            text += f" {unplugged}"
        self.status.setText(text)
        self.stage.emit("review")

    def _stopped(self, token: int) -> None:
        if token == self._token:
            self.control = None
            self.said.emit("Stopped. Nothing was changed.")
            self.stage.emit("choose")

    def _find_failed(self, tb: str, token: int) -> None:
        if token != self._token:
            return
        self.control = None
        errors.show_failure(tb, "looking for empty folders", self)
        self.stage.emit("choose")

    # --- remove --------------------------------------------------------------------------------------------

    def apply(self, plan: Plan) -> None:
        active = plan.active()
        if not active:
            return
        leftovers = sum(len(m.info.get("leftovers", [])) for m in active)
        text = f"Remove {plural(len(active), 'empty folder')}?"
        if leftovers:
            text += f"\n\nLeftover files ({leftovers:,}) go to the Trash."
        text += "\n\nYou can put everything back from History."
        if QMessageBox.question(self, "Remove empty folders", text, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        self.control = ScanControl()
        job = ApplyJob(plan, self.control)
        job.signals.progress.connect(lambda i, k, p: self.progressed.emit("Removing", i + 1, k, p))
        job.signals.finished.connect(self._applied)
        job.signals.failed.connect(self._apply_failed)
        self._job = job
        self.stage.emit("apply")
        QThreadPool.globalInstance().start(job)

    def _applied(self, report) -> None:
        self.control = None
        msg = f"Removed {plural(len(report.removed_dirs), 'folder')}"    # every folder, as History counts them
        if report.trashed:
            msg += f" ({plural(len(report.trashed), 'leftover file')} to the Trash)"
        if report.cancelled:
            msg = "Stopped part way. " + msg
        msg += ". Undo any time from History."
        if report.failed:
            msg += f" {len(report.failed):,} left alone: " + "; ".join(
                f"{os.path.basename(p)}: {why}" for p, why in report.failed[:5])
        self.preview.set_plan(None)
        self.status.setText(msg)
        self.last_report, self.last_message = report, msg
        self.applied.emit()
        self.stage.emit("done")

    def _apply_failed(self, tb: str) -> None:
        self.control = None
        errors.show_failure(tb, "removing empty folders", self)
        self.stage.emit("review")
