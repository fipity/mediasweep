"""Main window: a sidebar of pages (Home, the tools, History, Settings); the drives panel is shared
by the tool pages; the duplicate scan bar sits at the bottom of the Duplicates page."""

from __future__ import annotations

import os
import traceback

from PySide6.QtCore import QByteArray, QEasingCurve, QPropertyAnimation, Qt, QThreadPool, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
    QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)

from ..core.config import Config
from ..core import applog
from ..core.dupes import similar_videos
from ..core.drives import Drive
from ..core.dupes.trash_runner import recover_interrupted
from ..core.eta import Eta
from ..core.history import History
from ..core.scanner import ScanControl
from ..core.scanstats import StatsStore
from . import errors, theme, widgets
from .drives_panel import DrivesPanel
from .dupes_view import ExactDupesView
from .history_view import HistoryView
from .main_dupes import DuplicatesMixin
from .main_menu import MenuMixin
from .main_tidy import TidyMixin
from .sidebar import PAGES, Sidebar
from . import ui_state
from .drops import DropZone
from .toast import Toaster
from .wizard import APPLY, CHOOSE, DONE, REVIEW, SCAN, TidyBar, ToolWizard
from .workers import DuplicateScanJob

SCAN_HINT = "Scanning only reads your files. Nothing changes until you've reviewed what will happen and said yes."


class MainWindow(DuplicatesMixin, TidyMixin, MenuMixin, QMainWindow):
    """Pages, wizards, drops, drives and remembered state live here; the duplicate scan/trash flow is in
    main_dupes, Tidy this drive in main_tidy, the main menu and its actions in main_menu."""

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
        dup_tabs.addTab(self.similar, "Similar photos && videos")
        dup_tabs.addTab(self.versions, "Same movie, different quality")
        self.dup_tabs = dup_tabs
        self.opt_similar = QCheckBox("Similar photos")
        self.opt_similar.setToolTip("Also look for the same picture resized, re-saved or shot twice in a row")
        self.opt_similar.setChecked(self.config.find_similar_photos)
        self.opt_versions = QCheckBox("Movie versions")
        self.opt_versions.setToolTip("Also look for the same movie or episode in different quality")
        self.opt_versions.setChecked(self.config.find_movie_versions)
        self.opt_videos = QCheckBox("Similar videos")
        if similar_videos.available():
            self.opt_videos.setToolTip(
                "Also look for the same video re-encoded or resized, e.g. a phone's original and the copy sent "
                "through a chat app.\nThe first scan of many videos takes a while (a few frames of each are "
                "compared); later scans reuse what was learned.")
            self.opt_videos.setChecked(self.config.find_similar_videos)
        else:
            self.opt_videos.setEnabled(False)
            self.opt_videos.setToolTip("Needs ffmpeg. Install it with: sudo apt install ffmpeg")
            self.opt_videos.setText("Similar videos (needs ffmpeg)")
        for cb in (self.opt_similar, self.opt_videos, self.opt_versions):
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
        ol.addWidget(self.opt_videos)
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
        from .empty_view import HINT as EMPTY_HINT, EmptyFoldersView

        self.empty = EmptyFoldersView(self.drives_panel, self.config)
        self.empty.applied.connect(self._batch_applied)
        self.empty_wizard = ToolWizard(["Choose", "Look", "Review", "Remove", "Done"], self.empty.options,
                                       [self.empty.find_btn], self.empty, EMPTY_HINT)
        self._wire(self.empty, self.empty_wizard)
        from .space_view import HINT as SPACE_HINT, SpaceView

        self.space = SpaceView(self.drives_panel, self.config)
        self.space.applied.connect(self._batch_applied)
        self.space_wizard = ToolWizard(["Choose", "Look", "Review", "Trash", "Done"], self.space.options,
                                       [self.space.find_btn], self.space, SPACE_HINT)
        self._wire(self.space, self.space_wizard)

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
        hdr = widgets.PageHeader("Duplicates", "Exact copies, similar photos and videos, and the same movie in different quality. "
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
        self._add_page("empty", self._tool_page(widgets.PageHeader(
            "Empty folders", "Find folders with nothing in them and remove them. Your own special folders, "
            "libraries, hidden folders and code projects are never touched."), self.empty_wizard))
        self._add_page("space", self._tool_page(widgets.PageHeader(
            "Space", "See what takes the space on a drive, biggest first, and move whole folders or single files to "
            "the Trash."), self.space_wizard))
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
            "empty": DropZone(self.pages["empty"], "Drop to look for empty folders in these folders",
                              lambda f: self._drop_on("empty", self.empty.find, f)),
            "space": DropZone(self.pages["space"], "Drop to see what takes space in these folders",
                              lambda f: self._drop_on("space", self.space.find, f)),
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
                if view is self.photos else ("Looking at the files" if view is self.files else
                                             "Looking for empty folders" if view is self.empty else
                                             "Looking at what takes space" if view is self.space else
                                             "Looking for movies & TV")
            wiz.progress.start(title, "smartphone" if phone else "folder-x" if view is self.empty else
                               "hard-drive" if view is self.space else "scan-search",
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
            elif view is self.empty:
                title, icon_name = "Removing empty folders", "folder-x"
            elif view is self.space:
                title, icon_name = "Moving to the Trash", "hard-drive"
            else:
                title, icon_name = "Renaming & moving", "clapperboard"
            wiz.progress.start(title, icon_name, safe="Every step is written to History first, so it can be undone.")
            wiz.go(APPLY)
        elif step == "done":
            report, msg = view.last_report, view.last_message
            head, _, rest = msg.partition(". ")
            wiz.has_results = False
            tidy = self._tidy_action() if wiz not in (self.files_wizard, self.space_wizard) else []
            if view is self.space and self.space.result is not None and self.space.result.roots:
                tidy = [("Keep looking", "primary", "hard-drive", self._space_keep_looking)]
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

    # Drops and undo -------------------------------------------------------------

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

    def undo_batch(self, batch_id: int) -> None:
        self.history_view.reload()
        self.history_view.undo(batch_id)
        self.home.refresh()

    def _space_keep_looking(self) -> None:
        self.space_wizard.has_results = True
        self.space.keep_looking()

    def _batch_applied(self) -> None:
        self.history_view.reload()
        self.home.refresh()

    def _restored(self) -> None:
        self.status.setText("Undone. Scan again to see the files among the duplicates.")
        self.toast("Undone. Everything from that change is back where it was; History has the details.", "ok")
        self.home.refresh()

    # Drives -------------------------------------------------------------------

    def _on_drives_changed(self, drives: list[Drive]) -> None:
        for v in self.dup_views:
            v.set_drives(drives)
        self.history_view.set_drives(drives)
        try:
            if recover_interrupted(self.history, drives):
                self.history_view.reload()
        except Exception:  # recovery must never stop the app starting, but it must not fail unseen either
            self.history_view.reload()
            errors.show_failure(traceback.format_exc(), "checking a change that was interrupted last time", self)
        mounted = {d.uuid for d in drives}
        gone = {u for u in self.scanned_drives if u not in mounted}
        if gone:
            for v in self.dup_views:
                v.mark_stale(gone)

    def toast(self, text: str, kind: str = "info", action=None) -> None:
        self.toaster.show(text, kind, action)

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
        except OSError:   # nice to have: never stop the window closing
            applog.warn("Couldn't save the window's state", once="ui-state-save")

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
            applog.warn("Couldn't remember that the welcome was seen", once="ui-state-save")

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
