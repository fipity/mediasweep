"""Photos & Videos tab: find personal photos/videos, group them into events, preview, sort."""

from __future__ import annotations

import os
from collections import Counter

from PySide6.QtCore import QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QImageReader, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QProgressBar,
    QPushButton, QSlider, QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..core.config import Config
from ..core.drives import drive_for_path
from ..core.photos import places as pl
from ..core.photos import sorter
from ..core.photos.events import Home, split_events
from ..core.plan import FileMove, Plan
from ..core.scanner import ScanControl
from .preview_table import PreviewTable
from .workers import ApplyJob, PhotoScanJob, PlacesDownloadJob

_thumbs: dict[str, QPixmap | None] = {}
_QT_READABLE = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".tif", ".tiff", ".bmp"}


def thumbnail(m: FileMove) -> QPixmap | None:
    path = m.info.get("thumb")
    if not path or os.path.splitext(path)[1].lower() not in _QT_READABLE:
        return None
    if path not in _thumbs:
        r = QImageReader(path)
        r.setAutoTransform(True)
        size = r.size()
        if size.isValid() and size.height() > 0:
            r.setScaledSize(QSize(max(1, size.width() * 48 // size.height()), 48))
        img = r.read()
        _thumbs[path] = QPixmap.fromImage(img) if not img.isNull() else None
    return _thumbs[path]


def details(m: FileMove) -> str:
    return m.info.get("details", "")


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
        credit.setStyleSheet("color: #666")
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
        job.signals.failed.connect(lambda tb: (self.go.setEnabled(True),
                                               self.status.setText("Download failed: " + tb.strip().splitlines()[-1])))
        self._job = job
        self.go.setEnabled(False)
        self.au.setEnabled(False)
        self.world.setEnabled(False)
        self.bar.setVisible(True)
        QThreadPool.globalInstance().start(job)

    def _progress(self, phase: str, done: int, total: int) -> None:
        if total:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(1000 * done / total))
            self.status.setText(f"{phase}: {done / 1e6:.1f} of {total / 1e6:.1f} MB")
        else:
            self.bar.setRange(0, 0)
            self.status.setText(f"{phase}: {done:,}")

    def _done(self, result: dict) -> None:
        self.status.setText("Done: " + ", ".join(f"{n:,} {k}" for k, n in result.items()))
        self.accept()

    def _cancel(self) -> None:
        if self.control and self.go.isEnabled() is False:
            self.control.cancel()
        self.reject()


class PhotosView(QWidget):
    applied = Signal()

    def __init__(self, drives_panel, config: Config, open_settings, parent=None):
        super().__init__(parent)
        self.drives_panel = drives_panel
        self.config = config
        self.open_settings = open_settings
        self.control: ScanControl | None = None
        self.found = None
        self.places = pl.Places()

        intro = QLabel("Sorts photos and phone/camera videos from the ticked drives and folders into "
                       "<i>Year/YYYY-MM-DD Place/YYYY-MM-DD_HH-MM-SS.jpg</i>. An event ends after a time gap "
                       "or when you moved further than the distance below. RAW+JPEG, sidecars and Live Photos "
                       "stay together. Movies and TV files are left for the Movies & TV tab.")
        intro.setWordWrap(True)
        self.find_btn = QPushButton("Find photos && videos")
        self.find_btn.clicked.connect(self.find)
        self.lib_label = QLabel()
        choose = QPushButton("Sort into…")
        choose.clicked.connect(self.choose_library)
        self.places_btn = QPushButton("Download place names…")
        self.places_btn.clicked.connect(self.download_places)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(lambda: self.control and self.control.cancel())
        self.bar = QProgressBar()
        self.bar.setMaximumWidth(200)
        self.bar.setVisible(False)
        top = QHBoxLayout()
        for w in (self.find_btn, choose, self.lib_label, self.places_btn, self.stop_btn, self.bar):
            top.addWidget(w)
        top.addStretch(1)

        self.gap = QSlider(Qt.Horizontal)
        self.gap.setRange(1, 48)
        self.gap.setValue(int(round(config.event_gap_hours)))
        self.gap_label = QLabel()
        self.dist = QSlider(Qt.Horizontal)
        self.dist.setRange(1, 100)
        self.dist.setValue(int(round(config.event_distance_km)))
        self.dist_label = QLabel()
        for s in (self.gap, self.dist):
            s.setMaximumWidth(220)
            s.valueChanged.connect(self._sliders)
            s.sliderReleased.connect(self._save_sliders)
        self.home_label = QLabel()
        home_btn = QPushButton("Home area…")
        home_btn.clicked.connect(self.open_settings)
        sl = QHBoxLayout()
        sl.addWidget(QLabel("New event after a gap of"))
        sl.addWidget(self.gap)
        sl.addWidget(self.gap_label)
        sl.addSpacing(16)
        sl.addWidget(QLabel("or a move of more than"))
        sl.addWidget(self.dist)
        sl.addWidget(self.dist_label)
        sl.addSpacing(16)
        sl.addWidget(self.home_label)
        sl.addWidget(home_btn)
        sl.addStretch(1)

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.events = QTreeWidget()
        self.events.setHeaderLabels(["Event folder", "Files", "Days"])
        self.events.setRootIsDecorated(False)
        self.events.currentItemChanged.connect(self._event_selected)
        self.preview = PreviewTable(details=details, apply_label="Sort", thumbnail=thumbnail, row_height=52)
        self.preview.apply_requested.connect(self.apply)
        split = QSplitter()
        split.addWidget(self.events)
        split.addWidget(self.preview)
        split.setSizes([320, 1000])

        lay = QVBoxLayout(self)
        lay.addWidget(intro)
        lay.addLayout(top)
        lay.addLayout(sl)
        lay.addWidget(self.status)
        lay.addWidget(split, 1)
        self._sliders(save=False)
        self.refresh_settings()

    # --- settings-dependent labels -----------------------------------------------

    def library(self) -> str | None:
        d = next((d for d in self.drives_panel.drives if d.uuid == self.config.photo_library_drive), None)
        if d is None:
            return None
        return os.path.normpath(os.path.join(d.mountpoint, self.config.photo_library_rel))

    def refresh_settings(self) -> None:
        lib = self.library()
        if lib:
            self.lib_label.setText(f"<b>{lib.replace(os.path.expanduser('~'), '~', 1)}</b>")
        elif self.config.photo_library_drive:
            self.lib_label.setText("<span style='color:#c0392b'>library drive not connected</span>")
        else:
            self.lib_label.setText("<span style='color:#c0392b'>choose a library folder</span>")
        ready = self.places.sources()
        self.places_btn.setText("Update place names…" if ready else "Download place names…")
        h = self.config.home_area
        self.home_label.setText(f"Home: <b>{h.get('name') or 'set'}</b> ({h.get('radius_km', 10):g} km)"
                                if h else "Home area: not set")
        if self.found is not None:
            self.regroup()

    def choose_library(self) -> None:
        start = self.library() or os.path.expanduser("~/Pictures")
        path = QFileDialog.getExistingDirectory(self, "Sort photos & videos into", start)
        if not path:
            return
        d = drive_for_path(os.path.abspath(path), self.drives_panel.drives)
        if d is None:
            QMessageBox.warning(self, "Unknown drive", "That folder isn't on a drive mediasweep knows.")
            return
        rel = os.path.relpath(path, d.mountpoint)
        self.config.photo_library_drive, self.config.photo_library_rel = d.uuid, "" if rel == "." else rel
        self.config.save()
        self.refresh_settings()

    def download_places(self) -> None:
        if PlacesDialog(self).exec() == QDialog.Accepted:
            self.places.close()
            self.places = pl.Places()
            self.refresh_settings()

    # --- sliders ----------------------------------------------------------------------

    def _sliders(self, *_, save=False) -> None:
        self.gap_label.setText(f"{self.gap.value()} h")
        self.dist_label.setText(f"{self.dist.value()} km")
        if not self.gap.isSliderDown() and not self.dist.isSliderDown():
            self._save_sliders()

    def _save_sliders(self) -> None:
        changed = (self.config.event_gap_hours, self.config.event_distance_km) != (self.gap.value(), self.dist.value())
        self.config.event_gap_hours, self.config.event_distance_km = float(self.gap.value()), float(self.dist.value())
        if changed:
            self.config.save()
            if self.found is not None:
                self.regroup()

    # --- find, group, preview ------------------------------------------------------------

    def _busy(self, on: bool) -> None:
        self.find_btn.setEnabled(not on)
        self.stop_btn.setVisible(on)
        self.bar.setVisible(on)
        self.preview.apply_btn.setEnabled(not on and bool(self.preview.model and self.preview.model.plan.active()))

    def find(self) -> None:
        roots = self.drives_panel.selected_roots()
        if not roots:
            self.status.setText("Tick at least one drive or folder on the left first.")
            return
        self.control = ScanControl()
        job = PhotoScanJob(roots, self.drives_panel.drives, self.config, self.library(), self.control)
        job.signals.progress.connect(self._progress)
        job.signals.finished.connect(self._found)
        job.signals.cancelled.connect(lambda: (self._busy(False), self.status.setText("Stopped. Nothing changed.")))
        job.signals.failed.connect(lambda tb: (self._busy(False), QMessageBox.warning(self, "Error", tb[-3000:])))
        self._job = job
        self._busy(True)
        self.bar.setRange(0, 0)
        QThreadPool.globalInstance().start(job)

    def _progress(self, phase: str, done: int, total: int, path: str) -> None:
        if total:
            self.bar.setRange(0, total)
            self.bar.setValue(done)
        self.status.setText(f"{phase}: {done:,}{f' of {total:,}' if total else ''} {path}")

    def _found(self, found) -> None:
        self._busy(False)
        self.found = found
        self.regroup()

    def regroup(self) -> None:
        """Split into events with the current sliders and home area, and rebuild the preview."""
        found = self.found
        h = self.config.home_area
        home = Home(h["lat"], h["lon"], h.get("radius_km", 10)) if h.get("lat") is not None else None
        place_of = self.places.name_for if self.places.ready else None
        events = split_events(found.items, self.config.event_gap_hours, self.config.event_distance_km, home,
                              place_of)
        lib = self.library()
        self.events.clear()
        if not lib:
            self.preview.set_plan(None)
            self.status.setText(f"Found {len(found.items):,} photos/videos. Choose where to sort them into "
                                "(Sort into…) to see the preview.")
            return
        keep = {m.src: m.checked for m in self.preview.model.plan.moves} if self.preview.model else {}
        plan = sorter.build_sort_plan(events, lib, self.drives_panel.drives)
        for m in plan.moves:
            if m.src in keep and m.ok:
                m.checked = keep[m.src]
        self.preview.set_plan(plan)
        counts = Counter(m.group for m in plan.moves if m.info.get("role") == "main")
        days = {}
        for ev in events:
            rel = next((m.group for m in plan.moves if m.info.get("event") is ev), None)
            days[rel] = max(days.get(rel, 0), ev.days)
        everything = QTreeWidgetItem([f"All events ({len(counts)})", f"{sum(counts.values()):,}", ""])
        everything.setData(0, Qt.UserRole, None)
        self.events.addTopLevelItem(everything)
        for rel in sorted(counts):
            it = QTreeWidgetItem([rel, f"{counts[rel]:,}", str(days.get(rel, 1))])
            it.setData(0, Qt.UserRole, rel)
            self.events.addTopLevelItem(it)
        self.events.resizeColumnToContents(0)
        self.events.setCurrentItem(everything)
        self._summary(found, plan, events)

    def _summary(self, found, plan: Plan, events) -> None:
        mains = [m for m in plan.moves if m.info.get("role") == "main"]
        guessed = sum(1 for m in mains if m.info["item"].guessed)
        unsure = sum(1 for m in mains if m.info.get("unsure"))
        no_place = sum(1 for e in events if not e.place)
        folders = len({m.group for m in mains})
        msg = f"{len(mains):,} photos/videos in {folders:,} event folder{'s' if folders != 1 else ''}."
        if guessed:
            msg += f" {guessed:,} {'has a' if guessed == 1 else 'have a'} guessed date"
            msg += (f" ({unsure:,} only from the file's modified time: left unticked)." if unsure else
                    " (from the file name).")
        k = len(found.skipped_videos)
        if k:
            msg += f" {k:,} video{' looks' if k == 1 else 's look'} like movies/TV and {'was' if k == 1 else 'were'} left alone."
        if found.skipped_projects:
            msg += f" {found.skipped_projects:,} file{'s' if found.skipped_projects != 1 else ''} inside code projects skipped."
        if not found.exiftool:
            msg += (" <span style='color:#c0392b'>exiftool isn't installed, so camera dates and GPS can't be read: "
                    "sudo apt install libimage-exiftool-perl</span>")
        elif not self.places.ready and no_place:
            msg += " Download place names to name the event folders."
        self.status.setText(msg)

    def _event_selected(self, cur, _prev) -> None:
        self.preview.set_group(cur.data(0, Qt.UserRole) if cur else None)

    # --- apply -------------------------------------------------------------------------

    def apply(self, plan: Plan) -> None:
        sorter.prepare_apply(plan)
        active = plan.active()
        folders = Counter(os.path.dirname(m.src).replace(os.path.expanduser("~"), "~", 1) for m in active)
        lines = "\n".join(f"   {n:>5}  {f}" for f, n in folders.most_common(8))
        if len(folders) > 8:
            lines += f"\n   … and {len(folders) - 8} more folders"
        if QMessageBox.question(
                self, "Sort photos & videos",
                f"Sort {len(active):,} files into {self.library()}?\n\nFrom:\n{lines}\n\n"
                "Check these are your photo folders. You can undo the whole batch from History.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.control = ScanControl()
        job = ApplyJob(plan, self.control)
        job.signals.progress.connect(lambda i, n, p: self._progress("Sorting", i, n, p))
        job.signals.finished.connect(self._applied)
        job.signals.failed.connect(lambda tb: (self._busy(False), QMessageBox.warning(self, "Error", tb[-3000:])))
        self._job = job
        self._busy(True)
        QThreadPool.globalInstance().start(job)

    def _applied(self, report) -> None:
        self._busy(False)
        msg = f"Sorted {report.done:,} files. Undo any time from History."
        if report.failed:
            msg += f" {len(report.failed)} left alone: " + "; ".join(
                f"{p.split('/')[-1]}: {why}" for p, why in report.failed[:5])
        self.found = None
        self.events.clear()
        self.preview.set_plan(None)
        self.status.setText(msg)
        self.applied.emit()

    def closeEvent(self, event) -> None:
        self.places.close()
        super().closeEvent(event)
