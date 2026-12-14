"""Main window: drives on the left, tools in tabs, scan controls at the bottom."""

from __future__ import annotations

from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtWidgets import (
    QCheckBox, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QProgressBar, QPushButton, QSplitter,
    QTabWidget, QVBoxLayout, QWidget,
)

from .. import __version__
from ..core.config import Config
from ..core.drives import Drive
from ..core.dupes.rules import LastCopyError
from ..core.dupes.trash_runner import plan_trash, recover_interrupted
from ..core.eta import Eta
from ..core.history import History
from ..core.scanner import ScanControl
from .drives_panel import DrivesPanel
from .dupes_view import ExactDupesView
from .fmt import human_size
from .history_view import HistoryView
from .progress import show as show_progress
from .trash_dialog import ConfirmTrashDialog, plural
from .workers import DuplicateScanJob, TrashJob


def placeholder(text: str) -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lbl = QLabel(text)
    lbl.setAlignment(Qt.AlignCenter)
    lbl.setStyleSheet("color: #777")
    lay.addWidget(lbl)
    return w


class MainWindow(QMainWindow):
    def __init__(self, config: Config | None = None):
        super().__init__()
        self.config = config or Config.load()
        self.setWindowTitle("mediasweep")
        self.resize(1280, 800)
        self.pool = QThreadPool.globalInstance()
        self.control: ScanControl | None = None
        self.job: DuplicateScanJob | None = None
        self.scanned_drives: set[str] = set()
        self.history = History()

        self.drives_panel = DrivesPanel(self.config)
        self.exact = ExactDupesView()
        self.similar = ExactDupesView(kind="similar")
        self.versions = ExactDupesView(kind="versions")
        self.dup_views = [self.exact, self.similar, self.versions]
        for v in self.dup_views:
            v.trash_requested.connect(lambda v=v: self.trash_selected(v))
        self.history_view = HistoryView(self.history)
        self.history_view.restored.connect(
            lambda: self.status.setText("Undone. Scan again to see the files among the duplicates."))
        self.drives_panel.drives_changed.connect(self._on_drives_changed)

        dup_tabs = QTabWidget()
        dup_tabs.addTab(self.exact, "Exact duplicates")
        dup_tabs.addTab(self.similar, "Similar photos")
        dup_tabs.addTab(self.versions, "Same movie, different quality")
        self.dup_tabs = dup_tabs
        opts = QWidget()
        ol = QHBoxLayout(opts)
        ol.setContentsMargins(0, 0, 4, 0)
        ol.addWidget(QLabel("Also look for:"))
        self.opt_similar = QCheckBox("similar photos")
        self.opt_similar.setChecked(self.config.find_similar_photos)
        self.opt_versions = QCheckBox("movie versions")
        self.opt_versions.setChecked(self.config.find_movie_versions)
        for cb in (self.opt_similar, self.opt_versions):
            cb.toggled.connect(self._save_dup_options)
            ol.addWidget(cb)
        dup_tabs.setCornerWidget(opts)

        self.tools = QTabWidget()
        self.tools.addTab(dup_tabs, "Duplicates")
        from .renamer_view import RenamerView

        self.renamer = RenamerView(self.drives_panel, self.config, self.open_settings)
        self.renamer.applied.connect(self.history_view.reload)
        self.tools.addTab(self.renamer, "Movies && TV")
        from .photos_view import PhotosView

        self.photos = PhotosView(self.drives_panel, self.config, self.open_settings)
        self.photos.applied.connect(self.history_view.reload)
        self.tools.addTab(self.photos, "Photos && Videos")
        self.tools.addTab(self.history_view, "History")

        split = QSplitter()
        split.addWidget(self.drives_panel)
        split.addWidget(self.tools)
        split.setStretchFactor(1, 1)
        split.setSizes([360, 920])

        # Scan bar
        self.scan_btn = QPushButton("Scan for duplicates")
        self.scan_btn.clicked.connect(self.start_scan)
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.clicked.connect(self.toggle_pause)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.cancel_scan)
        self.eta = Eta()
        self.bar = QProgressBar()
        self.bar.setRange(0, 1)
        self.bar.setTextVisible(False)
        self.bar.setMaximumWidth(160)
        self.status = QLabel("Ready. Tick drives or folders on the left, then scan.")
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.status.setMinimumWidth(100)
        bar = QHBoxLayout()
        bar.addWidget(self.scan_btn)
        bar.addWidget(self.pause_btn)
        bar.addWidget(self.cancel_btn)
        bar.addWidget(self.bar)
        bar.addWidget(self.status, 1)
        self._set_scanning(False)

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.addWidget(split, 1)
        lay.addLayout(bar)
        self.setCentralWidget(central)

        file_menu = self.menuBar().addMenu("&File")
        file_menu.addAction("Settings…").triggered.connect(self.open_settings)
        file_menu.addSeparator()
        file_menu.addAction("Quit").triggered.connect(self.close)
        tools = self.menuBar().addMenu("&Tools")
        tools.addAction("Move files to a folder…").triggered.connect(self._move_tool)
        tools.addAction("Add subtitles to videos…").triggered.connect(self.renamer.add_subtitles)
        about = self.menuBar().addMenu("&Help").addAction("About mediasweep")
        about.triggered.connect(self._about)

        self._on_drives_changed(self.drives_panel.drives)  # also tidies up any interrupted batch

    # Scanning -----------------------------------------------------------------

    def _set_scanning(self, on: bool) -> None:
        self.scan_btn.setEnabled(not on)
        self.pause_btn.setEnabled(on)
        self.cancel_btn.setEnabled(on)
        self.pause_btn.setText("Pause")
        self.bar.setRange(0, 0 if on else 1)
        self.bar.setVisible(on)
        self.eta.reset()

    def start_scan(self) -> None:
        roots = self.drives_panel.selected_roots()
        if not roots:
            self.status.setText("Tick at least one drive or folder to scan.")
            return
        drives = self.drives_panel.drives
        self.scanned_drives = {d.uuid for d in drives if any(
            r == d.mountpoint or r.startswith(d.mountpoint.rstrip("/") + "/") for r in roots)}
        self.control = ScanControl()
        self.job = DuplicateScanJob(roots, drives, self.config.excluded, self.config.min_file_size, self.control,
                                    similar=self.config.find_similar_photos,
                                    threshold=self.config.similarity_threshold,
                                    versions=self.config.find_movie_versions)
        self.job.signals.progress.connect(self._on_progress)
        self.job.signals.finished.connect(self._on_finished)
        self.job.signals.cancelled.connect(self._on_cancelled)
        self.job.signals.failed.connect(self._on_failed)
        self._set_scanning(True)
        self.status.setText("Starting…")
        self.pool.start(self.job)

    def toggle_pause(self) -> None:
        if not self.control:
            return
        if self.control.paused:
            self.control.resume()
            self.eta.resume()
            self.pause_btn.setText("Pause")
        else:
            self.control.pause()
            self.eta.pause()
            self.pause_btn.setText("Resume")
            self.status.setText(getattr(self, "_plain_status", self.status.text()) + "  — paused")

    def cancel_scan(self) -> None:
        if self.control:
            self.control.cancel()
            self.status.setText("Cancelling…")

    def _on_progress(self, phase: str, files: int, nbytes: int, current: str, done=0, total=0) -> None:
        if self.control and self.control.paused:
            return
        left = show_progress(self.bar, self.eta, phase, done, total)
        if phase == "Scanning":
            what = f"{files:,} files found · {human_size(nbytes)}"
        elif phase == "Comparing contents":
            what = f"{human_size(done)} of {human_size(total)} read"
        elif total:
            what = f"{done:,} of {total:,}"
        else:
            what = f"{files:,}"
        self._plain_status = f"{phase}: {what} · {current}"
        self.status.setText(f"{phase}: {what}{left} · {current}")

    def _on_finished(self, scan_res, dup_res) -> None:
        self._set_scanning(False)
        for v in self.dup_views:
            v.set_drives(self.drives_panel.drives)
        self.exact.set_result(dup_res)
        msg = (f"Done: {len(scan_res.entries):,} files, {len(dup_res.groups):,} duplicate groups, "
               f"{human_size(dup_res.total_wasted)} wasted.")
        for view, res, one, many in (
                (self.similar, dup_res.similar, "group of similar photos", "groups of similar photos"),
                (self.versions, dup_res.versions, "movie/episode in more than one quality",
                 "movies/episodes in more than one quality")):
            if res is not None:
                view.set_result(res)
                msg += f" {len(res.groups):,} {one if len(res.groups) == 1 else many}."
        if scan_res.skipped_symlinks:
            msg += f" {scan_res.skipped_symlinks:,} symlinks skipped."
        if dup_res.errors:
            msg += f" {len(dup_res.errors):,} files couldn't be read."
        if dup_res.stale_drives:
            names = ", ".join(self.exact.drive_names.get(u, u) for u in dup_res.stale_drives)
            msg += f" Unplugged during scan: {names} (results marked out of date)."
        self.status.setText(msg)
        self.status.setToolTip("\n".join(f"{p}: {e}" for p, e in dup_res.errors[:50]))

    def _on_cancelled(self) -> None:
        self._set_scanning(False)
        self.status.setText("Scan cancelled. Nothing was changed.")

    def _on_failed(self, tb: str) -> None:
        self._set_scanning(False)
        self.status.setText("Something went wrong. Anything that was changed is listed in History.")
        self.history_view.reload()
        QMessageBox.warning(self, "Unexpected error", tb[-3000:])

    def _save_dup_options(self) -> None:
        self.config.find_similar_photos = self.opt_similar.isChecked()
        self.config.find_movie_versions = self.opt_versions.isChecked()
        self.config.save()

    def _on_drives_changed(self, drives: list[Drive]) -> None:
        for v in self.dup_views:
            v.set_drives(drives)
        self.history_view.set_drives(drives)
        try:
            if recover_interrupted(self.history, drives):
                self.history_view.reload()
        except Exception:  # recovery must never stop the app from starting
            pass
        mounted = {d.uuid for d in drives}
        gone = {u for u in self.scanned_drives if u not in mounted}
        if gone:
            for v in self.dup_views:
                v.mark_stale(gone)

    # Trashing -----------------------------------------------------------------

    def trash_selected(self, view: ExactDupesView | None = None) -> None:
        view = view or self.exact
        r = view.result
        if not r or not view.selected or (self.control and not self.scan_btn.isEnabled()):
            return
        drives = self.drives_panel.drives
        try:
            plan = plan_trash(r.groups, view.selected, drives, r.stale_drives)
        except LastCopyError as exc:
            QMessageBox.warning(self, "Can't move to Trash", str(exc))
            return
        if not plan.items:
            reasons = "\n".join(f"• {s.name}: {s.problem}" for s in plan.drives.values() if s.problem)
            QMessageBox.warning(self, "Can't move to Trash", "None of the ticked files can be trashed.\n\n" + reasons)
            return
        warn = "" if view.kind == "exact" else (
            "These files are <b>not identical copies</b> of the ones you keep"
            + (": they are similar photos." if view.kind == "similar" else ": they are other versions of the same "
               "movie or episode. Subtitles that belong to them go to the Trash with them.")
            + " Make sure you looked at them.")
        if ConfirmTrashDialog(plan, self, warn).exec() != ConfirmTrashDialog.Accepted:
            self.status.setText("Nothing was moved.")
            return
        self.control = ScanControl()
        what = {"exact": "duplicate", "similar": "similar photo", "versions": "lower-quality video"}[view.kind]
        job = TrashJob(plan, view.selected, drives, r.stale_drives, self.control, what)
        job.signals.progress.connect(
            lambda d, t, p: self.status.setText(f"Moving to Trash: {d:,} of {t:,}"
                                                f"{show_progress(self.bar, self.eta, 'trash', d, t)} · {p}"))
        job.signals.finished.connect(self._on_trash_finished)
        job.signals.failed.connect(self._on_failed)
        self._trash_job = job
        self._set_scanning(True)
        view.trash_btn.setEnabled(False)
        self.pool.start(job)

    def _on_trash_finished(self, report) -> None:
        self._set_scanning(False)
        for v in self.dup_views:  # a file can show up in more than one tab
            v.remove_paths(report.trashed_paths)
        self.history_view.reload()
        msg = f"Moved {plural(report.trashed, 'file')} to the Trash ({human_size(report.freed)} freed once emptied)."
        if report.cancelled:
            msg = "Stopped. " + msg
        if report.skipped:
            msg += f" {len(report.skipped)} left alone; see History."
            QMessageBox.information(
                self, "Some files were left alone",
                f"{len(report.skipped)} file(s) were not moved, for safety:\n\n" + "\n".join(
                    f"• {p}\n   {why}" for p, why in report.skipped[:15])
                + ("\n…" if len(report.skipped) > 15 else "")
                + f"\n\nFull log: {report.log_path}")
        self.status.setText(msg + " Undo any time from History.")

    def _move_tool(self) -> None:
        from .move_tool import MoveFilesDialog

        dlg = MoveFilesDialog(self.drives_panel.drives, self)
        dlg.exec()
        if dlg.applied_batch is not None:
            self.history_view.reload()
            self.status.setText("Files moved. Undo from the History tab if needed.")

    def open_settings(self) -> None:
        from .settings_dialog import SettingsDialog

        SettingsDialog(self.config, self.drives_panel.drives, self).exec()
        self.photos.refresh_settings()

    def _about(self) -> None:
        QMessageBox.about(
            self, "About mediasweep",
            f"<b>mediasweep {__version__}</b><br>Find duplicates, rename movies & TV and sort photos, "
            "with a preview before every change and undo for every batch.<br><br>MIT licence."
            "<hr><b>Movie and TV information</b><br>"
            "This product uses the TMDB API but is not endorsed or certified by TMDB. "
            "Titles, episode names and posters come from "
            "<a href='https://www.themoviedb.org/'>The Movie Database (TMDB)</a>."
            "<hr><b>Map tiles</b> (only if turned on) © <a href='https://www.openstreetmap.org/copyright'>"
            "OpenStreetMap</a> contributors."
            "<hr><b>Place names</b><br>Suburbs and Localities 2021 © Australian Bureau of Statistics (CC BY 4.0); "
            "<a href='https://www.geonames.org/'>GeoNames</a> (CC BY 4.0). Looked up offline: photo locations "
            "never leave this computer.")

    def closeEvent(self, event) -> None:
        if self.control:
            self.control.cancel()
        self.pool.waitForDone(5000)
        self.history.close()
        super().closeEvent(event)
