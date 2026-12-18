"""Photos & Videos tab: find personal photos/videos, group them into events, preview, sort."""

from __future__ import annotations

import os
from collections import Counter

from PySide6.QtCore import Qt, QThreadPool, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QMessageBox,
    QPushButton, QSlider, QSplitter, QTabWidget, QTreeWidget, QVBoxLayout, QWidget,
)

from ..core.config import Config
from ..core import phones
from ..core.drives import drive_for_path
from ..core.photos import places as pl
from ..core.photos import sorter
from ..core.photos.events import EventEdits
from ..core.plan import Plan
from ..core.scanner import ScanControl
from .map_view import MapView
from .preview_table import PreviewTable
from .thumb_loader import loader
from .workers import ApplyJob, PhotoScanJob
from . import errors, theme, widgets
from .photo_common import PathLabel, details, thumbnail
from .photo_events import EventsMixin
from .places_dialog import PlacesDialog
from .photo_cards import EventCards, PhotoGrid
from .plan_views import BeforeAfter

class PhotosView(EventsMixin, QWidget):
    """Photos & Videos. Options and the Find / Import buttons sit on the wizard's Choose step (self.options,
    self.find_btn, self.phone_btn); the view itself is the Review step (sliders, events, files, map).
    Grouping and event edits are in photo_events; shared helpers in photo_common."""

    applied = Signal()
    stage = Signal(str)                               # scan / review / apply / done / choose
    progressed = Signal(str, object, object, str)     # phase, done, total, current path
    said = Signal(str)                                # a note for the Choose step

    def __init__(self, drives_panel, config: Config, open_settings, parent=None):
        super().__init__(parent)
        self.drives_panel = drives_panel
        self.config = config
        self.open_settings = open_settings
        self.control: ScanControl | None = None
        self.found = None
        self.edits = EventEdits()
        self._events: list = []
        self.places = pl.Places()
        self.phone: phones.Phone | None = None  # set while importing from a phone

        self.find_btn = widgets.button("Find photos && videos", "big", "scan-search")
        self.find_btn.setAccessibleName("Find photos & videos")
        self.find_btn.clicked.connect(lambda: self.find())
        self.phone_btn = widgets.button("Import from phone…", "", "smartphone")
        self.phone_btn.setToolTip("Copy new photos and videos off an Android phone connected by USB, sorted into "
                                  "events.\nThe phone itself is never changed.")
        self.phone_btn.clicked.connect(self.import_phone)
        self.lib_label = PathLabel()
        self.lib_label.setTextFormat(Qt.RichText)
        self.places_label = QLabel()
        self.places_label.setWordWrap(True)
        self.dest_label = PathLabel()
        self.dest_label.setTextFormat(Qt.RichText)
        choose = widgets.button("Change…", "", "folder-open")
        choose.setAccessibleName("Choose the folder to sort into")
        choose.clicked.connect(self.choose_library)
        choose2 = widgets.button("Change…", "flat")
        choose2.setAccessibleName("Choose the folder to sort into")
        choose2.clicked.connect(self.choose_library)
        self.places_btn = widgets.button("Download place names…", "", "map-pin")
        self.places_btn.clicked.connect(self.download_places)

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
        self.gap.setAccessibleName("New event after a gap of, hours")
        self.dist.setAccessibleName("New event after a move of more than, kilometres")
        self.home_label = QLabel()
        home_btn = widgets.button("Home area…", "", "house")
        home_btn.clicked.connect(self.open_settings)
        sl = QHBoxLayout()
        sl.setSpacing(theme.SPACE["s"])
        sl.addWidget(widgets.label("New event after", "muted"))
        sl.addWidget(self.gap)
        sl.addWidget(self.gap_label)
        sl.addSpacing(theme.SPACE["l"])
        sl.addWidget(widgets.label("or a move of", "muted"))
        sl.addWidget(self.dist)
        sl.addWidget(self.dist_label)
        sl.addSpacing(theme.SPACE["l"])
        sl.addWidget(widgets.label("Into", "muted"))
        sl.addWidget(self.dest_label, 1)
        sl.addWidget(choose2)
        self.skip_dupes = QCheckBox("Leave exact copies alone")
        self.skip_dupes.setToolTip("Photos/videos that are byte-for-byte copies of one already in the library "
                                   "(or of another one being sorted) stay where they are.\n"
                                   "Takes effect the next time you click Find.")
        self.skip_dupes.setChecked(config.photo_skip_duplicates)
        self.skip_dupes.toggled.connect(self._skip_dupes_toggled)

        self.options = QWidget()
        form = QGridLayout(self.options)
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(theme.SPACE["m"])
        form.setVerticalSpacing(theme.SPACE["m"])
        form.addWidget(widgets.label(
            "Sorted into <i>Year/YYYY-MM-DD Place/YYYY-MM-DD_HH-MM-SS.jpg</i>. RAW+JPEG, sidecars and Live Photos "
            "stay together; movies and TV files are left for Movies & TV.", "muted", wrap=True), 0, 0, 1, 3)
        for row, (name, value, btn) in enumerate((("Sort into", self.lib_label, choose),
                                                  ("Home area", self.home_label, home_btn),
                                                  ("Place names", self.places_label, self.places_btn)), 1):
            form.addWidget(widgets.label(name, "muted"), row, 0)
            form.addWidget(value, row, 1)
            form.addWidget(btn, row, 2)
        form.addWidget(self.skip_dupes, 4, 0, 1, 3)
        form.setColumnStretch(1, 1)

        self.status = widgets.label("", "muted", wrap=True)
        self.events = QTreeWidget()
        self.events.setAccessibleName("Events")
        self.events.setHeaderLabels(["Event", "Files", "Days"])
        self.events.setRootIsDecorated(False)
        self.events.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.events.currentItemChanged.connect(self._event_selected)
        self.events.itemSelectionChanged.connect(self._edit_buttons)
        self.events.itemDoubleClicked.connect(lambda it, _c: self.rename_event())
        self.rename_btn = QPushButton("Rename…")
        self.rename_btn.setToolTip("Change the place name of the selected event (double-click works too)")
        self.rename_btn.clicked.connect(self.rename_event)
        self.merge_btn = QPushButton("Merge")
        self.merge_btn.setToolTip("Join the selected events (and any between them) into one event")
        self.merge_btn.clicked.connect(self.merge_events)
        self.split_btn = QPushButton("Split here")
        self.split_btn.setToolTip("Start a new event at the photo selected in the list on the right")
        self.split_btn.clicked.connect(self.split_event)
        self.undo_edits_btn = QPushButton("Reset")
        self.undo_edits_btn.setToolTip("Forget your renames, merges and splits")
        self.undo_edits_btn.clicked.connect(self.reset_edits)
        eb = QHBoxLayout()
        for b in (self.rename_btn, self.merge_btn, self.split_btn, self.undo_edits_btn):
            eb.addWidget(b)
        self.preview = PreviewTable(details=details, apply_label="Sort", thumbnail=thumbnail, row_height=52)
        self.preview.apply_requested.connect(self.apply)
        loader().ready.connect(self._thumb_ready)

        # Events as cards: a view over self.events (same model, same selection), which stays the source of truth
        # for selecting, renaming, merging and splitting.
        self.events.setParent(self)
        self.events.hide()
        self.event_cards = EventCards(self.events, self.preview)
        self.event_cards.rename = self.rename_event
        self.event_cards.toggled.connect(self._ticks_changed)
        left = QWidget()
        left.setMinimumWidth(390)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(self.event_cards, 1)
        ll.addLayout(eb)

        self.grid = PhotoGrid(self.preview)
        self.map = MapView(config)
        self.map.event_clicked.connect(self._map_clicked)
        self.before_after = BeforeAfter()
        self._tree_dirty = True
        self.tabs = QTabWidget()
        self.tabs.addTab(self.grid, "Photos")
        self.tabs.addTab(self.preview, "List")
        self.tabs.addTab(self.map, "Map")
        self.tabs.addTab(self.before_after, "Before && after")
        self.tabs.currentChanged.connect(lambda *_: self._refresh_tree())
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(self.tabs)
        split.setSizes([400, 1000])
        split.setChildrenCollapsible(False)

        self.summary = widgets.label("", "")
        self.summary.setTextFormat(Qt.RichText)
        bottom = QHBoxLayout()
        self.note = widgets.label("Nothing changes until you click Sort. Undo any time from History.", "muted",
                                  wrap=True)
        bottom.addWidget(self.note, 1)
        bottom.addWidget(self.summary)
        bottom.addWidget(self.preview.apply_btn)   # one Sort/Import button, whichever tab is showing

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.status)
        lay.addLayout(sl)
        lay.addWidget(split, 1)
        lay.addLayout(bottom)
        self.last_report = None
        self.last_message = ""
        self._sliders(save=False)
        self.refresh_settings()
        self._edit_buttons()

    # --- settings-dependent labels -----------------------------------------------

    def library(self) -> str | None:
        d = next((d for d in self.drives_panel.drives if d.uuid == self.config.photo_library_drive), None)
        if d is None:
            return None
        return os.path.normpath(os.path.join(d.mountpoint, self.config.photo_library_rel))

    def refresh_settings(self) -> None:
        lib = self.library()
        if lib:
            text = lib.replace(os.path.expanduser('~'), '~', 1)
        elif self.config.photo_library_drive:
            text = theme.span("library drive not connected", "trash")
        else:
            text = theme.span("choose a library folder", "trash")
        for lab in (self.lib_label, self.dest_label):
            lab.set_path(text) if lib else lab.set_rich(text)
        ready = self.places.sources()
        self.places_btn.setText(" Update…" if ready else " Download…")
        self.places_btn.setAccessibleName("Update place names" if ready else "Download place names")
        self.places_label.setText("Ready, looked up on this computer" if ready else
                                  "Not downloaded: events are named by date only")
        h = self.config.home_area
        self.home_label.setText(f"<b>{h.get('name') or 'set'}</b> ({h.get('radius_km', 10):g} km)"
                                if h else "Not set: trips away don't join across nights")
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

    def drives(self) -> list:
        """Known drives, plus the phone being imported from."""
        return self.drives_panel.drives + ([self.phone.drive] if self.phone else [])

    def _set_plan(self, plan: Plan | None) -> None:
        self.preview.set_plan(plan)
        if self.preview.model is not None:
            self.preview.model.modelReset.connect(self._ticks_changed)
            self.preview.model.dataChanged.connect(self._ticks_changed)
        self.grid.hide_companions()
        self._ticks_changed()

    def _ticks_changed(self, *_) -> None:
        self.summary.setText(self.preview.summary.text() if self.preview.model else "")
        self.event_cards.viewport().update()
        self._tree_dirty = True
        self._refresh_tree()

    def _refresh_tree(self) -> None:
        if self._tree_dirty and self.tabs.currentWidget() is self.before_after:
            self.before_after.set_plan(self.preview.model.plan if self.preview.model else None)
            self._tree_dirty = False

    def _say(self, text: str) -> None:
        self.status.setText(text)
        self.said.emit(text)

    def _busy(self, on: bool) -> None:
        self.find_btn.setEnabled(not on)
        self.phone_btn.setEnabled(not on)
        self.preview.apply_btn.setEnabled(not on and bool(self.preview.model and self.preview.model.plan.active()))

    def cancel(self) -> None:
        if self.control:
            self.control.cancel()

    def _stopped(self) -> None:
        self._busy(False)
        self._say("Stopped. Nothing changed.")
        self.stage.emit("choose")

    def _failed(self, tb: str, back: str) -> None:
        self._busy(False)
        self.stage.emit(back)
        errors.show_failure(tb, "reading photos & videos" if back == "choose" else "sorting photos & videos", self)

    def find(self, roots: list[str] | None = None) -> None:
        roots = roots or self.drives_panel.selected_roots()
        if not roots:
            self._say("Tick at least one drive or folder first.")
            return
        self.phone = None
        self._scan(roots)

    def import_phone(self) -> None:
        found = phones.list_phones()
        if not found:
            self._say(
                "No phone found. Connect it with a USB cable, unlock it, and in the USB notification on the phone "
                "choose <b>File transfer</b>. It then shows up in the Files app, and here.")
            return
        phone = found[0]
        if len(found) > 1:
            names = [p.name for p in found]
            name, ok = QInputDialog.getItem(self, "Import from phone", "Which phone?", names, 0, False)
            if not ok:
                return
            phone = found[names.index(name)]
        if phone.locked:
            self._say(f"{phone.name} is connected but shows no storage. Unlock it and choose "
                                "<b>File transfer</b> in its USB notification, then click Import from phone again.")
            return
        roots = phone.media_roots()
        if not roots:
            self._say(f"No {', '.join(phones.MEDIA_FOLDERS)} folder on {phone.name}.")
            return
        self.phone = phone
        self._scan(roots)

    def _scan(self, roots: list[str]) -> None:
        self.found = None
        self.preview.apply_btn.setText("Import" if self.phone else "Sort")
        self.event_cards.verb = "Import" if self.phone else "Sort"
        self.note.setText(f"Nothing changes until you click {self.event_cards.verb}. Undo any time from History.")
        self.control = ScanControl()
        job = PhotoScanJob(roots, self.drives(), self.config, self.library(), self.control, phone=self.phone)
        job.signals.progress.connect(self._progress)
        job.signals.finished.connect(self._found)
        job.signals.cancelled.connect(self._stopped)
        job.signals.failed.connect(lambda tb: self._failed(tb, "choose"))
        self._job = job
        self._busy(True)
        self.stage.emit("scan")
        QThreadPool.globalInstance().start(job)

    def _progress(self, phase: str, done: int, total: int, path: str) -> None:
        self.status.setText(f"{phase}: {done:,}{f' of {total:,}' if total else ''} · {path}")
        self.progressed.emit(phase, done, total, path)

    def _found(self, found) -> None:
        self._busy(False)
        if self.phone and not found.items:
            self._say(f"No photos or videos in {', '.join(phones.MEDIA_FOLDERS)} on {self.phone.name}.")
            self.stage.emit("choose")
            return
        self.found = found
        self.edits = EventEdits()
        self.regroup()
        self.stage.emit("review")

    def _thumb_ready(self, path: str) -> None:
        if self.preview.model is not None:
            self.preview.model.update_rows(lambda m: m.info.get("thumb") == path)

    # --- edits: rename, merge, split --------------------------------------------------------

    def _skip_dupes_toggled(self, on: bool) -> None:
        self.config.photo_skip_duplicates = on
        self.config.save()
        if self.found is not None and not on:
            for it in self.found.items:
                it.duplicate_of = ""
            self.regroup()
        elif self.found is not None and on and not self.found.duplicates_checked:
            self.status.setText("Click Find photos & videos again to check for exact copies.")

    # --- apply -------------------------------------------------------------------------

    def apply(self, plan: Plan) -> None:
        sorter.prepare_apply(plan)
        active = plan.active()
        folders = Counter(os.path.dirname(m.src).replace(os.path.expanduser("~"), "~", 1) for m in active)
        lines = "\n".join(f"   {n:>5}  {f}" for f, n in folders.most_common(8))
        if len(folders) > 8:
            lines += f"\n   … and {len(folders) - 8} more folders"
        if self.phone:
            size = sum(m.size for m in active)
            if QMessageBox.question(
                    self, "Import from phone",
                    f"Copy {len(active):,} files ({size / 1e9:.1f} GB) from {self.phone.name} into {self.library()}?"
                    "\n\nEach copy is checked against the phone's file. Nothing on the phone is changed or deleted. "
                    "Undo from History puts the copies in the Trash.",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        elif QMessageBox.question(
                self, "Sort photos & videos",
                f"Sort {len(active):,} files into {self.library()}?\n\nFrom:\n{lines}\n\n"
                "Check these are your photo folders. You can undo the whole batch from History.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.control = ScanControl()
        job = ApplyJob(plan, self.control)
        job.signals.progress.connect(lambda i, n, p: self._progress("Copying" if self.phone else "Sorting", i, n, p))
        job.signals.finished.connect(self._applied)
        job.signals.failed.connect(lambda tb: self._failed(tb, "review"))
        self._job = job
        self._busy(True)
        self.stage.emit("apply")
        QThreadPool.globalInstance().start(job)

    def _applied(self, report) -> None:
        self._busy(False)
        n = f"{report.done:,} file{'' if report.done == 1 else 's'}"
        msg = (f"Imported {n} from {self.phone.name}; the phone wasn't changed. Undo from History puts the copies "
               "in the Trash." if self.phone else f"Sorted {n}. Undo any time from History.")
        if report.cancelled:
            msg = "Stopped. " + msg
        if report.failed:
            msg += f" {len(report.failed)} left alone: " + "; ".join(
                f"{p.split('/')[-1]}: {why}" for p, why in report.failed[:5])
        self.found = None
        self.phone = None
        self.preview.apply_btn.setText("Sort")
        self.event_cards.verb = "Sort"
        self._events = []
        self.events.blockSignals(True)
        self.events.clear()
        self.events.blockSignals(False)
        self.map.set_events([])
        self._set_plan(None)
        self.status.setText(msg)
        self.last_report, self.last_message = report, msg
        self.applied.emit()
        self.stage.emit("done")

    def closeEvent(self, event) -> None:
        self.places.close()
        super().closeEvent(event)
