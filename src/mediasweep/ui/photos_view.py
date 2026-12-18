"""Photos & Videos tab: find personal photos/videos, group them into events, preview, sort."""

from __future__ import annotations

import html
import os
from collections import Counter

from PySide6.QtCore import QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QFont, QFontMetrics, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QHBoxLayout, QInputDialog, QLabel,
    QMessageBox, QProgressBar, QPushButton, QSizePolicy, QSlider, QSplitter, QTabWidget, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from ..core.config import Config
from ..core.eta import Eta
from .progress import show as show_progress
from ..core import phones
from ..core.drives import drive_for_path
from ..core.photos import places as pl
from ..core.photos import sorter
from ..core.photos.events import EventEdits, Home, split_events
from ..core.plan import FileMove, Plan
from ..core.scanner import ScanControl
from ..core.media import thumbs
from .map_view import MapView
from .preview_table import PreviewTable
from .thumb_loader import loader
from .workers import ApplyJob, PhotoScanJob, PlacesDownloadJob
from ..core import applog
from . import errors, theme, widgets
from .photo_cards import ROLE_CARD, EventCards, PhotoGrid
from .plan_views import BeforeAfter

_thumbs: dict[str, QPixmap | None] = {}
_QT_READABLE = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".tif", ".tiff", ".bmp"}


