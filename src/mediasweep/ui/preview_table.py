"""The preview every renaming/moving tool shares: old path -> new path, details, problems,
a checkbox per row, and an Apply button. Nothing changes until Apply."""

from __future__ import annotations

import os
from collections.abc import Callable

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QTableView, QVBoxLayout, QWidget,
)

from ..core.plan import FileMove, Plan, validate
from .fmt import human_size
from . import theme

COLS = ["", "Now", "Will become", "Details", "Problem"]


def where(path: str, drive) -> str:
    rel = os.path.relpath(path, drive.mountpoint)
    return f"{drive.display_name} ▸ {rel}"


def default_details(m: FileMove) -> str:
    bits = [human_size(m.size)]
    if m.cross_drive:
        bits.append(f"copy to {m.dst_drive.display_name}, verify, then original to Trash")
    elif os.path.dirname(m.src) == os.path.dirname(m.dst):
        bits.append("rename")
    else:
        bits.append("move")
    return " · ".join(bits)


class PreviewModel(QAbstractTableModel):
    ticks_changed = Signal()

    def __init__(self, plan: Plan, details: Callable[[FileMove], str] = default_details,
                 thumbnail: Callable[[FileMove], object] | None = None):
        super().__init__()
        self.plan = plan
        self.details = details
        self.thumbnail = thumbnail

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.plan.moves)

    def columnCount(self, parent=QModelIndex()):
        return len(COLS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return COLS[section]
        return None

    def flags(self, index):
        f = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if index.column() == 0 and self.plan.moves[index.row()].ok:
            f |= Qt.ItemIsUserCheckable
        return f

    def data(self, index, role=Qt.DisplayRole):
        m = self.plan.moves[index.row()]
        c = index.column()
        if role == Qt.CheckStateRole and c == 0:
            return Qt.Checked if (m.checked and m.ok) else Qt.Unchecked
        if role == Qt.DecorationRole and c == 0 and self.thumbnail:
            return self.thumbnail(m)
        if role == Qt.DisplayRole:
            if c == 1:
                return where(m.src, m.src_drive)
            if c == 2:
                return {"trash": "Trash", "rmdir": "Removed"}.get(m.action) or where(m.dst, m.dst_drive)
            if c == 3:
                return self.details(m)
            if c == 4:
                return "; ".join(m.problems)
        if role == Qt.ToolTipRole:
            return f"{m.src}\n→ {({'trash': 'Trash', 'rmdir': 'Removed'}).get(m.action, m.dst)}" + ("\n\n" + "\n".join(m.problems) if m.problems else "")
        if role == Qt.ForegroundRole:
            if c == 4 and m.problems:
                return theme.brush("trash")
            if m.problems or not m.checked:
                return theme.brush("faint")
        if role == Qt.UserRole:  # used by the filter
            return "problem" if m.problems else ("ticked" if m.checked else "unticked")
        return None

    def setData(self, index, value, role=Qt.EditRole):
        if role == Qt.CheckStateRole and index.column() == 0:
            m = self.plan.moves[index.row()]
            m.checked = Qt.CheckState(value) == Qt.Checked
            self.dataChanged.emit(self.index(index.row(), 0), self.index(index.row(), len(COLS) - 1))
            self.ticks_changed.emit()
            return True
        return False

    def set_all(self, checked: bool) -> None:
        for m in self.plan.moves:
            if m.ok:
                m.checked = checked
        self.refresh()
        self.ticks_changed.emit()

    def refresh(self) -> None:
        self.beginResetModel()
        self.endResetModel()

    def update_rows(self, match: Callable[[FileMove], bool]) -> None:
        """Repaint the rows `match` picks (e.g. a thumbnail just arrived), keeping selection and scroll."""
        for r, m in enumerate(self.plan.moves):
            if match(m):
                self.dataChanged.emit(self.index(r, 0), self.index(r, self.columnCount() - 1))


class _Filter(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.mode = "all"
        self.text = ""
        self.group: str | None = None

    def filterAcceptsRow(self, row, parent):
        model = self.sourceModel()
        if self.group is not None and model.plan.moves[row].group != self.group:
            return False
        state = model.data(model.index(row, 0), Qt.UserRole)
        if self.mode == "problems" and state != "problem":
            return False
        if self.mode == "ticked" and state != "ticked":
            return False
        if self.text:
            m = model.plan.moves[row]
            if self.text not in (m.src + " " + m.dst).casefold():
                return False
        return True


class PreviewTable(QWidget):
    apply_requested = Signal(object)  # Plan

    def __init__(self, plan: Plan | None = None, details: Callable[[FileMove], str] = default_details,
                 apply_label: str = "Apply", thumbnail: Callable[[FileMove], object] | None = None,
                 row_height: int = 22, parent=None):
        super().__init__(parent)
        self.details = details
        self.thumbnail = thumbnail
        self.model: PreviewModel | None = None
        self.proxy = _Filter()
        self.view = QTableView()
        self.view.setAccessibleName("Files and where they go")
        self.view.setModel(self.proxy)
        self.view.setSortingEnabled(False)
        self.view.setSelectionBehavior(QTableView.SelectRows)
        self.view.setWordWrap(False)
        self.view.setTextElideMode(Qt.ElideMiddle)
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._menu)
        self.view.verticalHeader().setVisible(False)
        self.view.verticalHeader().setDefaultSectionSize(row_height)
        hdr = self.view.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.Interactive)
        hdr.setStretchLastSection(True)

        self.summary = QLabel()
        self.show_combo = QComboBox()
        self.show_combo.setAccessibleName("Show which files")
        self.show_combo.addItem("Show all", "all")
        self.show_combo.addItem("Only problems", "problems")
        self.show_combo.addItem("Only ticked", "ticked")
        self.show_combo.currentIndexChanged.connect(self._filter_changed)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter by name…")
        self.search.textChanged.connect(self._filter_changed)
        tick_all = QPushButton("Tick all")
        tick_all.clicked.connect(lambda: self.model and self.model.set_all(True))
        tick_none = QPushButton("Untick all")
        tick_none.clicked.connect(lambda: self.model and self.model.set_all(False))
        top = QHBoxLayout()
        top.addWidget(self.summary, 1)
        top.addWidget(self.search)
        top.addWidget(self.show_combo)
        top.addWidget(tick_all)
        top.addWidget(tick_none)

        self.apply_btn = QPushButton(apply_label)
        theme.set_kind(self.apply_btn, "primary")
        self.apply_btn.clicked.connect(lambda: self.model and self.apply_requested.emit(self.model.plan))
        note = QLabel(f"Nothing changes until you click {apply_label.replace('&&', '&')}. "
                      "Every batch can be undone from History.")
        theme.set_role(note, "muted")
        bottom = QHBoxLayout()
        bottom.addWidget(note, 1)
        bottom.addWidget(self.apply_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(top)
        lay.addWidget(self.view, 1)
        lay.addLayout(bottom)

        # Re-check clashes/space shortly after ticks change (cheap, but not on every click).
        self._revalidate = QTimer(self)
        self._revalidate.setSingleShot(True)
        self._revalidate.setInterval(300)
        self._revalidate.timeout.connect(self._do_revalidate)
        self.set_plan(plan)

    def set_plan(self, plan: Plan | None) -> None:
        if plan is None:
            self.model = None
            self.proxy.setSourceModel(None)
            self.summary.setText("Nothing to preview yet.")
            self.apply_btn.setEnabled(False)
            return
        self.model = PreviewModel(plan, self.details, self.thumbnail)
        self.model.ticks_changed.connect(self._revalidate.start)
        self.model.ticks_changed.connect(self._update_summary)
        self.proxy.setSourceModel(self.model)
        self.view.setColumnWidth(0, 28 if self.thumbnail is None else 80)
        for c, wdt in ((1, 360), (2, 420), (3, 260)):
            self.view.setColumnWidth(c, wdt)
        self._update_summary()

    def set_group(self, group: str | None) -> None:
        """Show only rows of one group (e.g. one event folder); None shows all."""
        if hasattr(self.proxy, "beginFilterChange"):  # Qt 6.10+
            self.proxy.beginFilterChange()
            self.proxy.group = group
            self.proxy.endFilterChange()
        else:
            self.proxy.group = group
            self.proxy.invalidateFilter()

    def quick_look(self) -> None:
        """Quick Look over the rows shown (in their order), starting at the current one."""
        from .quick_look import quick_look

        if self.model is None or not self.view.currentIndex().isValid():
            return
        n = self.proxy.rowCount()
        rows = [self.proxy.mapToSource(self.proxy.index(r, 0)).row() for r in range(n)]
        start = self.view.currentIndex().row()
        quick_look(self, [self.model.plan.moves[r].src for r in rows], start,
                   lambda i: self.view.setCurrentIndex(self.proxy.index(i, 1)))

    def _menu(self, pos) -> None:
        from .file_actions import file_menu

        idx = self.view.indexAt(pos)
        if self.model is None or not idx.isValid():
            return
        self.view.setCurrentIndex(idx)
        m = self.model.plan.moves[self.proxy.mapToSource(idx).row()]
        src0 = self.proxy.mapToSource(idx).siblingAtColumn(0)
        extra = [] if not m.ok else [("Untick" if m.checked else "Tick", "check", lambda: self.model.setData(
            src0, Qt.Unchecked if m.checked else Qt.Checked, Qt.CheckStateRole))]
        file_menu(self, m.src, quick_look=self.quick_look, extra=extra).exec(self.view.viewport().mapToGlobal(pos))

    def current_row(self) -> int | None:
        idx = self.view.currentIndex()
        if not idx.isValid() or self.model is None:
            return None
        return self.proxy.mapToSource(idx).row()

    def _do_revalidate(self) -> None:
        if self.model:
            validate(self.model.plan)
            self.model.refresh()
            self._update_summary()

    def _filter_changed(self, *_):
        self.proxy.mode = self.show_combo.currentData()
        self.proxy.text = self.search.text().casefold()
        self.proxy.invalidate()

    def _update_summary(self) -> None:
        if not self.model:
            return
        plan = self.model.plan
        active = plan.active()
        size = sum(m.size for m in active)
        text = f"<b>{len(active)}</b> of {len(plan.moves)} ticked ({human_size(size)})"
        if plan.problem_count:
            text += " · " + theme.span(f"{plan.problem_count} with problems (left alone)", "trash")
        self.summary.setText(text)
        self.apply_btn.setEnabled(bool(active))
