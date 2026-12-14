"""Home: each drive as a card (space used / wasted by duplicates / free), a summary strip, charts.

Numbers come from the last duplicate scan of each drive (core.scanstats); nothing here scans
by itself. Dropping a folder on the page starts a duplicate scan of it.
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog, QGridLayout, QHBoxLayout, QMessageBox, QScrollArea, QVBoxLayout, QWidget,
)

from ..core.drives import Drive
from ..core.scanstats import CATEGORIES, DriveStats
from . import icons, theme
from .fmt import ago, fs_label, human_size
from .widgets import (
    BarChart, Card, Donut, EmptyState, IconLabel, Legend, PageHeader, Stat, UsageBar, button, label, tool_button,
)

CAT_COLOUR = {"Photos": "cat_photos", "Videos": "cat_videos", "Music": "cat_music", "Documents": "cat_documents",
              "Archives": "cat_archives", "Other": "cat_other"}


class DriveCard(Card):
    tidy = Signal(object)       # Drive
    tool = Signal(str, object)  # tool key, Drive

    def __init__(self, drive: Drive, parent=None):
        super().__init__(parent)
        self.drive = drive
        self.setMinimumWidth(320)
        self.setAccessibleName(f"Drive {drive.display_name}")
        self.icon = IconLabel(icons.drive_icon_name(drive), "accent", 28)
        self.name = label(drive.display_name, "heading")
        kind = "USB / external" if drive.removable else "Internal"
        self.sub = label(f"{kind} · {fs_label(drive.fstype)}" + (f" · {human_size(drive.size)}" if drive.size else ""),
                         "small")
        title = QVBoxLayout()
        title.setSpacing(0)
        title.addWidget(self.name)
        title.addWidget(self.sub)
        top = QHBoxLayout()
        top.setSpacing(theme.SPACE["m"])
        top.addWidget(self.icon, 0, Qt.AlignTop)
        top.addLayout(title, 1)
        self.bar = UsageBar(height=12)
        self.legend = Legend(columns=0)
        self.scanned = label("", "small")
        self.tidy_btn = button("Tidy this drive", "big", "sparkles")
        self.tidy_btn.setToolTip("Look for duplicates on this whole drive and show what can be cleaned up")
        self.tidy_btn.clicked.connect(lambda: self.tidy.emit(self.drive))
        row = QHBoxLayout()
        row.setSpacing(theme.SPACE["xs"])
        row.addWidget(self.tidy_btn, 1)
        for key, name, tip in (("duplicates", "copy", "Find duplicates on this drive"),
                               ("movies", "clapperboard", "Find movies and TV shows on this drive"),
                               ("photos", "images", "Find photos and videos on this drive")):
            b = tool_button(name, tip)
            b.setIconSize(b.iconSize() * 1.2)
            b.clicked.connect(lambda _=False, k=key: self.tool.emit(k, self.drive))
            row.addWidget(b)
        self.lay.addLayout(top)
        self.lay.addWidget(self.bar)
        self.lay.addWidget(self.legend)
        self.lay.addWidget(self.scanned)
        self.lay.addLayout(row)

    def set_stats(self, st: DriveStats | None) -> None:
        free = self.drive.free_bytes()
        size = self.drive.size
        wasted = st.wasted if st else 0
        if size and free is not None:
            used = max(0, size - free)
            wasted = min(wasted, used)
            segs = [(used - wasted, "accent", "Used"), (wasted, "review", "Duplicates"), (free, "free", "Free")]
            self.bar.set(segs, size)
            self.legend.set([("accent", "Used", human_size(used - wasted)),
                             ("review", "Duplicates", human_size(wasted) if st else "?"),
                             ("free", "Free", human_size(free))])
        else:
            self.bar.set([], 0)
            self.legend.set([("review", "Duplicates", human_size(wasted) if st else "?")])
        if st is None:
            self.scanned.setText("Not scanned yet")
        else:
            part = "" if st.whole_drive else " (only " + ", ".join(r for r in st.roots[:2]) + \
                ("…" if len(st.roots) > 2 else "") + ")"
            self.scanned.setText(f"Scanned {ago(st.scanned_at)}{part} · {st.files:,} files")


class HomePage(QWidget):
    """`win` is the main window: drives, stats, history and the tools live there."""

    def __init__(self, win, parent=None):
        super().__init__(parent)
        self.win = win
        self.setAcceptDrops(True)
        self.cards: list[DriveCard] = []
        self._cols = 0

        self.notice = label("", "keep", wrap=True)   # one-line news, e.g. "Finished tidying …"
        self.notice.setVisible(False)
        self.notice.setAccessibleName("Notice")
        self.header = PageHeader("Home", "Your drives at a glance. Nothing changes until you review and apply.")
        add = button("Scan a folder…", "", "folder-open")
        add.clicked.connect(self.choose_folder)
        self.header.actions.addWidget(add)

        # Summary strip
        self.strip = Card()
        self.free_stat = Stat("sparkles", "accent", "you could free")
        self.sort_stat = Stat("images", "info", "files waiting in your previews")
        self.last = Stat("history", "muted", "last change")
        self.undo_btn = button("Undo", "", "undo-2")
        self.undo_btn.clicked.connect(self._undo_last)
        last_box = QHBoxLayout()
        last_box.addWidget(self.last, 1)
        last_box.addWidget(self.undo_btn, 0, Qt.AlignVCenter)
        srow = QHBoxLayout()
        srow.setSpacing(theme.SPACE["xl"])
        srow.addWidget(self.free_stat, 1)
        srow.addWidget(self.sort_stat, 1)
        srow.addLayout(last_box, 2)
        self.strip.lay.addLayout(srow)

        # Empty state (no scans yet)
        self.empty = Card(padding=theme.SPACE["xl"])
        es = EmptyState("hard-drive-download" if icons.exists("hard-drive-download") else "folder-input",
                        "Drop a folder here or pick a drive to start",
                        "mediasweep looks for duplicates, movies to rename and photos to sort. "
                        "Scans only read your files: every change is shown first and can be undone.")
        pick = button("Choose a folder…", "primary", "folder-open")
        pick.clicked.connect(self.choose_folder)
        es.add_button(pick)
        es.finish()
        es.setMinimumHeight(220)
        self.empty.lay.addWidget(es)

        # Drives
        self.drives_title = label("Drives", "heading")
        self.grid = QGridLayout()
        self.grid.setSpacing(theme.SPACE["l"])
        self.no_drives = label("No drives found. Plug one in, or scan a folder.", "muted")

        # Charts
        self.cat_card = Card()
        self.cat_card.lay.addWidget(label("Space by category", "heading"))
        self.donut = Donut(size=150)
        self.cat_legend = Legend(columns=1)
        crow = QHBoxLayout()
        crow.setSpacing(theme.SPACE["xl"])
        crow.addWidget(self.donut)
        crow.addWidget(self.cat_legend, 1)
        self.cat_card.lay.addLayout(crow)
        self.waste_card = Card()
        self.waste_card.lay.addWidget(label("Wasted space by drive", "heading"))
        self.waste_card.lay.addWidget(label("Extra copies of exact duplicates", "small"))
        self.bars = BarChart()
        self.waste_card.lay.addWidget(self.bars)
        self.waste_card.lay.addStretch(1)
        charts = QHBoxLayout()
        charts.setSpacing(theme.SPACE["l"])
        charts.addWidget(self.cat_card, 1)
        charts.addWidget(self.waste_card, 1)
        self.charts = QWidget()
        self.charts.setLayout(charts)
        charts.setContentsMargins(0, 0, 0, 0)

        body = QWidget()
        body.setProperty("surface", "page")
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, theme.SPACE["s"], theme.SPACE["l"])
        lay.setSpacing(theme.SPACE["l"])
        lay.addWidget(self.strip)
        lay.addWidget(self.empty)
        lay.addWidget(self.drives_title)
        lay.addLayout(self.grid)
        lay.addWidget(self.no_drives)
        lay.addWidget(self.charts)
        lay.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(body)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        body.setAttribute(Qt.WA_StyledBackground, True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(theme.SPACE["xxl"], theme.SPACE["xl"], theme.SPACE["xl"], 0)
        outer.setSpacing(theme.SPACE["l"])
        outer.addWidget(self.header)
        outer.addWidget(self.notice)
        outer.addWidget(scroll, 1)

    # data ----------------------------------------------------------------------------------
    def refresh(self) -> None:
        drives = list(self.win.drives_panel.drives)
        stats = self.win.stats.stats
        known = {c.drive.uuid: c for c in self.cards}
        if [d.uuid for d in drives] != [c.drive.uuid for c in self.cards] or any(
                known[d.uuid].drive != d for d in drives if d.uuid in known):
            for c in self.cards:
                c.setParent(None)
                c.deleteLater()
            self.cards = []
            for d in drives:
                card = DriveCard(d)
                card.tidy.connect(self.win.tidy_drive)
                card.tool.connect(self.win.drive_tool)
                self.cards.append(card)
            self._cols = 0
            self._layout_cards()
        for c in self.cards:
            c.set_stats(stats.get(c.drive.uuid))
        self.no_drives.setVisible(not drives)

        scanned = [stats[d.uuid] for d in drives if d.uuid in stats] or list(stats.values())
        self.empty.setVisible(not stats)
        self.strip.setVisible(bool(stats) or self.win.history.batches() != [])
        self.charts.setVisible(bool(scanned))
        total_waste = sum(s.wasted for s in scanned)
        self.free_stat.set(human_size(total_waste) if scanned else "—",
                           "you could free (exact duplicates)" if scanned else "scan a drive to see")
        waiting = self.win.pending_total()
        self.sort_stat.set(f"{waiting:,}" if waiting else "0", "files ticked in your previews")
        self._last_batch()

        cats = {k: sum(s.categories.get(k, 0) for s in scanned) for k in CATEGORIES}
        total = sum(cats.values())
        self.donut.set([(v, CAT_COLOUR[k], k) for k, v in cats.items()], (human_size(total), "scanned"))
        self.cat_legend.set([(CAT_COLOUR[k], k, human_size(v)) for k, v in cats.items() if v])
        rows = sorted(((s.label, s.wasted, "review") for s in scanned), key=lambda r: -r[1])
        self.bars.set(rows)

    def _last_batch(self) -> None:
        batches = self.win.history.batches()
        b = next((b for b in batches if b.status in ("done", "partly done", "partly restored")), None)
        self._last_id = b.id if b else None
        if b is None:
            self.last.set("Nothing yet", "every change is listed in History")
            self.undo_btn.setVisible(False)
            return
        self.last.set(b.title, f"{b.count:,} file{'s' if b.count != 1 else ''} · {ago(b.finished or b.created)}")
        self.undo_btn.setVisible(True)
        self.undo_btn.setAccessibleName(f"Undo {b.title}")

    def _undo_last(self) -> None:
        if self._last_id is None:
            return
        b = self.win.history.batch(self._last_id)
        if QMessageBox.question(
                self, "Undo", f"Undo “{b.title}” ({b.count:,} files)?\n\nEverything goes back where it was. "
                "Files you've changed since are left alone.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.win.undo_batch(self._last_id)

    # layout ---------------------------------------------------------------------------------
    def _layout_cards(self) -> None:
        cols = max(1, min(3, (self.width() - 80) // 400))
        if cols == self._cols:
            return
        self._cols = cols
        while self.grid.count():
            self.grid.takeAt(0)
        for i, c in enumerate(self.cards):
            self.grid.addWidget(c, i // cols, i % cols)
        for col in range(3):
            self.grid.setColumnStretch(col, 1 if col < cols else 0)

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._layout_cards()

    # folders ---------------------------------------------------------------------------------
    def say(self, text: str) -> None:
        self.notice.setText(text)
        self.notice.setVisible(bool(text))

    def choose_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose a folder to scan for duplicates",
                                                os.path.expanduser("~"))
        if path:
            self.win.scan_folders([path])

    def dragEnterEvent(self, ev) -> None:
        if any(u.isLocalFile() and os.path.isdir(u.toLocalFile()) for u in ev.mimeData().urls()):
            ev.acceptProposedAction()

    def dropEvent(self, ev) -> None:
        folders = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile() and os.path.isdir(u.toLocalFile())]
        if folders:
            ev.acceptProposedAction()
            self.win.scan_folders(folders)

