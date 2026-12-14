"""Tools > Move files to a folder…: pick a source and a target, preview, apply."""

from __future__ import annotations

import os

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QGridLayout, QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton,
    QVBoxLayout,
)

from ..core.drives import Drive
from ..core.movetool import build_move_plan
from ..core.plan import Plan, UnknownDrive
from ..core.scanner import ScanControl
from ..core.eta import Eta
from .progress import show as show_progress
from .preview_table import PreviewTable
from .workers import ApplyJob
from . import theme


class MoveFilesDialog(QDialog):
    def __init__(self, drives: list[Drive], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Move files to a folder")
        self.resize(1200, 700)
        self.drives = drives
        self.control: ScanControl | None = None
        self.applied_batch: int | None = None

        self.src = QLineEdit()
        self.dst = QLineEdit()
        b1, b2 = QPushButton("Choose…"), QPushButton("Choose…")
        b1.clicked.connect(lambda: self._pick(self.src, "Folder to move files from"))
        b2.clicked.connect(lambda: self._pick(self.dst, "Folder to move files into"))
        self.subfolders = QCheckBox("Include subfolders")
        self.subfolders.setChecked(True)
        self.keep = QCheckBox("Keep the subfolder structure")
        self.keep.setChecked(True)
        preview_btn = QPushButton("Preview")
        preview_btn.clicked.connect(self.build)

        grid = QGridLayout()
        grid.addWidget(QLabel("Move files from:"), 0, 0)
        grid.addWidget(self.src, 0, 1)
        grid.addWidget(b1, 0, 2)
        grid.addWidget(QLabel("Into:"), 1, 0)
        grid.addWidget(self.dst, 1, 1)
        grid.addWidget(b2, 1, 2)
        grid.addWidget(self.subfolders, 2, 1)
        grid.addWidget(self.keep, 3, 1)
        grid.addWidget(preview_btn, 3, 2)

        info = QLabel("Same drive: files are simply moved. Different drive: each file is copied, the copy is "
                      "checked byte-for-byte, and only then is the original moved to its drive's Trash. "
                      "Names are adjusted to suit the target drive (e.g. no ':' or '?' on FAT/exFAT/NTFS).")
        info.setWordWrap(True)
        theme.set_role(info, "muted")

        self.preview = PreviewTable(apply_label="Apply")
        self.preview.apply_requested.connect(self.apply)
        self.eta = Eta()
        self.bar = QProgressBar()
        self.bar.setVisible(False)
        self.status = QLabel()
        self.cancel_btn = QPushButton("Stop")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(lambda: self.control and self.control.cancel())

        lay = QVBoxLayout(self)
        lay.addLayout(grid)
        lay.addWidget(info)
        lay.addWidget(self.preview, 1)
        lay.addWidget(self.bar)
        lay.addWidget(self.status)
        lay.addWidget(self.cancel_btn)

    def _pick(self, edit: QLineEdit, title: str) -> None:
        path = QFileDialog.getExistingDirectory(self, title, edit.text() or os.path.expanduser("~"))
        if path:
            edit.setText(path)

    def build(self) -> None:
        src, dst = self.src.text().strip(), self.dst.text().strip()
        if not (os.path.isdir(src) and dst):
            self.status.setText("Choose a folder to move from and a folder to move into.")
            return
        if os.path.abspath(src) == os.path.abspath(dst):
            self.status.setText("Those are the same folder.")
            return
        try:
            plan = build_move_plan(src, dst, self.drives, self.subfolders.isChecked(), self.keep.isChecked())
        except UnknownDrive as exc:
            self.status.setText(str(exc))
            return
        self.preview.set_plan(plan)
        self.status.setText(f"{len(plan.moves)} files found. Check the preview, then Apply.")

    def apply(self, plan: Plan) -> None:
        n = len(plan.active())
        if QMessageBox.question(self, "Apply", f"Move {n} file{'s' if n != 1 else ''} now?") != QMessageBox.Yes:
            return
        self.control = ScanControl()
        job = ApplyJob(plan, self.control)
        job.signals.progress.connect(self._progress)
        job.signals.finished.connect(self._done)
        job.signals.failed.connect(lambda tb: QMessageBox.warning(self, "Unexpected error", tb[-3000:]))
        self._job = job
        self.bar.setRange(0, max(n, 1))
        self.bar.setVisible(True)
        self.cancel_btn.setVisible(True)
        self.preview.apply_btn.setEnabled(False)
        QThreadPool.globalInstance().start(job)

    def _progress(self, i: int, n: int, path: str) -> None:
        left = show_progress(self.bar, self.eta, "move", i, n)
        self.status.setText(f"{i + 1} of {n}{left}: {path}")

    def _done(self, report) -> None:
        self.bar.setVisible(False)
        self.cancel_btn.setVisible(False)
        self.applied_batch = report.batch_id
        msg = f"Moved {report.done} file{'s' if report.done != 1 else ''}."
        if report.cancelled:
            msg = "Stopped. " + msg
        if report.failed or report.notes:
            details = "\n".join(f"• {os.path.basename(p)}: {why}" for p, why in (report.failed + report.notes)[:20])
            QMessageBox.information(self, "Some files need a look", f"{msg}\n\n{details}\n\nLog: {report.log_path}")
        self.status.setText(msg + " Undo it from the History tab if you change your mind.")
        self.build()  # refresh the preview to show what's left
