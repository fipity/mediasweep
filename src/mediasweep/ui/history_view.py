"""History tab: every batch of changes, what happened to each file, and restore."""

from __future__ import annotations

import datetime as dt
import os

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton, QSplitter, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..core.drives import Drive
from ..core.dupes.trash_runner import restore_batch
from ..core.history import DONE, History
from .fmt import human_size

ROLE_ID = Qt.UserRole + 1
STATUS_TEXT = {
    "done": "In Trash", "restored": "Restored", "failed": "Failed", "skipped": "Skipped",
    "pending": "Interrupted",
}


class HistoryView(QWidget):
    restored = Signal()

    def __init__(self, history: History | None = None, parent=None):
        super().__init__(parent)
        self.history = history or History()
        self.drives: list[Drive] = []

        self.batches = QTreeWidget()
        self.batches.setHeaderLabels(["When", "What", "Files", "Space freed", "Status"])
        self.batches.setRootIsDecorated(False)
        self.batches.currentItemChanged.connect(self._show_ops)

        self.ops = QTreeWidget()
        self.ops.setHeaderLabels(["File", "Drive", "Status", "Size", "Note"])
        self.ops.setRootIsDecorated(False)
        self.ops.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.ops.setTextElideMode(Qt.ElideMiddle)

        self.restore_all = QPushButton("Restore whole batch")
        self.restore_all.clicked.connect(lambda: self._restore(selected_only=False))
        self.restore_sel = QPushButton("Restore selected files")
        self.restore_sel.clicked.connect(lambda: self._restore(selected_only=True))
        self.open_log = QPushButton("Open log")
        self.open_log.clicked.connect(self._open_log)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.reload)
        btns = QHBoxLayout()
        btns.addWidget(self.restore_all)
        btns.addWidget(self.restore_sel)
        btns.addWidget(self.open_log)
        btns.addStretch(1)
        btns.addWidget(refresh)

        split = QSplitter(Qt.Vertical)
        split.addWidget(self.batches)
        split.addWidget(self.ops)
        split.setSizes([250, 400])

        self.note = QLabel("Every change mediasweep makes is listed here and can be put back.")
        self.note.setWordWrap(True)
        lay = QVBoxLayout(self)
        lay.addWidget(self.note)
        lay.addWidget(split, 1)
        lay.addLayout(btns)
        self.reload()

    def set_drives(self, drives: list[Drive]) -> None:
        self.drives = drives
        self._show_ops()

    def reload(self) -> None:
        current = self._current_batch()
        self.batches.clear()
        for b in self.history.batches():
            when = dt.datetime.fromtimestamp(b.created).strftime("%Y-%m-%d %H:%M")
            it = QTreeWidgetItem([when, b.title, str(b.count), human_size(b.freed), b.status])
            it.setData(0, ROLE_ID, b.id)
            self.batches.addTopLevelItem(it)
            if b.id == current:
                self.batches.setCurrentItem(it)
        for c in range(5):
            self.batches.resizeColumnToContents(c)
        if self.batches.currentItem() is None and self.batches.topLevelItemCount():
            self.batches.setCurrentItem(self.batches.topLevelItem(0))
        self._show_ops()

    def _current_batch(self) -> int | None:
        it = self.batches.currentItem()
        return it.data(0, ROLE_ID) if it else None

    def _show_ops(self, *_) -> None:
        self.ops.clear()
        bid = self._current_batch()
        self.restore_all.setEnabled(bid is not None)
        self.restore_sel.setEnabled(bid is not None)
        self.open_log.setEnabled(bid is not None)
        if bid is None:
            return
        mounts = {d.uuid: d.mountpoint for d in self.drives}
        for op in self.history.ops(bid):
            mp = mounts.get(op.drive_uuid)
            shown = os.path.join(mp, op.src_rel) if mp else f"{op.drive_label or op.drive_uuid}: {op.src_rel}"
            it = QTreeWidgetItem([shown, op.drive_label or op.drive_uuid,
                                  STATUS_TEXT.get(op.status, op.status), human_size(op.size), op.error or ""])
            it.setToolTip(0, shown + (f"\nIn Trash as: {op.dst_rel}" if op.dst_rel else ""))
            it.setData(0, ROLE_ID, op.id)
            if op.status != DONE:
                it.setFlags(it.flags() & ~Qt.ItemIsSelectable)
            self.ops.addTopLevelItem(it)
        self.ops.header().setSectionResizeMode(0, QHeaderView.Stretch)

    def _restore(self, selected_only: bool) -> None:
        bid = self._current_batch()
        if bid is None:
            return
        ids = {it.data(0, ROLE_ID) for it in self.ops.selectedItems()} if selected_only else None
        if selected_only and not ids:
            self.note.setText("Select one or more files that are in the Trash first.")
            return
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            rep = restore_batch(self.history, bid, self.drives, op_ids=ids)
        finally:
            QGuiApplication.restoreOverrideCursor()
        self.reload()
        msg = f"Restored {rep.restored} file{'s' if rep.restored != 1 else ''}."
        if rep.problems:
            msg += f" {len(rep.problems)} couldn't be restored:\n\n" + "\n".join(
                f"• {os.path.basename(p)}: {why}" for p, why in rep.problems[:20])
            QMessageBox.warning(self, "Restore", msg)
        self.note.setText(msg.split("\n")[0])
        if rep.restored:
            self.restored.emit()

    def _open_log(self) -> None:
        bid = self._current_batch()
        b = self.history.batch(bid) if bid is not None else None
        if b and b.log_path and os.path.exists(b.log_path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(b.log_path))
