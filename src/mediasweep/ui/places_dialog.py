"""One-time download of the offline place-name data (GeoNames, ABS suburbs), with what is sent."""

from __future__ import annotations


from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox, QLabel, QProgressBar, QVBoxLayout

from ..core.eta import Eta
from .progress import show as show_progress
from ..core.photos import places as pl
from ..core.scanner import ScanControl
from .workers import PlacesDownloadJob
from ..core import applog
from . import theme


class PlacesDialog(QDialog):
    """One-time download of place-name data, with a clear note on what is sent."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Download place names")
        self.control: ScanControl | None = None
        text = QLabel(
            "Event folders are named after the suburb or town where the photos were taken. "
            "Place names are looked up <b>on this computer</b>: your photos' locations are never sent anywhere.<br><br>"
            "This needs a one-time download of two public data files (nothing about you or your photos is sent, "
            "it's an ordinary file download):")
        text.setWordWrap(True)
        self.au = QCheckBox(f"Australian suburbs and localities (ABS, about {pl.ABS_SAL_MB} MB)")
        self.au.setChecked(True)
        self.world = QCheckBox(f"Towns worldwide (GeoNames, about {pl.GEONAMES_MB} MB)")
        self.world.setChecked(True)
        credit = QLabel(pl.ATTRIBUTION)
        credit.setWordWrap(True)
        theme.set_role(credit, "small")
        self.eta = Eta()
        self.bar = QProgressBar()
        self.bar.setVisible(False)
        self.status = QLabel()
        self.buttons = QDialogButtonBox()
        self.go = self.buttons.addButton("Download", QDialogButtonBox.AcceptRole)
        self.cancel = self.buttons.addButton(QDialogButtonBox.Cancel)
        self.go.clicked.connect(self.start)
        self.cancel.clicked.connect(self._cancel)
        lay = QVBoxLayout(self)
        for w in (text, self.au, self.world, credit, self.bar, self.status, self.buttons):
            lay.addWidget(w)
        self.resize(560, 300)

    def start(self) -> None:
        if not (self.au.isChecked() or self.world.isChecked()):
            return
        self.control = ScanControl()
        job = PlacesDownloadJob(self.au.isChecked(), self.world.isChecked(), self.control)
        job.signals.progress.connect(self._progress)
        job.signals.finished.connect(self._done)
        job.signals.cancelled.connect(lambda: self.status.setText("Stopped. Nothing was changed."))
        job.signals.failed.connect(self._failed)
        self._job = job
        self.go.setEnabled(False)
        self.au.setEnabled(False)
        self.world.setEnabled(False)
        self.bar.setVisible(True)
        QThreadPool.globalInstance().start(job)

    def _progress(self, phase: str, done: int, total: int) -> None:
        left = show_progress(self.bar, self.eta, phase, done, total)
        if total:
            self.status.setText(f"{phase}: {done / 1e6:.1f} of {total / 1e6:.1f} MB{left}")
        else:
            self.status.setText(f"{phase}: {done:,}")

    def _done(self, result: dict) -> None:
        self.status.setText("Done: " + ", ".join(f"{n:,} {k}" for k, n in result.items()))
        self.accept()

    def _failed(self, tb: str) -> None:
        """Usually no internet: say it here and keep the details in the error log, no extra window."""
        self.go.setEnabled(True)
        self.status.setText("Download failed: " + applog.report(tb, "downloading place names").summary)

    def _cancel(self) -> None:
        if self.control and self.go.isEnabled() is False:
            self.control.cancel()
        self.reject()
