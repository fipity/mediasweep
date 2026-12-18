"""History tab: every batch of changes, what happened to each file, and undo."""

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
from ..core.executor import undo_batch
from ..core.history import DONE, History, Op
from .fmt import human_size

ROLE_ID = Qt.UserRole + 1
STATUS_TEXT = {"failed": "Failed", "skipped": "Left alone", "pending": "Interrupted"}
DONE_TEXT = {"trash": "In Trash", "move": "Moved", "copy_move": "Copied, original in Trash", "mkdir": "Folder created",
             "remux": "Subtitles added, original in Trash", "copy": "Copied (original kept)",
             "rmdir": "Empty folder removed"}
UNDONE_TEXT = {"trash": "Restored", "mkdir": "Folder removed", "rmdir": "Folder put back",
               "remux": "Original back", "copy": "Copy in Trash"}


def status_text(op: Op) -> str:
    if op.status == DONE:
        return DONE_TEXT.get(op.op, "Done")
    if op.status == "restored":
        return UNDONE_TEXT.get(op.op, "Undone")
    return STATUS_TEXT.get(op.status, op.status)


class HistoryView(QWidget):
    restored = Signal()

    def __init__(self, history: History | None = None, parent=None):
        super().__init__(parent)
        self.history = history or History()
        self.drives: list[Drive] = []

        self.batches = QTreeWidget()
        self.batches.setAccessibleName("Changes")
        self.batches.setHeaderLabels(["When", "What", "Files", "Space freed", "Status"])
        self.batches.setRootIsDecorated(False)
        self.batches.currentItemChanged.connect(self._show_ops)

        self.ops = QTreeWidget()
        self.ops.setAccessibleName("Files in this change")
        self.ops.setHeaderLabels(["File", "Moved to", "Status", "Size", "Note"])
        self.ops.setRootIsDecorated(False)
        self.ops.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.ops.setTextElideMode(Qt.ElideMiddle)

        self.restore_all = QPushButton("Undo whole batch")
        self.restore_all.clicked.connect(lambda: self._restore(selected_only=False))
        self.restore_sel = QPushButton("Undo selected files")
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

        self.note = QLabel("Every change mediasweep makes is listed here and can be undone. "
                           "Undo never overwrites anything and skips files you've changed since.")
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
            freed = human_size(b.freed) if b.kind == "trash" else ""
            count = (f"{b.folders} folder{'' if b.folders == 1 else 's'}" if b.kind == "empty-folders"
                     else str(b.count))
            it = QTreeWidgetItem([when, b.title, count, freed, b.status])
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

        def show(uuid: str, label: str | None, rel: str | None) -> str:
            if rel is None:
                return ""
            mp = mounts.get(uuid)
            return os.path.join(mp, rel) if mp else f"{label or uuid}: {rel}"

        for op in self.history.ops(bid):
            shown = show(op.drive_uuid, op.drive_label, op.src_rel)
            if op.op == "trash":
                target = "Trash"
            elif op.op in ("mkdir", "rmdir"):
                target = ""
            else:
                target = show(op.target_drive, op.dst_drive_label or op.drive_label, op.dst_rel)
            it = QTreeWidgetItem([shown, target, status_text(op), human_size(op.size) if op.size else "",
                                  op.error or ""])
            it.setToolTip(0, shown)
            it.setToolTip(1, target if op.op != "trash" else f"In Trash as: {op.dst_rel}")
            it.setData(0, ROLE_ID, op.id)
            if op.status != DONE or op.op in ("mkdir", "rmdir"):
                it.setFlags(it.flags() & ~Qt.ItemIsSelectable)
            self.ops.addTopLevelItem(it)
        hdr = self.ops.header()
        hdr.setSectionResizeMode(0, QHeaderView.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.Interactive)
        self.ops.setColumnWidth(0, 420)
        self.ops.setColumnWidth(1, 420)
        self.ops.resizeColumnToContents(2)

    def undo(self, batch_id: int) -> None:
        """Undo a whole batch (Home's Undo button)."""
        for i in range(self.batches.topLevelItemCount()):
            it = self.batches.topLevelItem(i)
            if it.data(0, ROLE_ID) == batch_id:
                self.batches.setCurrentItem(it)
                self._restore(selected_only=False)
                return

    def _restore(self, selected_only: bool) -> None:
        bid = self._current_batch()
        if bid is None:
            return
        ids = {it.data(0, ROLE_ID) for it in self.ops.selectedItems()} if selected_only else None
        if selected_only and not ids:
            self.note.setText("Select one or more files to undo first.")
            return
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            rep = undo_batch(self.history, bid, self.drives, op_ids=ids)
        finally:
            QGuiApplication.restoreOverrideCursor()
        self.reload()
        msg = f"Put back {rep.undone} file{'s' if rep.undone != 1 else ''}."
        if rep.problems:
            msg += f" {len(rep.problems)} couldn't be put back:\n\n" + "\n".join(
                f"• {os.path.basename(p)}: {why}" for p, why in rep.problems[:20])
            QMessageBox.warning(self, "Undo", msg)
        self.note.setText(msg.split("\n")[0])
        if rep.undone:
            self.restored.emit()

    def _open_log(self) -> None:
        bid = self._current_batch()
        b = self.history.batch(bid) if bid is not None else None
        if b and b.log_path and os.path.exists(b.log_path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(b.log_path))
