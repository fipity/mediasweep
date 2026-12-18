"""The main menu (sidebar ☰) and what it and the global shortcuts do: undo the last change, shortcuts list,
filter focus, settings, About, the error log folder."""

from __future__ import annotations


from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QLineEdit, QMenu, QMessageBox

from .. import __version__
from . import errors
from .icons import icon


class MenuMixin:
    """MainWindow's main menu and its actions."""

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
