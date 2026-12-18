"""Movies & TV tab: find videos, check TMDB matches (with posters), fix matches, apply."""

from __future__ import annotations

import os

from PySide6.QtCore import QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QGuiApplication, QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from ..core import paths
from ..core.config import Config
from ..core.media import renamer
from ..core.media.naming import MediaMatch, display_title
from ..core.plan import FileMove, Plan
from ..core.scanner import ScanControl
from .preview_table import PreviewTable
from .workers import ApplyJob, RenamerJob
from . import errors, theme, widgets
from .plan_views import BeforeAfter
from .renamer_matches import POSTER, TitleList

_pix_cache: dict[str, QPixmap] = {}


def poster_pixmap(path: str | None, height: int = 48) -> QPixmap | None:
    if not path:
        return None
    key = f"{path}:{height}"
    if key not in _pix_cache:
        pix = QPixmap(path)
        _pix_cache[key] = pix.scaledToHeight(height, Qt.SmoothTransformation) if not pix.isNull() else QPixmap()
    pix = _pix_cache[key]
    return None if pix.isNull() else pix


def cached_poster(poster_path: str | None) -> str | None:
    """A poster already in the local cache (never downloads)."""
    if not poster_path:
        return None
    local = paths.cache_dir() / "posters" / os.path.basename(poster_path)
    return str(local) if local.exists() else None


def _poster_of(m: FileMove) -> str | None:
    match = m.info.get("match")
    return match.poster_file if match else None


def details(m: FileMove) -> str:
    text = m.info.get("details") or ""
    if m.info.get("unsure"):
        text += " · unsure: check it, then tick"
    return text


def source_folders(moves: list[FileMove]) -> list[tuple[str, int]]:
    """Where the files come from: their folder, with ~ for home, most files first."""
    from collections import Counter

    home = os.path.expanduser("~")
    count = Counter()
    for m in moves:
        folder = os.path.dirname(m.src)
        if folder == home or folder.startswith(home + "/"):
            folder = "~" + folder[len(home):]
        count[folder] += 1
    return sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))


class MatchDialog(QDialog):
    """Search TMDB and pick the right movie or show."""

    def __init__(self, move: FileMove, config: Config, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Change match")
        self.resize(640, 560)
        self.config = config
        self.item: renamer.VideoItem = move.info["item"]
        self.chosen: MediaMatch | None = None
        g = self.item.guess

        self.query = QLineEdit(g.title)
        self.kind = QComboBox()
        self.kind.addItem("Movie", "movie")
        self.kind.addItem("TV show", "episode")
        self.kind.setCurrentIndex(0 if g.kind == "movie" else 1)
        self.year = QSpinBox()
        self.year.setRange(0, 2100)
        self.year.setSpecialValueText("any year")
        self.year.setValue(g.year or 0)
        search = QPushButton("Search")
        search.setDefault(True)
        search.clicked.connect(self.search)
        row = QHBoxLayout()
        row.addWidget(self.query, 1)
        row.addWidget(self.kind)
        row.addWidget(self.year)
        row.addWidget(search)

        self.results = QListWidget()
        self.results.setAccessibleName("Search results")
        self.results.setIconSize(QSize(46, 69))
        self.results.itemDoubleClicked.connect(lambda *_: self._ok())
        self.whole_show = QCheckBox("Use this for every episode of the same show")
        self.whole_show.setChecked(True)
        self.whole_show.setVisible(g.kind == "episode")
        self.kind.currentIndexChanged.connect(lambda: self.whole_show.setVisible(self.kind.currentData() == "episode"))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"File: <b>{move.src}</b>"))
        lay.addLayout(row)
        lay.addWidget(self.results, 1)
        lay.addWidget(self.whole_show)
        lay.addWidget(buttons)
        self._show(self.item.candidates)

    def _show(self, matches: list[MediaMatch]) -> None:
        self.results.clear()
        for m in matches:
            label = display_title(m.title, m.year) + ("  · TV" if m.kind == "episode" else "  · Movie")
            if m.source == "tmdb" and m.confidence:
                label += f"  · {m.confidence}%"
            it = QListWidgetItem(label)
            pix = poster_pixmap(m.poster_file or cached_poster(m.poster_path), 69)
            if pix:
                it.setIcon(QIcon(pix))
            it.setData(Qt.UserRole, m)
            self.results.addItem(it)
        if self.results.count():
            self.results.setCurrentRow(0)

    def search(self) -> None:
        from ..core.media.match import find_movie, find_show
        from ..core.media.parse import MediaGuess
        from ..core.media import tmdb as tmdb_mod
        from ..core.media.tmdb import TMDBError

        kind = self.kind.currentData()
        guess = MediaGuess(kind=kind, title=self.query.text().strip(), year=self.year.value() or None)
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            t = tmdb_mod.client_for(self.config)
            try:
                found = find_movie(t, guess) if kind == "movie" else find_show(t, guess)
                for m in found:
                    m.poster_file = t.poster(m.poster_path)
            finally:
                t.close()
        except TMDBError as exc:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "TMDB", str(exc))
            return
        QGuiApplication.restoreOverrideCursor()
        self._show(found)
        if not found:
            self.results.addItem("Nothing found. Try fewer words, or no year.")

    def _ok(self) -> None:
        it = self.results.currentItem()
        m = it.data(Qt.UserRole) if it else None
        if m is None:
            return
        self.chosen = m
        self.accept()