def thumbnail(m: FileMove) -> QPixmap | None:
    path = m.info.get("thumb")
    if not path:
        return None
    if phones.is_phone(m.src_drive):  # over USB: read in the background, cached on disk
        return loader().pixmap(path, QSize(72, 48))
    if os.path.splitext(path)[1].lower() not in _QT_READABLE:
        # videos, RAW, HEIC: made in the background; the row repaints when it's ready
        return loader().pixmap(path, QSize(72, 48)) if thumbs.needs_helper(path) else None
    if path not in _thumbs:
        r = QImageReader(path)
        r.setAutoTransform(True)
        size = r.size()
        if size.isValid() and size.height() > 0:
            r.setScaledSize(QSize(max(1, size.width() * 48 // size.height()), 48))
        img = r.read()
        _thumbs[path] = QPixmap.fromImage(img) if not img.isNull() else None
    return _thumbs[path]


class PathLabel(QLabel):
    """A bold folder path shortened in the middle to fit, or a coloured note."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.RichText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(80)
        self.path = ""

    def set_path(self, path: str) -> None:
        self.path = path
        self.setToolTip(path)
        self._elide()

    def set_rich(self, text: str) -> None:
        self.path = ""
        self.setToolTip("")
        self.setText(text)

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        if self.path:
            self._elide()

    def _elide(self) -> None:
        f = self.font()
        f.setBold(True)
        fm = QFontMetrics(f)
        self.setText(f"<b>{html.escape(fm.elidedText(self.path, Qt.ElideMiddle, max(60, self.width() - 2)))}</b>")


def when(start, end) -> str:
    """'Sat 5 Apr 2025', '12–13 Apr 2025 · 2 days', '30 Apr – 2 May 2025 · 3 days'."""
    days = (end.date() - start.date()).days + 1
    if days == 1:
        return f"{start:%a} {start.day} {start:%b %Y}"
    if (start.year, start.month) == (end.year, end.month):
        span = f"{start.day}–{end.day} {end:%b %Y}"
    elif start.year == end.year:
        span = f"{start.day} {start:%b} – {end.day} {end:%b %Y}"
    else:
        span = f"{start.day} {start:%b %Y} – {end.day} {end:%b %Y}"
    return f"{span} · {days} days"


def count_text(mains: list[FileMove]) -> str:
    from .icons import FILE_TYPES

    videos = sum(1 for m in mains if os.path.splitext(m.src)[1].lower() in FILE_TYPES["video"])
    photos = len(mains) - videos
    bits = [f"{photos:,} photo{'s' if photos != 1 else ''}"] if photos else []
    if videos:
        bits.append(f"{videos:,} video{'s' if videos != 1 else ''}")
    return " · ".join(bits) or "Nothing to sort"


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


class PhotosView(QWidget):
    """Photos & Videos. Options and the Find / Import buttons sit on the wizard's Choose step (self.options,
    self.find_btn, self.phone_btn); the view itself is the Review step (sliders, events, files, map)."""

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

    def regroup(self) -> None:
        """Split into events with the current sliders and home area, and rebuild the preview."""
        found = self.found
        h = self.config.home_area
        home = Home(h["lat"], h["lon"], h.get("radius_km", 10)) if h.get("lat") is not None else None
        place_of = pl.with_area_names(self.places.name_for if self.places.ready else None, self.config.area_names)
        events = split_events(found.items, self.config.event_gap_hours, self.config.event_distance_km, home,
                              place_of, self.edits)
        self._events = events
        lib = self.library()
        cur = self.events.currentItem()
        keep_sel = cur.data(0, Qt.UserRole + 1) if cur else None  # first photo of the selected event
        self.events.blockSignals(True)  # old rows point at old event numbers
        self.events.clear()
        self.events.blockSignals(False)
        if not lib:
            self.map.set_events([])
            self._set_plan(None)
            self.status.setText(f"Found {len(found.items):,} photos/videos. Choose where to sort them into "
                                "(Sort into…) to see the preview.")
            return
        keep = {m.src: m.checked for m in self.preview.model.plan.moves} if self.preview.model else {}
        plan = sorter.build_sort_plan(events, lib, self.drives())
        for m in plan.moves:
            if m.src in keep and m.ok:
                m.checked = keep[m.src]
        self._set_plan(plan)
        counts = Counter(m.group for m in plan.moves if m.info.get("role") == "main")
        folder_of = {m.group: m.info["folder"] for m in plan.moves}
        everything = QTreeWidgetItem([f"All events ({len(counts)})", f"{sum(counts.values()):,}", ""])
        everything.setData(0, Qt.UserRole, None)
        mains = [m for m in plan.moves if m.info.get("role") == "main"]
        shown = [e for i, e in enumerate(events) if counts.get(str(i))]
        everything.setData(0, ROLE_CARD, {
            "title": "All events", "thumbs": [m.info.get("thumb") for m in mains[:4]],
            "when": (f"{len(counts)} event{'s' if len(counts) != 1 else ''} · "
                     + when(shown[0].start, shown[-1].end).split(" · ")[0]) if shown else "",
            "counts": count_text(mains), "flags": []})
        self.events.addTopLevelItem(everything)
        select = everything
        dots = []
        for i, ev in enumerate(events):
            g = str(i)
            if not counts.get(g):
                continue
            it = QTreeWidgetItem([folder_of[g].split("/", 1)[-1], f"{counts[g]:,}", str(ev.days)])
            it.setData(0, Qt.UserRole, g)
            it.setData(0, Qt.UserRole + 1, ev.items[0].path)
            ev_mains = [m for m in mains if m.group == g]
            flags = []
            guessed = sum(1 for m in ev_mains if m.info["item"].guessed)
            if guessed:
                flags.append((f"{guessed} guessed date{'s' if guessed != 1 else ''}", "review"))
            copies = sum(1 for m in ev_mains if m.info["item"].duplicate_of)
            if copies:
                flags.append((f"{copies} already sorted", "muted"))
            if ev.renamed:
                flags.append(("Renamed", "info"))
            it.setData(0, ROLE_CARD, {
                "title": ev.place or f"{ev.start:%A}", "when": when(ev.start, ev.end),
                "thumbs": [m.info.get("thumb") for m in ev_mains[:4]], "counts": count_text(ev_mains),
                "flags": flags})
            it.setToolTip(0, folder_of[g] + ("\n(renamed by you)" if ev.renamed else ""))
            if ev.renamed:
                f = QFont(it.font(0))
                f.setItalic(True)
                it.setFont(0, f)
            self.events.addTopLevelItem(it)
            if keep_sel and any(x.path == keep_sel for x in ev.items):
                select = it
            if ev.lat is not None:
                dots.append((i, ev.place or f"{ev.start:%Y-%m-%d}", ev.lat, ev.lon, counts[g]))
        self.events.resizeColumnToContents(0)
        self.map.set_events(dots)
        self.events.blockSignals(True)
        self.events.setCurrentItem(select)
        self.events.blockSignals(False)
        self._event_selected(select, None)
        self._edit_buttons()
        self._summary(found, plan, events)

    def _summary(self, found, plan: Plan, events) -> None:
        mains = [m for m in plan.moves if m.info.get("role") == "main"]
        guessed = sum(1 for m in mains if m.info["item"].guessed)
        unsure = sum(1 for m in mains if m.info.get("unsure"))
        no_place = sum(1 for e in events if not e.place)
        folders = len({m.group for m in mains})
        msg = f"{len(mains):,} photos/videos in {folders:,} event folder{'s' if folders != 1 else ''}."
        if self.phone:
            msg = f"On {self.phone.name}: " + msg
            before = sum(1 for m in mains if m.info["item"].imported_on and not m.info["item"].duplicate_of)
            if before:
                msg += (f" {before:,} {'was' if before == 1 else 'were'} imported before and "
                        f"{'is' if before == 1 else 'are'} left unticked.")
        if guessed:
            msg += f" {guessed:,} {'has a' if guessed == 1 else 'have a'} guessed date"
            msg += (f" ({unsure:,} only from the file's modified time: left unticked)." if unsure else
                    " (from the file name).")
        k = len(found.skipped_videos)
        if k:
            msg += f" {k:,} video{' looks' if k == 1 else 's look'} like movies/TV and {'was' if k == 1 else 'were'} left alone."
        if found.skipped_projects:
            msg += f" {found.skipped_projects:,} file{'s' if found.skipped_projects != 1 else ''} inside code projects skipped."
        dupes = sum(1 for m in mains if m.info["item"].duplicate_of)
        if dupes and self.phone:
            msg += (f" {dupes:,} {'is' if dupes == 1 else 'are'} already in your library (exact copies) and "
                    "won't be imported again.")
        elif dupes:
            msg += (f" {dupes:,} exact cop{'y' if dupes == 1 else 'ies'} of photos already in your library "
                    f"(or sorted once in this batch) will be left where {'it is' if dupes == 1 else 'they are'}.")
        if not found.exiftool:
            msg += " " + theme.span("exiftool isn't installed, so camera dates and GPS can't be read: "
                                    "sudo apt install libimage-exiftool-perl", "trash")
        elif not self.places.ready and no_place:
            msg += " Download place names to name the event folders."
        self.status.setText(msg)

    def _event_selected(self, cur, _prev) -> None:
        g = cur.data(0, Qt.UserRole) if cur else None
        if g is not None and int(g) >= len(self._events):
            return
        self.preview.set_group(g)
        if g is None:
            self.map.select(None)
            self.map.fit(animate=True)
        else:
            ev = self._events[int(g)]
            self.map.select(int(g), [(i.lat, i.lon) for i in ev.items if i.gps_ok])

    def _thumb_ready(self, path: str) -> None:
        if self.preview.model is not None:
            self.preview.model.update_rows(lambda m: m.info.get("thumb") == path)

    def _map_clicked(self, eid: int) -> None:
        for n in range(self.events.topLevelItemCount()):
            it = self.events.topLevelItem(n)
            if it.data(0, Qt.UserRole) == str(eid):
                self.events.setCurrentItem(it)
                break

    # --- edits: rename, merge, split --------------------------------------------------------

    def _selected_events(self) -> list[int]:
        return sorted(int(it.data(0, Qt.UserRole)) for it in self.events.selectedItems()
                      if it.data(0, Qt.UserRole) is not None)

    def _edit_buttons(self) -> None:
        sel = self._selected_events()
        self.rename_btn.setEnabled(len(sel) == 1)
        self.merge_btn.setEnabled(len(sel) >= 2)
        self.split_btn.setEnabled(bool(self.preview.model))
        self.undo_edits_btn.setEnabled(bool(self.edits.names or self.edits.breaks or self.edits.joins))

    def rename_event(self) -> None:
        sel = self._selected_events()
        if len(sel) != 1:
            return
        ev = self._events[sel[0]]
        name, ok = QInputDialog.getText(
            self, "Rename event", f"Place name for the event starting {ev.start:%Y-%m-%d %H:%M}\n"
            "(leave empty to use the automatic name):", text=ev.place)
        if ok:
            self.edits.rename(ev, name)
            self.regroup()

    def merge_events(self) -> None:
        sel = self._selected_events()
        if len(sel) >= 2:
            self.edits.merge(self._events[sel[0]:sel[-1] + 1])
            self.regroup()

    def split_event(self) -> None:
        row = self.preview.current_row()
        if row is None:
            self.status.setText("Select a photo in the Files list first: the new event starts at that photo.")
            return
        item = self.preview.model.plan.moves[row].info["item"]
        ev = next(e for e in self._events if item in e.items)
        if ev.items[0] is item:
            self.status.setText("That's already the first photo of its event.")
            return
        self.edits.split(item)
        self.regroup()

    def reset_edits(self) -> None:
        self.edits = EventEdits()
        self.regroup()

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
