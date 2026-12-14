"""Before & after: the ticked files as folder trees, where they are now and where they will be.
Works for any Plan (Movies & TV, Photos & Videos, Move files). Read-only: ticking stays in the file list."""

from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from ..core.plan import Plan
from . import icons, theme, widgets
from .fmt import human_size

ROLE_ROW = Qt.UserRole + 1
MAX_ROWS = 20000   # beyond this the trees only show the first files (the list has them all)


def _parts(path: str, drive) -> list[str]:
    root = drive.display_name if drive is not None else "/"
    mount = drive.mountpoint if drive is not None else "/"
    rel = os.path.relpath(path, mount)
    return [root] + [p for p in rel.split(os.sep) if p and p != "."]


class _Tree(QTreeWidget):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setHeaderLabels(["Name", "Size"])
        self.setUniformRowHeights(True)
        self.setIndentation(14)   # deep library folders: leave room for the names
        self.setTextElideMode(Qt.ElideMiddle)
        self.setAccessibleName(title)
        self.files: dict[int, QTreeWidgetItem] = {}
        self._folders: dict[tuple, QTreeWidgetItem] = {}

    def wipe(self) -> None:   # not reset(): that is QAbstractItemView's own, which clear() calls
        self.clear()
        self.files, self._folders = {}, {}

    def add(self, parts: list[str], row: int, size: int, kind_icon: str, note: str = "") -> None:
        parent = None
        for depth in range(1, len(parts)):
            key = tuple(parts[:depth])
            it = self._folders.get(key)
            if it is None:
                it = QTreeWidgetItem([parts[depth - 1], ""])
                it.setIcon(0, icons.icon("hard-drive" if depth == 1 else "folder", "accent" if depth == 1 else
                                         "muted"))
                it.setData(1, Qt.UserRole, 0)
                (parent.addChild(it) if parent else self.addTopLevelItem(it))
                self._folders[key] = it
            it.setData(1, Qt.UserRole, it.data(1, Qt.UserRole) + size)
            parent = it
        leaf = QTreeWidgetItem([parts[-1] + (f"  ({note})" if note else ""), human_size(size)])
        leaf.setIcon(0, icons.icon(kind_icon, "muted"))
        leaf.setData(0, ROLE_ROW, row)
        leaf.setToolTip(0, os.sep.join(parts[1:]))
        (parent.addChild(leaf) if parent else self.addTopLevelItem(leaf))
        self.files[row] = leaf

    def finish(self) -> None:
        for it in self._folders.values():
            n = it.data(1, Qt.UserRole) or 0
            it.setText(1, human_size(n))
        self.expandAll()
        self.resizeColumnToContents(1)
        self.header().setStretchLastSection(False)
        self.header().setSectionResizeMode(0, self.header().ResizeMode.Stretch)


class BeforeAfter(QWidget):
    """Two trees side by side; picking a file in one finds it in the other."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.before = _Tree("Now")
        self.after = _Tree("After")
        self.note = widgets.label("", "muted", wrap=True)
        for a, b in ((self.before, self.after), (self.after, self.before)):
            a.currentItemChanged.connect(lambda cur, _p, b=b: self._follow(cur, b))
        split = QSplitter()
        for title, tree, icon_name in (("Now", self.before, "folder"), ("After", self.after, "folder-tree")):
            card = widgets.Card(padding=theme.SPACE["m"])
            head = QHBoxLayout()
            head.addWidget(widgets.IconLabel(icon_name, "accent", 18))
            head.addWidget(widgets.label(title, "heading"), 1)
            card.lay.addLayout(head)
            card.lay.addWidget(tree, 1)
            tree.setHeaderHidden(False)
            split.addWidget(card)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.note)
        lay.addWidget(split, 1)
        self._busy = False

    def set_plan(self, plan: Plan | None) -> None:
        self.before.wipe()
        self.after.wipe()
        if plan is None:
            self.note.setText("Nothing to show yet.")
            return
        active = [(i, m) for i, m in enumerate(plan.moves) if m.checked and m.ok]
        for i, m in active[:MAX_ROWS]:
            kind = icons.file_icon_name(m.src)
            self.before.add(_parts(m.src, m.src_drive), i, m.size, kind)
            if m.action == "trash":
                self.after.add(["Trash", os.path.basename(m.src)], i, m.size, "trash-2")
            else:
                note = "copy" if m.action == "copy" else ""
                self.after.add(_parts(m.dst, m.dst_drive), i, m.size, kind, note)
        for t in (self.before, self.after):
            t.finish()
        trash = self.after._folders.get(("Trash",))
        if trash is not None:
            trash.setIcon(0, icons.icon("trash-2", "trash"))
            trash.setForeground(0, theme.brush("trash"))
        n = len(active)
        left = len(plan.moves) - n
        self.note.setText(
            f"The {n:,} ticked file{'s' if n != 1 else ''}, where they are now and where they'll be. "
            + (f"{left:,} unticked or blocked file{'s are' if left != 1 else ' is'} left where they are. " if left
               else "")
            + (f"Showing the first {MAX_ROWS:,}. " if n > MAX_ROWS else "")
            + "Pick a file on one side to find it on the other.")

    def _follow(self, cur: QTreeWidgetItem | None, other: _Tree) -> None:
        if self._busy or cur is None:
            return
        row = cur.data(0, ROLE_ROW)
        it = other.files.get(row) if row is not None else None
        if it is not None:
            self._busy = True
            other.setCurrentItem(it)
            other.scrollToItem(it)
            self._busy = False