class RenamerView(QWidget):
    """Movies & TV. Its options and Find button sit on the wizard's Choose step (self.options, self.find_btn);
    the view itself is the Review step. stage/progressed/said tell the wizard where things are."""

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

        self.find_btn = widgets.button("Find movies && TV", "big", "scan-search")
        self.find_btn.setAccessibleName("Find movies & TV")
        self.find_btn.clicked.connect(lambda: self.find())
        settings = widgets.button("TMDB key && library folders…", "flat", "settings")
        settings.clicked.connect(self.open_settings)
        self.match_btn = widgets.button("Change match…", "", "search")
        self.match_btn.setToolTip("Pick the right movie or show for the selected row (double-click works too)")
        self.match_btn.clicked.connect(self.change_match)
        self.subs_btn = widgets.button("Add subtitles…", "flat", "subtitles")
        self.subs_btn.setToolTip("Embed subtitles (yours, or from OpenSubtitles.com) into movies and episodes")
        self.subs_btn.clicked.connect(self.add_subtitles)
        self.status = widgets.label("", "muted", wrap=True)
        self.opt_subs = QCheckBox("Move subtitles with their videos")
        self.opt_subs.setChecked(config.move_subtitles)
        self.opt_dirs = QCheckBox("Remove folders left empty")
        self.opt_dirs.setChecked(config.remove_empty_folders)
        self.opt_dirs.setToolTip("Only folders that end up completely empty. Undo puts them back.")
        self.opt_junk = QCheckBox("Clean up junk (.nfo, .txt, .url, .exe, sample clips) → Trash")
        self.opt_junk.setChecked(config.clean_junk)
        self.opt_junk.setToolTip("Only inside folders that hold nothing but the movie or show being moved. "
                                 "Junk goes to the drive's Trash and comes back with Undo.")
        for box in (self.opt_subs, self.opt_dirs, self.opt_junk):
            box.toggled.connect(self._options_changed)
        self.options = QWidget()
        ol = QVBoxLayout(self.options)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.addWidget(widgets.label(
            "Movies go to <i>Movies/Title (Year)/</i>, episodes to <i>TV Shows/Show (Year)/Season 01/</i>, inside "
            "each drive's library folder. Phone and camera videos are left for Photos & Videos.", "muted", wrap=True))
        ol.addWidget(self.opt_subs)
        ol.addWidget(self.opt_dirs)
        ol.addWidget(self.opt_junk)
        links = QHBoxLayout()
        links.addWidget(settings)
        links.addWidget(self.subs_btn)
        links.addStretch(1)
        ol.addLayout(links)

        self.preview = PreviewTable(details=details, apply_label="Rename && move",
                                    thumbnail=lambda m: poster_pixmap(_poster_of(m)), row_height=52)
        self.preview.apply_requested.connect(self.apply)
        self.preview.view.doubleClicked.connect(lambda *_: self.change_match())

        # Review: the same plan three ways. Matches (one row per movie/show) is where most people decide.
        self.matches = TitleList(self.preview, lambda path: poster_pixmap(path, POSTER.height()))
        self.matches.change_match.connect(self.change_match)
        self.matches.titles.dataChanged.connect(self._ticks_changed)
        self.before_after = BeforeAfter()
        self.views = QStackedWidget()
        for w in (self.matches, self.before_after, self.preview):
            self.views.addWidget(w)
        self.switch = widgets.Segmented([("matches", "Matches", "clapperboard"),
                                         ("tree", "Before && after", "folder-tree"),
                                         ("files", "All files", "list")])
        self.switch.changed.connect(self.show_view)
        self._tree_dirty = True
        tools = QHBoxLayout()
        tools.addWidget(self.switch)
        tools.addStretch(1)
        tools.addWidget(self.match_btn)
        self.summary = widgets.label("", "")
        self.summary.setTextFormat(Qt.RichText)
        bottom = QHBoxLayout()
        bottom.addWidget(widgets.label("Nothing changes until you click Rename & move. Undo any time from History.",
                                       "muted", wrap=True), 1)
        bottom.addWidget(self.summary)
        bottom.addWidget(self.preview.apply_btn)   # one Apply button, whichever view is showing
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.status)
        lay.addLayout(tools)
        lay.addWidget(self.views, 1)
        lay.addLayout(bottom)
        self.last_report = None
        self.last_message = ""

    def show_view(self, key: str) -> None:
        self.views.setCurrentWidget({"matches": self.matches, "tree": self.before_after, "files": self.preview}[key])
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
        self.matches.rebuild()
        self._tree_dirty = True
        self._ticks_changed()

    def _ticks_changed(self, *_) -> None:
        self.summary.setText(self.preview.summary.text() if self.preview.model else "")
        self.matches.viewport().update()
        self._tree_dirty = True
        if self.views.currentWidget() is self.before_after:
            self.show_view("tree")

    def _say(self, text: str) -> None:
        self.status.setText(text)
        self.said.emit(text)

    def _busy(self, on: bool) -> None:
        self.find_btn.setEnabled(not on)
        self.match_btn.setEnabled(not on)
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
        errors.show_failure(tb, "looking up movies & TV" if back == "choose" else "renaming", self)

    def find(self, roots: list[str] | None = None) -> None:
        roots = roots or self.drives_panel.selected_roots()
        if not roots:
            self._say("Tick at least one drive or folder first.")
            return
        if not self.config.tmdb_key():
            self.status.setText("Tip: add your TMDB API key in Settings so titles can be looked up.")
        self.control = ScanControl()
        job = RenamerJob(roots, self.drives_panel.drives, self.config, self.control)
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

    def _found(self, plan: Plan, found, warning: str) -> None:
        self._busy(False)
        self.stage.emit("review")
        self._set_plan(plan)
        videos = [m for m in plan.moves if "item" in m.info and not m.info.get("junk")]
        n = len(videos)
        sure = sum(1 for m in videos if m.checked and m.ok)
        unsure = sum(1 for m in videos if m.info.get("unsure"))
        msg = f"Found {n} movie/TV file{'s' if n != 1 else ''}: {sure} ready, {unsure} unsure."
        subs = sum(1 for m in plan.moves if "subtitle_of" in m.info)
        if subs:
            msg += f" {subs} subtitle file{'s' if subs != 1 else ''} go{'es' if subs == 1 else ''} with them."
        junk = sum(1 for m in plan.moves if m.info.get("junk"))
        if junk:
            msg += f" {junk} junk file{'s' if junk != 1 else ''} to the Trash."
        if found.personal:
            k = len(found.personal)
            msg += f" {k} phone/camera video{' was' if k == 1 else 's were'} left for the photo sorter."
        if warning:
            msg += " " + theme.span(warning, "trash")
        if any("library folder" in p for m in plan.moves for p in m.problems):
            msg += " Some drives have no library folder yet: set one in Settings."
        self.status.setText(msg)
        self.preview.apply_btn.setEnabled(bool(plan.active()))

    def _options_changed(self) -> None:
        self.config.move_subtitles = self.opt_subs.isChecked()
        self.config.remove_empty_folders = self.opt_dirs.isChecked()
        self.config.clean_junk = self.opt_junk.isChecked()
        self.config.save()
        model = self.preview.model
        if model is None or not model.plan.meta.get("items"):
            return
        renamer.rebuild(model.plan, self.drives_panel.drives, self.config)
        self._set_plan(model.plan)
        self.status.setText("Preview updated.")

    def add_subtitles(self) -> None:
        from .subtitles_dialog import SubtitlesDialog

        dlg = SubtitlesDialog(self.drives_panel, self.config, self.open_settings, self)
        dlg.exec()
        if dlg.applied_batch is not None:
            self.applied.emit()

    def change_match(self, row: int | None = None) -> None:
        if row is None or isinstance(row, bool):
            row = self.matches.current_plan_row() if self.views.currentWidget() is self.matches \
                else self.preview.current_row()
        if row is None:
            self.status.setText("Select a row first, then Change match.")
            return
        plan = self.preview.model.plan
        move = plan.moves[row]
        if "item" not in move.info:
            return
        if not self.config.tmdb_key():
            QMessageBox.information(self, "TMDB key needed", "Add your TMDB API key in Settings first.")
            return
        dlg = MatchDialog(move, self.config, self)
        if dlg.exec() != QDialog.Accepted or dlg.chosen is None:
            return
        from ..core.media import tmdb as tmdb_mod
        from ..core.media.tmdb import TMDBError

        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            t = tmdb_mod.client_for(self.config)
            try:
                dlg.chosen.poster_file = t.poster(dlg.chosen.poster_path)
                rows = renamer.rematch(plan, row, dlg.chosen, t, self.drives_panel.drives, self.config,
                                       whole_show=dlg.whole_show.isChecked())
            finally:
                t.close()
        except TMDBError as exc:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "TMDB", str(exc))
            return
        QGuiApplication.restoreOverrideCursor()
        self._set_plan(plan)
        self.status.setText(f"Updated {len(rows)} file{'s' if len(rows) != 1 else ''}.")

    def apply(self, plan: Plan) -> None:
        renamer.prepare_apply(plan)
        active = plan.active()
        n = len(active)
        folders = source_folders(active)
        lines = "\n".join(f"   {count:>4}  {folder}" for folder, count in folders[:8])
        if len(folders) > 8:
            lines += f"\n   … and {len(folders) - 8} more folders"
        if QMessageBox.question(
                self, "Rename & move",
                f"Rename and move {n} file{'s' if n != 1 else ''} now?\n\nFrom:\n{lines}\n\n"
                "Check these are your video folders. You can undo the whole batch from History.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.control = ScanControl()
        job = ApplyJob(plan, self.control)
        job.signals.progress.connect(lambda i, n, p: self._progress("Renaming", i, n, p))
        job.signals.finished.connect(self._applied)
        job.signals.failed.connect(lambda tb: self._failed(tb, "review"))
        self._job = job
        self._busy(True)
        self.stage.emit("apply")
        QThreadPool.globalInstance().start(job)

    def _applied(self, report) -> None:
        self._busy(False)
        moved = report.done - len(report.trashed)
        msg = f"Renamed {moved} file{'s' if moved != 1 else ''}"
        if report.trashed:
            msg += f", {len(report.trashed)} junk file{'s' if len(report.trashed) != 1 else ''} to the Trash"
        if report.removed_dirs:
            msg += f", {len(report.removed_dirs)} empty folder{'s' if len(report.removed_dirs) != 1 else ''} removed"
        msg += ". Undo any time from History."
        if report.failed:
            msg += f" {len(report.failed)} left alone: " + "; ".join(
                f"{p.split('/')[-1]}: {why}" for p, why in report.failed[:5])
        self._set_plan(None)
        self.status.setText(msg)
        self.last_report, self.last_message = report, msg
        self.applied.emit()
        self.stage.emit("done")
