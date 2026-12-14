"""Duplicate tabs (exact copies, similar photos, same movie in different quality):
groups, keep rules, manual ticks and a preview pane. One class, three kinds."""

from __future__ import annotations

import os

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QPushButton, QSplitter, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from ..core.drives import Drive
from ..core.media import thumbs
from ..core.dupes.exact import DupFile, DupGroup, DupResult
from ..core.dupes.rules import KEEP_RULES, apply_rule, can_select
from .fmt import human_size, human_time
from .thumb_loader import loader
from . import theme


def plural_word(n: int, word: str) -> str:
    return word if n == 1 else word + "s"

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
        self._last: tuple | None = None
        loader().ready.connect(self._thumb_ready)
        self.show_file(None, "")

    def _thumb_ready(self, path: str) -> None:
        if self._last and self._last[0] is not None and self._last[0].path == path:
            self.show_file(*self._last)

    def show_file(self, f: DupFile | None, drive_name: str, stale: bool = False) -> None:
        self.path = f.path if f else None
        self._last = (f, drive_name, stale)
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
            if not stale and thumbs.needs_helper(f.path):
                pix = loader().pixmap(f.path, QSize(320, 240)) or QPixmap()
        if pix.isNull():
            self.image.setPixmap(QPixmap())
            if stale:
                self.image.setText("Drive not connected")
            elif thumbs.needs_helper(f.path) and loader().pending(f.path):
                self.image.setText("Making a preview…")
            else:
                self.image.setText("No preview")
        else:
            self.image.setPixmap(pix)
        lines = [
            f"<b>{os.path.basename(f.path)}</b>" + (f" · {f.details}" if f.details else ""),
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


TEXTS = {
    "exact": {"empty": "No exact duplicates found.", "start": "Run a scan to find duplicates.",
              "rules": ["newest", "oldest", "shortest_path", "drive"]},
    "similar": {"empty": "No similar photos found.",
                "start": "Run a scan to find photos that look alike (resized, re-saved or burst shots).",
                "rules": ["best", "newest", "oldest", "shortest_path", "drive"]},
    "versions": {"empty": "No movie or episode is there twice in different quality.",
                 "start": "Run a scan to find the same movie or episode in different quality.",
                 "rules": ["best", "newest", "oldest", "shortest_path", "drive"]},
}


class ExactDupesView(QWidget):
    selection_changed = Signal(object, object)  # files selected, bytes freed (can pass 2 GiB)
    trash_requested = Signal()

    def __init__(self, parent=None, kind: str = "exact"):
        super().__init__(parent)
        self.kind = kind
        self.result: DupResult | None = None
        self.drives: dict[str, Drive] = {}
        self.drive_names: dict[str, str] = {}
        self.selected: set[str] = set()
        self._group_of: dict[str, DupGroup] = {}

        self.summary = QLabel(TEXTS[kind]["start"])
        self.summary.setWordWrap(True)
        self.rule = QComboBox()
        for key in TEXTS[kind]["rules"]:
            self.rule.addItem(KEEP_RULES[key], key)
        self.rule_drive = QComboBox()
        self.rule_drive.setToolTip("Drive whose copy is kept")
        self.rule.currentIndexChanged.connect(
            lambda: self.rule_drive.setVisible(self.rule.currentData() == "drive"))
        self.rule_drive.setVisible(False)
        apply_btn = QPushButton("Select duplicates" if kind == "exact" else "Tick all but one")
        apply_btn.setToolTip("Tick every copy except the one the rule keeps. You can change any tick by hand."
                             if kind == "exact" else
                             "In each group, tick everything except the one the rule keeps. Groups marked ⚠ "
                             "are left for you.\nThese are not identical copies: look before you trash.")
        apply_btn.clicked.connect(self.apply_rule)
        clear_btn = QPushButton("Clear ticks")
        clear_btn.clicked.connect(self.clear_selection)
        self.compare_btn = QPushButton("Compare…")
        self.compare_btn.setToolTip("See the selected group's photos side by side, zoomed together "
                                    "(or double-click a photo)")
        self.compare_btn.clicked.connect(self.compare)
        self.compare_btn.setVisible(kind != "versions")

        top = QHBoxLayout()
        top.addWidget(self.summary, 1)
        top.addWidget(self.rule)
        top.addWidget(self.rule_drive)
        top.addWidget(apply_btn)
        top.addWidget(clear_btn)
        top.addWidget(self.compare_btn)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "Folder", "Drive", "Size", "Modified"] if kind == "exact" else
                                  ["Name", "Folder", "Drive", "Size", "Modified",
                                   "Picture" if kind == "similar" else "Quality"])
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setTextElideMode(Qt.ElideMiddle)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.currentItemChanged.connect(self._on_current)
        if kind != "versions":
            self.tree.itemDoubleClicked.connect(lambda *_: self.compare())

        self.preview = PreviewPane()
        split = QSplitter()
        split.addWidget(self.tree)
        split.addWidget(self.preview)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)

        self.notice = QLabel()
        theme.set_role(self.notice, "review")
        self.trash_btn = QPushButton("Move selected to Trash…")
        theme.set_kind(self.trash_btn, "danger")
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
        grey = theme.brush("faint")
        cols = self.tree.columnCount()
        for g in r.groups:
            n = len(g.files)
            drives = ", ".join(sorted(self.drive_names.get(u, u) for u in g.drive_uuids))
            if g.kind == "exact":
                label = f"{n} copies · {human_size(g.size)} each · {human_size(g.wasted)} wasted"
            elif g.kind == "similar":
                label = f"{n} similar photos · {human_size(g.wasted)} to gain"
            else:
                label = f"{g.title} · {n} versions · {human_size(g.wasted)} to gain"
            if g.note:
                label = "⚠ " + label
            gi = QTreeWidgetItem([label, g.note, drives] + [""] * (cols - 3))
            font = gi.font(0)
            font.setBold(True)
            gi.setFont(0, font)
            if g.note:
                gi.setToolTip(0, g.note)
                gi.setForeground(1, theme.brush("review"))
            gi.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            for f in g.files:
                stale = r.is_stale(f)
                name = os.path.basename(f.path) + (f"  (+{len(f.aliases)} hard link)" if f.aliases else "")
                ci = QTreeWidgetItem([name, os.path.dirname(f.entry.relpath) or "/",
                                      self.drive_names.get(f.entry.drive_uuid, f.entry.drive_uuid),
                                      human_size(f.entry.size), human_time(f.entry.mtime_ns)]
                                     + ([f.details] if cols > 5 else []))
                ci.setData(0, ROLE_FILE, f)
                ci.setToolTip(0, f.path)
                if stale:
                    ci.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                    for c in range(cols):
                        ci.setForeground(c, grey)
                    ci.setToolTip(0, f.path + "\n(drive unplugged: out of date)")
                else:
                    ci.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                    ci.setCheckState(0, Qt.Checked if f.path in self.selected else Qt.Unchecked)
                gi.addChild(ci)
            self.tree.addTopLevelItem(gi)
            gi.setExpanded(True)
        for c in range(cols):
            self.tree.resizeColumnToContents(c)
        self.tree.setColumnWidth(0, min(self.tree.columnWidth(0), 320 if self.kind == "exact" else 420))
        self.tree.setColumnWidth(1, 300 if self.kind == "exact" else min(self.tree.columnWidth(1), 240))
        self.tree.blockSignals(False)
        self._update_summary()

    def _update_summary(self) -> None:
        r = self.result
        if r is None:
            return
        self.trash_btn.setEnabled(bool(self.selected))
        if not r.groups:
            self.summary.setText(TEXTS[self.kind]["empty"] + (
                f" ({r.skipped:,} photos couldn't be read or are too plain to compare.)" if r.skipped else ""))
        else:
            sizes = {f.path: f.entry.size for g in r.groups for f in g.files}
            freed = sum(sizes[p] for p in self.selected)
            if self.kind == "exact":
                head = f"<b>{len(r.groups)}</b> {plural_word(len(r.groups), 'group')} · " \
                       f"<b>{human_size(r.total_wasted)}</b> wasted in total"
            else:
                head = (f"<b>{len(r.groups)}</b> {plural_word(len(r.groups), 'group')} · up to <b>{human_size(r.total_wasted)}</b> to gain. "
                        "<i>These are not identical copies: look at each one before trashing.</i>")
            self.summary.setText(f"{head} · {len(self.selected)} ticked ({human_size(freed)} would be freed)")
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
        left = sum(1 for g in self.result.groups if not g.auto_ok)
        self.notice.setText(f"{left} group{'s' if left != 1 else ''} marked ⚠ left for you to decide." if left else "")
        self._rebuild()

    def current_group_index(self) -> int:
        it = self.tree.currentItem()
        if it is None:
            return 0
        top = it.parent() or it
        return max(0, self.tree.indexOfTopLevelItem(top))

    def compare(self) -> None:
        if not self.result or not self.result.groups:
            self.notice.setText("Scan first, then pick a group to compare.")
            return
        from .compare_dialog import CompareDialog

        dlg = CompareDialog(self, self.current_group_index())
        dlg.exec()
        self._rebuild()
        if 0 <= dlg.index < self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(dlg.index))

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
