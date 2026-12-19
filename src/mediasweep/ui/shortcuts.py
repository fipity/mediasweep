"""Keyboard shortcuts: the list the Keyboard shortcuts window shows (F1). The window binds the global ones; the
list keys live in their views (dupe_cards, photo_cards, renamer_matches, quick_look)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QGridLayout, QScrollArea, QVBoxLayout, QWidget

from . import theme, widgets

SHORTCUTS = [
    ("Anywhere", [
        ("Ctrl+1 … Ctrl+9", "Home, Duplicates, Movies & TV, Photos & Videos, Files, Empty folders, Space, "
                            "History, Settings"),
        ("Ctrl+O", "Scan a folder for duplicates"),
        ("Ctrl+F", "Filter the list on this page"),
        ("Ctrl+Z", "Undo the last change (asks first)"),
        ("Ctrl+B", "Show or hide the sidebar labels"),
        ("F1", "This list"),
        ("Ctrl+,", "Settings"),
        ("Ctrl+Q", "Quit"),
    ]),
    ("Lists of files", [
        ("Space", "Quick Look: see the file big (arrows go through the list, Space closes)"),
        ("Menu key or right-click", "Open, Show in folder, Copy path"),
    ]),
    ("Duplicates", [
        ("↑ ↓, Page Up/Down", "Move between files and groups"),
        ("K", "Keep this file"),
        ("Delete or T", "Mark this file for the Trash (never the last copy)"),
        ("Enter", "Compare the group side by side"),
    ]),
    ("Movies & TV", [
        ("Space", "Rename or skip the whole movie or show"),
        ("Enter", "Change the match"),
    ]),
    ("Photos & Videos", [
        ("Space (on an event)", "Sort or skip the whole event"),
        ("F2", "Rename the event"),
        ("Enter or X (on a photo)", "Tick or untick it"),
    ]),
    ("Quick Look", [
        ("← → ↑ ↓, Home, End", "Previous / next file"),
        ("Enter", "Open it in its own app"),
        ("Space or Esc", "Close"),
    ]),
]


class ShortcutsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Keyboard shortcuts")
        self.resize(620, 640)
        body = QWidget()
        grid = QGridLayout(body)
        grid.setHorizontalSpacing(theme.SPACE["xl"])
        grid.setVerticalSpacing(theme.SPACE["s"])
        r = 0
        for section, rows in SHORTCUTS:
            if r:
                grid.setRowMinimumHeight(r, theme.SPACE["m"])
                r += 1
            grid.addWidget(widgets.label(section, "heading"), r, 0, 1, 2)
            r += 1
            for keys, what in rows:
                k = widgets.label(keys, "")
                k.setTextFormat(Qt.PlainText)
                f = k.font()
                f.setWeight(f.Weight.DemiBold)
                k.setFont(f)
                grid.addWidget(k, r, 0, Qt.AlignTop)
                grid.addWidget(widgets.label(what, "muted", wrap=True), r, 1)
                r += 1
        grid.setColumnStretch(1, 1)
        grid.setRowStretch(r, 1)
        scroll = QScrollArea()
        scroll.setWidget(body)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(scroll, 1)
        lay.addWidget(buttons)
