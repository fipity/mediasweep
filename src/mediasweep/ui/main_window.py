"""Main window: a sidebar of pages (Home, the tools, History, Settings); the drives panel is shared
by the tool pages; the duplicate scan bar sits at the bottom of the Duplicates page."""

from __future__ import annotations

import html
import os

from PySide6.QtCore import QByteArray, QEasingCurve, QPropertyAnimation, Qt, QThreadPool, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QLineEdit, QMenu, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
    QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)

from .. import __version__
from ..core.config import Config
from ..core.drives import Drive
from ..core.dupes.rules import LastCopyError
from ..core.dupes.trash_runner import plan_trash, recover_interrupted
from ..core.eta import Eta
from ..core.history import History
from ..core.scanner import ScanControl
from ..core.scanstats import StatsStore, summarise
from . import errors, theme, widgets
from .drives_panel import DrivesPanel
from .dupes_view import ExactDupesView
from .fmt import human_size
from .history_view import HistoryView
from .progress import show as show_progress
from .sidebar import PAGES, Sidebar
from .trash_dialog import ConfirmTrashDialog, TrashDoneDialog, plural, size_or_dash
from .icons import icon
from . import ui_state
from .drops import DropZone
from .toast import Toaster
from .wizard import APPLY, CHOOSE, DONE, REVIEW, SCAN, TidyBar, ToolWizard
from .workers import DuplicateScanJob, TrashJob

SCAN_HINT = "Scanning only reads your files. Nothing changes until you've reviewed what will happen and said yes."


