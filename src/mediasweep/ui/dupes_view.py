"""Exact duplicates tab: groups, keep rules, manual ticks and a preview pane."""

from __future__ import annotations

import os

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QPushButton, QSplitter, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from ..core.drives import Drive
from ..core.dupes.exact import DupFile, DupGroup, DupResult
from ..core.dupes.rules import KEEP_RULES, apply_rule, can_select
from .fmt import human_size, human_time

ROLE_FILE = Qt.UserRole + 1
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff"}


class PreviewPane(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.image = QLabel("Select a file to preview it")
        self.image.setAlignment(Qt.AlignCenter)
        self.image.setMinimumSize(240, 200)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.open_file = QPushButton("Open file")
        self.open_dir = QPushButton("Open folder")
        self.open_file.clicked.connect(lambda: self._open(False))
        self.open_dir.clicked.connect(lambda: self._open(True))
        btns = QHBoxLayout()
        btns.addWidget(self.open_file)
        btns.addWidget(self.open_dir)
        lay = QVBoxLayout(self)
        lay.addWidget(self.image, 1)
        lay.addWidget(self.info)
        lay.addLayout(btns)
        self.path: str | None = None
        self.show_file(None, "")

    def show_file(self, f: DupFile | None, drive_name: str, stale: bool = False) -> None:
        self.path = f.path if f else None
        self.open_file.setEnabled(bool(f) and not stale)
        self.open_dir.setEnabled(bool(f) and not stale)
        if not f:
            self.image.setPixmap(QPixmap())
            self.image.setText("Select a file to preview it")
            self.info.setText("")
            return
        pix = QPixmap()
        if not stale and os.path.splitext(f.path)[1].lower() in IMAGE_EXT:
            reader = QImageReader(f.path)
            reader.setAutoTransform(True)
            size = reader.size()
            if size.isValid():
                reader.setScaledSize(size.scaled(QSize(320, 240), Qt.KeepAspectRatio))
            img = reader.read()
            if not img.isNull():
                pix = QPixmap.fromImage(img)
                dims = f"{size.width()} × {size.height()}" if size.isValid() else ""
            else:
                dims = ""
        else:
            dims = ""
        if pix.isNull():
            self.image.setPixmap(QPixmap())
            self.image.setText("No preview" if not stale else "Drive not connected")
        else:
            self.image.setPixmap(pix)
        lines = [
            f"<b>{os.path.basename(f.path)}</b>",
            f.path,
            f"Drive: {drive_name}",
            f"Size: {human_size(f.entry.size)}" + (f" · {dims}" if dims else ""),
            f"Modified: {human_time(f.entry.mtime_ns)}",
        ]
        if f.aliases:
            lines.append("Hard links to the same data (not duplicates): " + ", ".join(f.aliases))
        if stale:
            lines.append("<i>This drive was unplugged; results for it are out of date.</i>")
        self.info.setText("<br>".join(lines))

    def _open(self, folder: bool) -> None:
        if not self.path:
            return
        target = os.path.dirname(self.path) if folder else self.path
        QDesktopServices.openUrl(QUrl.fromLocalFile(target))


class ExactDupesView(QWidget):
    selection_changed = Signal(object, object)  # files selected, bytes freed (can pass 2 GiB)
    trash_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.result: DupResult | None = None
        self.drives: dict[str, Drive] = {}
        self.drive_names: dict[str, str] = {}
        self.selected: set[str] = set()
        self._group_of: dict[str, DupGroup] = {}

        self.summary = QLabel("Run a scan to find duplicates.")
        self.rule = QComboBox()
        for key, label in KEEP_RULES.items():
            self.rule.addItem(label, key)
        self.rule_drive = QComboBox()
        self.rule_drive.setToolTip("Drive whose copy is kept")
        self.rule.currentIndexChanged.connect(
            lambda: self.rule_drive.setVisible(self.rule.currentData() == "drive"))
        self.rule_drive.setVisible(False)
        apply_btn = QPushButton("Select duplicates")
        apply_btn.setToolTip("Tick every copy except the one the rule keeps. You can change any tick by hand.")
        apply_btn.clicked.connect(self.apply_rule)
        clear_btn = QPushButton("Clear ticks")
        clear_btn.clicked.connect(self.clear_selection)

        top = QHBoxLayout()
        top.addWidget(self.summary, 1)
        top.addWidget(self.rule)
        top.addWidget(self.rule_drive)
        top.addWidget(apply_btn)
        top.addWidget(clear_btn)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "Folder", "Drive", "Size", "Modified"])
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setTextElideMode(Qt.ElideMiddle)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.currentItemChanged.connect(self._on_current)

        self.preview = PreviewPane()
        split = QSplitter()
        split.addWidget(self.tree)
        split.addWidget(self.preview)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)

        self.notice = QLabel()
        self.notice.setStyleSheet("color: #b35c00")
        self.trash_btn = QPushButton("Move selected to Trash…")
        self.trash_btn.setEnabled(False)
        self.trash_btn.setToolTip("Shows exactly what will move, per drive, before anything happens.")
        self.trash_btn.clicked.connect(self.trash_requested)
        bottom = QHBoxLayout()
        bottom.addWidget(self.notice, 1)
        bottom.addWidget(self.trash_btn)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(split, 1)
        lay.addLayout(bottom)

    # Data -------------------------------------------------------------------

    def set_drives(self, drives: list[Drive]) -> None:
        for d in drives:
            self.drives[d.uuid] = d
            self.drive_names[d.uuid] = d.display_name
        current = self.rule_drive.currentData()
        self.rule_drive.clear()
        for d in drives:
            self.rule_drive.addItem(d.display_name, d.uuid)
        i = self.rule_drive.findData(current)
        if i >= 0:
            self.rule_drive.setCurrentIndex(i)

    def set_result(self, result: DupResult) -> None:
        self.result = result
        self.selected = set()
        self._group_of = {f.path: g for g in result.groups for f in g.files}
        self._rebuild()

    def mark_stale(self, uuids: set[str]) -> None:
        if not self.result or not (uuids - self.result.stale_drives):
            return
        self.result.stale_drives |= uuids
        gone = {f.path for g in self.result.groups for f in g.files if f.entry.drive_uuid in uuids}
        self.selected -= gone
        self._rebuild()
        self.notice.setText("A drive was unplugged: its files are greyed out and can't be selected.")

    def _rebuild(self) -> None:
        r = self.result
        self.tree.blockSignals(True)
        self.tree.clear()
        if r is None:
            self.tree.blockSignals(False)
            return
        grey = QBrush(QColor("#888888"))
        for g in r.groups:
            n = len(g.files)
            drives = ", ".join(sorted(self.drive_names.get(u, u) for u in g.drive_uuids))
            gi = QTreeWidgetItem([f"{n} copies · {human_size(g.size)} each · {human_size(g.wasted)} wasted",
                                  "", drives, "", ""])
            font = gi.font(0)
            font.setBold(True)
            gi.setFont(0, font)
            gi.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            for f in g.files:
                stale = r.is_stale(f)
                name = os.path.basename(f.path) + (f"  (+{len(f.aliases)} hard link)" if f.aliases else "")
                ci = QTreeWidgetItem([name, os.path.dirname(f.entry.relpath) or "/",
                                      self.drive_names.get(f.entry.drive_uuid, f.entry.drive_uuid),
                                      human_size(f.entry.size), human_time(f.entry.mtime_ns)])
                ci.setData(0, ROLE_FILE, f)
                ci.setToolTip(0, f.path)
                if stale:
                    ci.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                    for c in range(5):
                        ci.setForeground(c, grey)
                    ci.setToolTip(0, f.path + "\n(drive unplugged: out of date)")
                else:
                    ci.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                    ci.setCheckState(0, Qt.Checked if f.path in self.selected else Qt.Unchecked)
                gi.addChild(ci)
            self.tree.addTopLevelItem(gi)
            gi.setExpanded(True)
        self.tree.resizeColumnToContents(0)
        self.tree.setColumnWidth(0, min(self.tree.columnWidth(0), 320))
        self.tree.setColumnWidth(1, 300)
        self.tree.blockSignals(False)
        self._update_summary()

    def _update_summary(self) -> None:
        r = self.result
        if r is None:
            return
        self.trash_btn.setEnabled(bool(self.selected))
        if not r.groups:
            self.summary.setText("No exact duplicates found.")
        else:
            freed = sum(self._group_of[p].size for p in self.selected)
            self.summary.setText(
                f"<b>{len(r.groups)}</b> groups · <b>{human_size(r.total_wasted)}</b> wasted in total · "
                f"{len(self.selected)} ticked ({human_size(freed)} would be freed)")
            self.selection_changed.emit(len(self.selected), freed)

    def remove_paths(self, paths: set[str]) -> None:
        """Drop files that are gone (trashed); groups left with one copy disappear."""
        if not self.result or not paths:
            return
        kept = []
        for g in self.result.groups:
            g.files = [f for f in g.files if f.path not in paths]
            if len(g.files) > 1:
                kept.append(g)
        self.result.groups = kept
        self._group_of = {f.path: g for g in kept for f in g.files}
        self.selected = {p for p in self.selected if p in self._group_of}
        self._rebuild()

    # Interaction --------------------------------------------------------------

    def apply_rule(self) -> None:
        if not self.result:
            return
        self.selected = apply_rule(self.result.groups, self.rule.currentData(),
                                   self.rule_drive.currentData() or "", self.result.stale_drives)
        self.notice.setText("")
        self._rebuild()

    def clear_selection(self) -> None:
        self.selected = set()
        self.notice.setText("")
        self._rebuild()

    def _on_item_changed(self, item: QTreeWidgetItem, col: int) -> None:
        f: DupFile | None = item.data(0, ROLE_FILE)
        if f is None or col != 0:
            return
        if item.checkState(0) == Qt.Checked:
            group = self._group_of[f.path]
            if not can_select(group, self.selected, f.path, self.result.stale_drives):
                self.tree.blockSignals(True)
                item.setCheckState(0, Qt.Unchecked)
                self.tree.blockSignals(False)
                self.notice.setText("At least one copy in each group must stay (on a connected drive).")
                return
            self.selected.add(f.path)
        else:
            self.selected.discard(f.path)
        self.notice.setText("")
        self._update_summary()

    def _on_current(self, cur: QTreeWidgetItem | None, _prev) -> None:
        f: DupFile | None = cur.data(0, ROLE_FILE) if cur else None
        if f is None:
            self.preview.show_file(None, "")
            return
        stale = bool(self.result and self.result.is_stale(f))
        self.preview.show_file(f, self.drive_names.get(f.entry.drive_uuid, f.entry.drive_uuid), stale)
