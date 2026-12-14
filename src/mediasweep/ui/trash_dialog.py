"""Confirmation before anything goes to the Trash: per-drive counts, space, destination, file list."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHeaderView, QLabel, QTableWidget, QTableWidgetItem, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout,
)

from ..core.dupes.trash_runner import TrashPlan
from .fmt import human_size


class ConfirmTrashDialog(QDialog):
    def __init__(self, plan: TrashPlan, parent=None, warning: str = ""):
        super().__init__(parent)
        n = plan.total_files
        self.setWindowTitle("Move to Trash")
        self.resize(820, 560)

        head = QLabel(f"<h3>Move {n} file{'s' if n != 1 else ''} to the Trash?</h3>"
                      f"This frees <b>{human_size(plan.total_freed)}</b> once the Trash is emptied. "
                      "Nothing is deleted: you can put everything back from <b>History</b> "
                      "(or from the Trash in the Files app). At least one copy of every group stays.")
        head.setWordWrap(True)
        self.warning = QLabel(warning)
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet("color: #b35c00; font-weight: bold")
        self.warning.setVisible(bool(warning))

        table = QTableWidget(len(plan.drives), 4)
        table.setHorizontalHeaderLabels(["Drive", "Files", "Space freed", "Goes to"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        for row, s in enumerate(plan.drives.values()):
            cells = [s.name, str(s.files), human_size(s.freed), s.trash_dir]
            if s.problem:
                blocked = sum(len(i.paths) for i in plan.blocked if i.drive_uuid == s.uuid)
                cells = [s.name, f"0 ({blocked} left alone)", "—", f"Can't trash here: {s.problem}"]
            for col, text in enumerate(cells):
                it = QTableWidgetItem(text)
                if s.problem:
                    it.setForeground(Qt.red)
                table.setItem(row, col, it)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        table.resizeColumnsToContents()
        table.setMaximumHeight(36 + 30 * max(1, len(plan.drives)))

        note = QLabel("Files on USB and external drives go to that drive's own hidden Trash folder "
                      "(.Trash-1000), so nothing is copied onto the laptop.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #555")

        files = QTreeWidget()
        files.setHeaderLabels(["File", "Size"])
        files.setRootIsDecorated(False)
        files.setTextElideMode(Qt.ElideMiddle)
        for item in plan.items:
            for i, p in enumerate(item.paths):
                label = p if i == 0 else f"{p}   (hard link to the same data)"
                size = human_size(item.file.entry.size) if i == 0 else ""
                files.addTopLevelItem(QTreeWidgetItem([label, size]))
            if item.freed == 0:
                files.addTopLevelItem(QTreeWidgetItem(
                    ["   ↳ frees no space: other hard links outside this scan still use the data", ""]))
        files.header().setSectionResizeMode(0, QHeaderView.Stretch)

        buttons = QDialogButtonBox()
        self.ok = buttons.addButton(f"Move {n} to Trash", QDialogButtonBox.AcceptRole)
        cancel = buttons.addButton(QDialogButtonBox.Cancel)
        cancel.setDefault(True)
        cancel.setFocus()
        self.ok.setAutoDefault(False)
        self.ok.setEnabled(n > 0)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addWidget(head)
        lay.addWidget(self.warning)
        lay.addWidget(table)
        lay.addWidget(note)
        lay.addWidget(QLabel("<b>Files</b>"))
        lay.addWidget(files, 1)
        lay.addWidget(buttons)


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"