class MainWindow(QMainWindow):
    def __init__(self, config: Config | None = None):
        super().__init__()
        self.config = config or Config.load()
        self.setWindowTitle("mediasweep")
        self.resize(1280, 820)
        self.setMinimumSize(960, 600)
        self.pool = QThreadPool.globalInstance()
        self.control: ScanControl | None = None
        self.job: DuplicateScanJob | None = None
        self.scanned_drives: set[str] = set()
        self._scan_roots: list[str] = []
        self.history = History()
        self.stats = StatsStore()
        theme.manager().changed.connect(self._theme_changed)

        self.drives_panel = DrivesPanel(self.config)
        self.exact = ExactDupesView()
        self.similar = ExactDupesView(kind="similar")
        self.versions = ExactDupesView(kind="versions")
        self.dup_views = [self.exact, self.similar, self.versions]
        for v in self.dup_views:
            v.trash_requested.connect(lambda v=v: self.trash_selected(v))
        self.history_view = HistoryView(self.history)
        self.history_view.restored.connect(self._restored)
        self.drives_panel.drives_changed.connect(self._on_drives_changed)

        dup_tabs = QTabWidget()
        dup_tabs.addTab(self.exact, "Exact duplicates")
        dup_tabs.addTab(self.similar, "Similar photos")
        dup_tabs.addTab(self.versions, "Same movie, different quality")
        self.dup_tabs = dup_tabs
        self.opt_similar = QCheckBox("Similar photos")
        self.opt_similar.setToolTip("Also look for the same picture resized, re-saved or shot twice in a row")
        self.opt_similar.setChecked(self.config.find_similar_photos)
        self.opt_versions = QCheckBox("Movie versions")
        self.opt_versions.setToolTip("Also look for the same movie or episode in different quality")
        self.opt_versions.setChecked(self.config.find_movie_versions)
        for cb in (self.opt_similar, self.opt_versions):
            cb.toggled.connect(self._save_dup_options)

        from .photos_view import PhotosView
        from .renamer_view import RenamerView

        self.renamer = RenamerView(self.drives_panel, self.config, self.open_settings)
        self.renamer.applied.connect(self._batch_applied)
        self.photos = PhotosView(self.drives_panel, self.config, self.open_settings)
        self.photos.applied.connect(self._batch_applied)

        # Duplicates wizard: options + Scan on Choose, the three result tabs on Review
        self.scan_btn = widgets.button("Scan for duplicates", "big", "scan-search")
        self.scan_btn.clicked.connect(lambda: self.start_scan())
        self.status = QLabel("Ready. Tick drives or folders, then scan.")
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.status.setMinimumWidth(100)
        self.status.setWordWrap(True)
        theme.set_role(self.status, "muted")
        dup_opts = QWidget()
        ol = QVBoxLayout(dup_opts)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.addWidget(widgets.label("Exact copies are always found (same contents, byte for byte). Also look for:",
                                   "muted", wrap=True))
        ol.addWidget(self.opt_similar)
        ol.addWidget(self.opt_versions)
        self.dup_wizard = ToolWizard(["Choose", "Scan", "Review", "Trash", "Done"], dup_opts, [self.scan_btn],
                                     dup_tabs, SCAN_HINT, review_status=self.status)
        self.pause_btn = self.dup_wizard.progress.pause_btn
        self.pause_btn.clicked.connect(self.toggle_pause)
        self.cancel_btn = self.dup_wizard.progress.cancel_btn
        self.cancel_btn.clicked.connect(self.cancel_scan)
        self.eta = Eta()
        self.bar = self.dup_wizard.progress.bar
        self._set_scanning(False)

        self.movie_wizard = ToolWizard(["Choose", "Find", "Review", "Rename", "Done"], self.renamer.options,
                                       [self.renamer.find_btn], self.renamer, SCAN_HINT)
        self.photo_wizard = ToolWizard(["Choose", "Find", "Review", "Sort", "Done"], self.photos.options,
                                       [self.photos.find_btn, self.photos.phone_btn], self.photos, SCAN_HINT)
        from .files_view import HINT as FILES_HINT, MoveView

        self.files = MoveView(lambda: self.drives_panel.drives)
        self.files_wizard = ToolWizard(["Choose", "Look", "Review", "Move", "Done"], self.files.options,
                                       [self.files.find_btn], self.files, FILES_HINT)
        self.files_wizard.slot.addWidget(self.files.where)
        self.files_wizard.back_btn.setText(" Choose other folders")
        self._wire(self.renamer, self.movie_wizard)
        self._wire(self.photos, self.photo_wizard)
        self._wire(self.files, self.files_wizard)
        self.files.applied.connect(self.history_view.reload)

        # Pages
        self.sidebar = Sidebar()
        self.sidebar.page_selected.connect(self.show_page)
        self.stack = QStackedWidget()
        self.pages: dict[str, QWidget] = {}
        self.source_slots: dict[str, QVBoxLayout] = {}
        self.tidy: dict | None = None      # "Tidy this drive" in progress: {"drive", "step"}
        self.tidy_bars: list[TidyBar] = []
        from .home import HomePage
        from .settings_page import SettingsPage

        self.home = HomePage(self)
        self._add_page("home", self.home)
        hdr = widgets.PageHeader("Duplicates", "Exact copies, similar photos and the same movie in different quality. "
                                 "What you trash goes to the drive's own Trash and can be put back.")
        self._add_page("duplicates", self._tool_page(hdr, self.dup_wizard))
        self._add_page("movies", self._tool_page(widgets.PageHeader(
            "Movies & TV", "Find movies and episodes, look them up on TMDB and rename them into Plex/Jellyfin "
            "folders."), self.movie_wizard))
        self._add_page("photos", self._tool_page(widgets.PageHeader(
            "Photos & Videos", "Sort your own photos and videos into event folders named after where they were "
            "taken, or import them from a phone."), self.photo_wizard))
        files_hdr = widgets.PageHeader("Files", "Move everything in one folder into another, on the same drive or "
                                       "another one. Copies are checked before an original goes to the Trash.")
        subs = widgets.button("Add subtitles to videos…", "", "subtitles")
        subs.setToolTip("Find subtitles for your movies and episodes (your own files first, then OpenSubtitles.com) "
                        "and put them inside the video file.")
        subs.clicked.connect(self.renamer.add_subtitles)
        files_hdr.actions.addWidget(subs)
        self._add_page("files", self._tool_page(files_hdr, self.files_wizard, drives=False))
        self._add_page("history", self._plain_page(widgets.PageHeader(
            "History", "Every change mediasweep made. Undo a whole batch or single files; nothing is overwritten."),
            self.history_view))
        self.settings_page = SettingsPage(self.config, lambda: self.drives_panel.drives, self._about)
        self.settings_page.saved.connect(self.photos.refresh_settings)
        self._add_page("settings", self.settings_page)
        self.drop_zones = {
            "home": DropZone(self.pages["home"], "Drop to look for duplicates in these folders", self.scan_folders),
            "duplicates": DropZone(self.pages["duplicates"], "Drop to look for duplicates in these folders",
                                   self.scan_folders),
            "movies": DropZone(self.pages["movies"], "Drop to look for movies & TV in these folders",
                               lambda f: self._drop_on("movies", self.renamer.find, f)),
            "photos": DropZone(self.pages["photos"], "Drop to sort the photos & videos in these folders",
                               lambda f: self._drop_on("photos", self.photos.find, f)),
            "files": DropZone(self.pages["files"], "Drop a folder to move the files in it", self._drop_on_files),
        }

        central = QWidget()
        central.setProperty("surface", "page")
        central.setAttribute(Qt.WA_StyledBackground, True)
        lay = QHBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.sidebar)
        lay.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        for i, (key, *_rest) in enumerate(PAGES, 1):
            sc = QShortcut(QKeySequence(f"Ctrl+{i}"), self)
            sc.activated.connect(lambda k=key: self.show_page(k))
        for keys, fn in (("Ctrl+Q", self.close), ("Ctrl+,", lambda: self.show_page("settings")),
                         ("Ctrl+O", self.home.choose_folder), ("Ctrl+Z", self.undo_last),
                         ("Ctrl+F", self.focus_filter), ("Ctrl+B", self.sidebar.toggle),
                         ("F1", self.show_shortcuts), ("Ctrl+?", self.show_shortcuts)):
            QShortcut(QKeySequence(keys), self).activated.connect(fn)
        self.sidebar.menu_btn.setMenu(self._main_menu())
        self.toaster = Toaster(self)

        self._badge_timer = QTimer(self)
        self._badge_timer.timeout.connect(self.update_badges)
        self._badge_timer.start(1000)
        self._fade = None

        self._on_drives_changed(self.drives_panel.drives)  # also tidies up any interrupted batch
        self.show_page("home", animate=False)

    # Pages ----------------------------------------------------------------------

    def _add_page(self, key: str, page: QWidget) -> None:
        page.setProperty("surface", "page")
        page.setAttribute(Qt.WA_StyledBackground, True)
        self.pages[key] = page
        self.stack.addWidget(page)

    def _plain_page(self, header: QWidget, body: QWidget) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(theme.SPACE["xxl"], theme.SPACE["xl"], theme.SPACE["xl"], theme.SPACE["l"])
        lay.setSpacing(theme.SPACE["l"])
        lay.addWidget(header)
        lay.addWidget(body, 1)
        return page

    TIDY = [("duplicates", "Duplicates"), ("movies", "Movies & TV"), ("photos", "Photos & Videos")]

    def _tool_page(self, header: QWidget, wizard: ToolWizard, drives: bool = True) -> QWidget:
        """Header on top, then the tool's steps; the shared 'drives and folders' panel sits in step 1."""
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(theme.SPACE["xxl"], theme.SPACE["xl"], theme.SPACE["xl"], theme.SPACE["l"])
        lay.setSpacing(theme.SPACE["l"])
        lay.addWidget(header)
        if drives:   # the tools "Tidy this drive" walks through
            bar = TidyBar()
            bar.next_btn.clicked.connect(self.tidy_next)
            bar.stop_btn.clicked.connect(self.tidy_stop)
            self.tidy_bars.append(bar)
            lay.addWidget(bar)
        lay.addWidget(wizard, 1)
        if drives:
            self.source_slots[id(page)] = wizard.slot
        return page

    def current_page(self) -> str:
        w = self.stack.currentWidget()
        return next(k for k, p in self.pages.items() if p is w)

    def show_page(self, key: str, animate: bool = True) -> None:
        page = self.pages[key]
        slot = self.source_slots.get(id(page))
        if slot is not None and self.drives_panel.parent() is not slot.parentWidget():
            slot.addWidget(self.drives_panel)  # one drives panel, shared by the tool pages
            self.drives_panel.show()
        if key == "settings" and (self.settings_page.dialog is None or self.stack.currentWidget() is not page):
            self.settings_page.load()
        if key == "history":
            self.history_view.reload()
        if key == "home":
            self.home.refresh()
        self.update_badges()
        same = self.stack.currentWidget() is page
        self.stack.setCurrentWidget(page)
        self.sidebar.select(key)
        if not same and not self.sidebar.hasFocus() and not any(b.hasFocus() for b in self.sidebar.buttons.values()):
            for view in page.findChildren(QAbstractItemView):  # start on the page's first visible list
                if view.isVisibleTo(page):
                    view.setFocus(Qt.OtherFocusReason)
                    break
        ms = theme.manager().ms("page") if animate and not same else 0
        if ms:
            effect = QGraphicsOpacityEffect(page)
            page.setGraphicsEffect(effect)
            anim = QPropertyAnimation(effect, b"opacity", self)
            anim.setDuration(ms)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            anim.finished.connect(lambda p=page: p.setGraphicsEffect(None))  # no lasting cost
            anim.start()
            self._fade = anim

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        narrow = self.width() < theme.COMPACT_BELOW
        if not self.sidebar.user_compact and self.sidebar.compact != narrow:
            self.sidebar.set_compact(narrow)

    def pending_counts(self) -> dict[str, int]:
        dups = sum(len(v.result.groups) for v in self.dup_views if v.result is not None)
        out = {"duplicates": dups}
        for key, view in (("movies", self.renamer), ("photos", self.photos)):
            model = view.preview.model
            out[key] = len(model.plan.active()) if model is not None else 0
        return out

    def pending_total(self) -> int:
        c = self.pending_counts()
        return c["movies"] + c["photos"]

    def update_badges(self) -> None:
        for key, n in self.pending_counts().items():
            self.sidebar.set_badge(key, n)

    def _theme_changed(self) -> None:
        if self.current_page() == "home":
            self.home.refresh()

    # Wizards ----------------------------------------------------------------------

    def _wire(self, view, wiz: ToolWizard) -> None:
        """Movies & TV and Photos & Videos tell their wizard which step they are on."""
        view.said.connect(wiz.choose.say)
        view.progressed.connect(lambda phase, done, total, path: wiz.progress.report(
            phase, done, total, f"{done:,} of {total:,}" if total else (f"{done:,}" if done else ""), path))
        view.stage.connect(lambda step: self._view_stage(view, wiz, step))
        wiz.progress.cancel_btn.clicked.connect(view.cancel)

    def _view_stage(self, view, wiz: ToolWizard, step: str) -> None:
        phone = getattr(view, "phone", None)
        if step == "scan":
            title = (f"Reading {phone.name}" if phone else "Looking for photos & videos") \
                if view is self.photos else ("Looking at the files" if view is self.files else "Looking for movies & TV")
            wiz.progress.start(title, "smartphone" if phone else "scan-search",
                               safe="Nothing on your drives changes while this runs." if not phone
                               else "Nothing on the phone is changed.")
            wiz.go(SCAN)
        elif step == "review":
            wiz.has_results = True
            wiz.go(REVIEW)
        elif step == "choose":
            wiz.go(CHOOSE)
        elif step == "apply":
            if view is self.photos:
                title, icon_name = ("Copying from the phone", "smartphone") if phone else ("Sorting", "folder-tree")
            elif view is self.files:
                title, icon_name = "Moving files", "folder-input"
            else:
                title, icon_name = "Renaming & moving", "clapperboard"
            wiz.progress.start(title, icon_name, safe="Every step is written to History first, so it can be undone.")
            wiz.go(APPLY)
        elif step == "done":
            report, msg = view.last_report, view.last_message
            head, _, rest = msg.partition(". ")
            wiz.has_results = False
            tidy = self._tidy_action() if wiz is not self.files_wizard else []
            wiz.done.show_result(head.rstrip("."), rest, [
                ("Undo", "", "undo-2", lambda: self._undo_from(wiz, report.batch_id)),
                ("See in History", "flat", "history", lambda: self.show_page("history")),
                ("Start again", "" if tidy else "primary", "", lambda: wiz.go(CHOOSE)),
            ] + tidy, ok=not report.failed)
            wiz.go(DONE)

    def _undo_from(self, wiz: ToolWizard, batch_id: int) -> None:
        if QMessageBox.question(self, "Undo", "Put everything from this change back where it was?",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.undo_batch(batch_id)
        wiz.go(CHOOSE)
        wiz.choose.say("Undone. Everything from that change is back where it was; History has the details.")

    # Home actions ---------------------------------------------------------------

    def tidy_drive(self, drive: Drive) -> None:
        """Duplicates, then Movies & TV, then Photos & Videos, all on this drive. Each step is the tool's own
        page with its own preview; a bar on top says where you are and goes on to the next tool."""
        self.tidy = {"drive": drive, "step": 0}
        self._tidy_run()

    def tidy_next(self) -> None:
        if self.tidy is None:
            return
        self.tidy["step"] += 1
        if self.tidy["step"] >= len(self.TIDY):
            name = self.tidy["drive"].display_name
            self.tidy_stop()
            self.show_page("home")
            self.toast(f"Finished tidying {name}. Everything you changed is in History and can be undone.", "ok",
                       ("History", lambda: self.show_page("history")))
            return
        self._tidy_run()

    def tidy_stop(self) -> None:
        self.tidy = None
        self._tidy_bars()

    def _tidy_run(self) -> None:
        key = self.TIDY[self.tidy["step"]][0]
        self._tidy_bars()
        self.drive_tool(key, self.tidy["drive"])

    def _tidy_bars(self) -> None:
        t = self.tidy
        for bar in self.tidy_bars:
            bar.setVisible(t is not None)
            if t is None:
                continue
            i = t["step"]
            bar.text.setText(f"Tidying <b>{html.escape(t['drive'].display_name)}</b> · step {i + 1} of "
                             f"{len(self.TIDY)}: {self.TIDY[i][1]}. Skip what you don't need.")
            last = i + 1 >= len(self.TIDY)
            bar.next_btn.setText(" Finish" if last else f" Next: {self.TIDY[i + 1][1]}".replace("&", "&&"))
            bar.next_btn.setIcon(icon("check" if last else "arrow-right", "on_accent"))

    def _tidy_action(self) -> list:
        """A Done panel's "go on" button while tidying."""
        if self.tidy is None:
            return []
        i = self.tidy["step"]
        text = "Finish tidying" if i + 1 >= len(self.TIDY) else f"Next: {self.TIDY[i + 1][1]}"
        return [(text, "primary", "arrow-right", self.tidy_next)]

    def drive_tool(self, key: str, drive: Drive) -> None:
        if key == "duplicates":
            self.show_page("duplicates")
            self.start_scan([drive.mountpoint])
        elif key == "movies":
            self.show_page("movies")
            self.renamer.find([drive.mountpoint])
        elif key == "photos":
            self.show_page("photos")
            self.photos.find([drive.mountpoint])

    def _drop_on(self, key: str, find, folders: list[str]) -> None:
        self.show_page(key)
        find(folders)

    def _drop_on_files(self, folders: list[str]) -> None:
        self.show_page("files")
        if self.files_wizard.busy:
            return
        self.files.src.set_path(folders[0])
        if len(folders) > 1:
            self.files.dst.set_path(folders[1])   # two folders: the second is where they go
        self.files_wizard.go(CHOOSE)
        self.files_wizard.choose.say("")

    def scan_folders(self, folders: list[str]) -> None:
        self.show_page("duplicates")
        self.start_scan(folders)

    def undo_batch(self, batch_id: int) -> None:
        self.history_view.reload()
        self.history_view.undo(batch_id)
        self.home.refresh()

    def _batch_applied(self) -> None:
        self.history_view.reload()
        self.home.refresh()

    def _restored(self) -> None:
        self.status.setText("Undone. Scan again to see the files among the duplicates.")
        self.toast("Undone. Everything from that change is back where it was; History has the details.", "ok")
        self.home.refresh()

    # Scanning -----------------------------------------------------------------

    def _set_scanning(self, on: bool) -> None:
        self.scan_btn.setEnabled(not on)
        self.pause_btn.setEnabled(on)
        self.cancel_btn.setEnabled(on)
        self.pause_btn.setText("Pause")
        self.bar.setRange(0, 0 if on else 1)
        self.eta.reset()

    def start_scan(self, roots: list[str] | None = None) -> None:
        if self.control and not self.scan_btn.isEnabled():
            return  # already busy
        roots = roots or self.drives_panel.selected_roots()
        if not roots:
            self.status.setText("Tick at least one drive or folder to scan.")
            self.dup_wizard.go(CHOOSE)
            self.dup_wizard.choose.say("Tick at least one drive or folder to scan.")
            return
        drives = self.drives_panel.drives
        self.scanned_drives = {d.uuid for d in drives if any(
            r == d.mountpoint or r.startswith(d.mountpoint.rstrip("/") + "/") for r in roots)}
        self._scan_roots = list(roots)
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
        self.dup_wizard.progress.start("Looking for duplicates", "scan-search", can_pause=True,
                                       safe="Scanning only reads your files.")
        self.dup_wizard.go(SCAN)
        self.pool.start(self.job)

    def toggle_pause(self) -> None:
        if not self.control:
            return
        if self.control.paused:
            self.control.resume()
            self.eta.resume()
            self.dup_wizard.progress.paused(False)
        else:
            self.control.pause()
            self.eta.pause()
            self.dup_wizard.progress.paused(True)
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
        self.dup_wizard.progress.show_text(phase, what, left, current)

    def _on_finished(self, scan_res, dup_res) -> None:
        self._set_scanning(False)
        for v in self.dup_views:
            v.set_drives(self.drives_panel.drives)
        self.exact.set_result(dup_res)
        try:
            self.stats.update(summarise(scan_res.entries, dup_res.groups, self._scan_roots, self.drives_panel.drives,
                                        skip=set(dup_res.stale_drives)))
        except OSError:
            pass  # the dashboard numbers are a nicety; never let them break a scan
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
        self.dup_wizard.has_results = True
        self.dup_wizard.go(REVIEW)

    def _on_cancelled(self) -> None:
        self._set_scanning(False)
        self.status.setText("Scan cancelled. Nothing was changed.")
        self.dup_wizard.go(CHOOSE)
        self.dup_wizard.choose.say("Scan cancelled. Nothing was changed.")

    def _on_failed(self, tb: str) -> None:
        w = self.dup_wizard
        scanning = w.step == SCAN
        self._set_scanning(False)
        if w.step in (SCAN, APPLY):
            w.go(REVIEW if w.step == APPLY else CHOOSE)
        self.status.setText("Something went wrong. Anything that was changed is listed in History.")
        self.history_view.reload()
        errors.show_failure(tb, "scanning for duplicates" if scanning else "moving duplicates to the Trash", self)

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
        job.signals.progress.connect(self._trash_progress)
        job.signals.finished.connect(self._on_trash_finished)
        job.signals.failed.connect(self._on_failed)
        self._trash_job = job
        self._set_scanning(True)
        view.trash_btn.setEnabled(False)
        self.dup_wizard.progress.start("Moving to the Trash", "trash-2", safe=(
            "Each file and the copy you keep are checked again just before it moves. Nothing is deleted."))
        self.dup_wizard.go(APPLY)
        self.pool.start(job)

    def _trash_progress(self, done: int, total: int, path: str) -> None:
        left = show_progress(self.bar, self.eta, "trash", done, total)
        self.status.setText(f"Moving to Trash: {done:,} of {total:,}{left} · {path}")
        self.dup_wizard.progress.show_text("Moving to the Trash", f"{done:,} of {total:,} files", left, path)

    def _on_trash_finished(self, report) -> None:
        self._set_scanning(False)
        for v in self.dup_views:  # a file can show up in more than one tab
            v.remove_paths(report.trashed_paths)
        self.history_view.reload()
        self.home.refresh()
        msg = f"Moved {plural(report.trashed, 'file')} to the Trash ({human_size(report.freed)} freed once emptied)."
        if report.cancelled:
            msg = "Stopped. " + msg
        if report.skipped:
            msg += f" {len(report.skipped)} left alone; see History."
        self.status.setText(msg + " Undo any time from History.")
        self._trash_done(report)

    def _trash_done(self, report) -> None:
        """Step 5 of Duplicates: what moved, the space each drive gets back once its Trash is emptied, Undo."""
        w = self.dup_wizard
        left = sum(len(v.result.groups) for v in self.dup_views if v.result is not None)
        n = report.trashed
        title = ("Stopped part-way. " if report.cancelled else "") + f"Moved {plural(n, 'file')} to the Trash"
        body = (f"<b>{human_size(report.freed)}</b> comes back once you empty the Trash. Until then everything can "
                "be put back; mediasweep never empties the Trash for you.")
        extra: list[QWidget] = []
        rows = sorted(report.space.values(), key=lambda s: s.name.lower())
        if rows:
            grid_host = QWidget()
            grid = QGridLayout(grid_host)
            grid.setContentsMargins(0, theme.SPACE["s"], 0, 0)
            grid.setHorizontalSpacing(theme.SPACE["l"])
            for col, head in enumerate(("Drive", "Moved", "Free now", "Free once emptied")):
                grid.addWidget(widgets.label(head, "small"), 0, col)
            for r, sp in enumerate(rows, 1):
                grid.addWidget(widgets.label(sp.name, ""), r, 0)
                grid.addWidget(widgets.label(f"{plural(sp.files, 'file')}, {human_size(sp.freed)}", ""), r, 1)
                grid.addWidget(widgets.label(size_or_dash(sp.free_now), "muted"), r, 2)
                grid.addWidget(widgets.label(size_or_dash(sp.free_after_empty), "keep"), r, 3)
            grid.setColumnStretch(4, 1)
            extra.append(grid_host)
        if report.skipped:
            extra.append(widgets.label(f"{plural(len(report.skipped), 'file')} left alone, for safety. "
                                       "Details lists them and why.", "review", wrap=True))
        actions = [("Undo", "", "undo-2", lambda: self._undo_from(w, report.batch_id)),
                   ("Open Trash", "", "trash-2", lambda: QDesktopServices.openUrl(QUrl("trash:///")))]
        if report.skipped:
            actions.append(("Details…", "flat", "", lambda: self._trash_details(report)))
        actions.append(("See in History", "flat", "history", lambda: self.show_page("history")))
        if left:
            actions.append((f"Review the rest ({left})", "primary", "", lambda: w.go(REVIEW)))
        else:
            actions.append(("Scan again", "primary", "scan-search", lambda: w.go(CHOOSE)))
        w.has_results = bool(left)
        self.update_badges()
        if self.tidy is not None:
            actions = [(t, "" if k == "primary" else k, i, f) for t, k, i, f in actions] + self._tidy_action()
        w.done.show_result(title, body, actions, ok=not report.skipped, extra=extra)
        w.go(DONE)

    def _trash_details(self, report) -> None:
        self._done_dialog = TrashDoneDialog(report, self)
        self._done_dialog.open()

    def _main_menu(self) -> QMenu:
        m = QMenu(self)
        for item in (
                ("Scan a folder for duplicates…", "folder-open", "Ctrl+O", self.home.choose_folder),
                ("Add subtitles to videos…", "subtitles", "", self.renamer.add_subtitles),
                ("Undo the last change…", "undo-2", "Ctrl+Z", self.undo_last),
                None,
                ("Keyboard shortcuts", "keyboard", "F1", self.show_shortcuts),
                ("Settings", "settings", "Ctrl+,", lambda: self.show_page("settings")),
                ("About mediasweep", "info", "", self._about),
                ("Open error log folder", "file-text", "", errors.open_log_folder),
                None,
                ("Quit", "x", "Ctrl+Q", self.close)):
            if item is None:
                m.addSeparator()
                continue
            text, icon_name, keys, fn = item
            a = m.addAction(icon(icon_name, "text"), text, fn)
            if keys:
                a.setShortcut(QKeySequence(keys))
                a.setShortcutContext(Qt.WidgetShortcut)   # shown in the menu; the window's QShortcuts do the work
        return m

    def toast(self, text: str, kind: str = "info", action=None) -> None:
        self.toaster.show(text, kind, action)

    def show_shortcuts(self) -> None:
        from .shortcuts import ShortcutsDialog

        self._shortcuts = ShortcutsDialog(self)
        self._shortcuts.open()

    def last_batch(self):
        """The newest change that can still be undone, or None."""
        return next((b for b in self.history.batches() if b.status in ("done", "partly done", "partly restored")),
                    None)

    def undo_last(self) -> None:
        b = self.last_batch()
        if b is None:
            self.toast("Nothing to undo: every change so far has been undone, or nothing has been changed yet.")
            return
        if QMessageBox.question(
                self, "Undo", f"Undo “{b.title}” ({b.count:,} files)?\n\nEverything goes back where it was. "
                "Files you've changed since are left alone.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.undo_batch(b.id)

    def focus_filter(self) -> None:
        """Ctrl+F: the filter box of the list on this page."""
        page = self.stack.currentWidget()
        boxes = [w for w in page.findChildren(QLineEdit) if w.isVisibleTo(page)
                 and "filter" in (w.placeholderText() + w.accessibleName()).casefold()]
        if boxes:
            boxes[0].setFocus(Qt.ShortcutFocusReason)
            boxes[0].selectAll()

    def open_settings(self) -> None:
        self.show_page("settings")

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

    # Remembered state ---------------------------------------------------------

    def save_state(self) -> None:
        st = ui_state.load()
        st.update({
            "geometry": bytes(self.saveGeometry().toHex()).decode(),
            "page": self.current_page() if self.current_page() != "settings" else "home",
            "sidebar_compact": self.sidebar.user_compact,
            "dup_tab": self.dup_tabs.currentIndex(),
            "dup_mode": self.exact.mode(),
            "movies_view": self.renamer.switch.value(),
            "photos_tab": self.photos.tabs.currentIndex(),
            "files_from": self.files.src.path,
            "files_into": self.files.dst.path,
        })
        try:
            ui_state.save(st)
        except OSError:
            pass   # nice to have: never stop the window closing

    def restore_state(self) -> dict:
        """Called by app.py before the window shows (tests start from a fresh window)."""
        st = ui_state.load()
        geo = st.get("geometry")
        if isinstance(geo, str) and geo:
            self.restoreGeometry(QByteArray.fromHex(geo.encode()))
        if st.get("sidebar_compact"):
            self.sidebar.toggle()
        for view in (self.exact, self.similar, self.versions):
            if st.get("dup_mode") in ("cards", "list"):
                view.set_mode(st["dup_mode"])
        if isinstance(st.get("dup_tab"), int) and 0 <= st["dup_tab"] < self.dup_tabs.count():
            self.dup_tabs.setCurrentIndex(st["dup_tab"])
        if st.get("movies_view") in ("matches", "tree", "files"):
            self.renamer.show_view(st["movies_view"])
        if isinstance(st.get("photos_tab"), int) and 0 <= st["photos_tab"] < self.photos.tabs.count():
            self.photos.tabs.setCurrentIndex(st["photos_tab"])
        for picker, key in ((self.files.src, "files_from"), (self.files.dst, "files_into")):
            if isinstance(st.get(key), str) and os.path.isdir(st[key]):
                picker.set_path(st[key])
        if st.get("page") in self.pages:
            self.show_page(st["page"], animate=False)
        return st

    def show_welcome(self) -> None:
        from .welcome import WelcomeDialog

        dlg = WelcomeDialog(self)
        dlg.start.connect(lambda key: key and self.show_page(key))
        dlg.finished.connect(lambda _r: self._welcomed())
        self._welcome = dlg
        dlg.open()

    def _welcomed(self) -> None:
        st = ui_state.load()
        st["welcome_seen"] = True
        try:
            ui_state.save(st)
        except OSError:
            pass

    def closeEvent(self, event) -> None:
        self.save_state()
        if self.control:
            self.control.cancel()
        self.pool.waitForDone(5000)
        try:
            theme.manager().changed.disconnect(self._theme_changed)
        except (RuntimeError, TypeError):
            pass
        self._badge_timer.stop()
        self.drives_panel._timer.stop()  # no mount polling once the window (and its history) is gone
        self.history.close()
        super().closeEvent(event)
