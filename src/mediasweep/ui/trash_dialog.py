"""Confirmation before anything goes to the Trash: per-drive counts, space, destination, file list."""

from __future__ import annotations

import os
from html import escape

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHeaderView, QLabel, QTableWidget, QTableWidgetItem, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout,
)

from ..core import fsops
from ..core.dupes.trash_runner import TrashPlan, TrashReport
from .fmt import human_size, short_home
from . import theme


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
        theme.set_role(self.warning, "review")
        f = self.warning.font()
        f.setBold(True)
        self.warning.setFont(f)
        self.warning.setVisible(bool(warning))
        self.locked = QLabel(locked_text(plan))
        self.locked.setWordWrap(True)
        self.locked.setTextFormat(Qt.RichText)
        theme.set_role(self.locked, "review")
        self.locked.setVisible(bool(plan.locked))

        table = QTableWidget(len(plan.drives), 5)
        table.setAccessibleName("Space per drive")
        table.setHorizontalHeaderLabels(["Drive", "Files", "Space freed", "Free now → once emptied", "Goes to"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionMode(QTableWidget.NoSelection)
        table.setFocusPolicy(Qt.NoFocus)
        for row, s in enumerate(plan.drives.values()):
            cells = [s.name, str(s.files), human_size(s.freed), free_change(s.free_now, s.free_after_empty), s.trash_dir]
            if s.problem:
                blocked = sum(len(i.paths) for i in plan.blocked if i.drive_uuid == s.uuid)
                cells = [s.name, f"0 ({blocked} left alone)", "—", "—", f"Can't trash here: {s.problem}"]
            for col, text in enumerate(cells):
                it = QTableWidgetItem(text)
                if s.problem:
                    it.setForeground(theme.brush("trash"))
                table.setItem(row, col, it)
        table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        table.resizeColumnsToContents()
        table.setMaximumHeight(36 + 30 * max(1, len(plan.drives)))

        note = QLabel("Files on USB and external drives go to that drive's own hidden Trash folder "
                      f"(.Trash-{os.getuid()}), so nothing is copied onto the laptop.")
        note.setWordWrap(True)
        theme.set_role(note, "muted")

        files = QTreeWidget()
        files.setAccessibleName("Files to move to the Trash")
        files.setHeaderLabels(["File", "Size"])
        files.setRootIsDecorated(False)
        files.setTextElideMode(Qt.ElideMiddle)
        for item in plan.items:
            for i, p in enumerate(item.paths):
                label = short_home(p) if i == 0 else f"{short_home(p)}   (hard link to the same data)"
                size = human_size(item.file.entry.size) if i == 0 else ""
                row = QTreeWidgetItem([label, size])
                row.setToolTip(0, p)
                files.addTopLevelItem(row)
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
        lay.addWidget(self.locked)
        lay.addWidget(table)
        lay.addWidget(note)
        lay.addWidget(QLabel("<b>Files</b>"))
        lay.addWidget(files, 1)
        lay.addWidget(buttons)


def locked_hint(plan: TrashPlan) -> str:
    """Why those folders are read-only and what to do; the Windows explanation if any of them is on NTFS."""
    fstypes = {s.fstype for s in plan.drives.values() if any(i.drive_uuid == s.uuid for i in plan.locked)}
    return fsops.read_only_hint(next((t for t in fstypes if "ntfs" in t.lower()), next(iter(fstypes), "")))


def locked_text(plan: TrashPlan, most: int = 5) -> str:
    """Files left where they are because their folder is read-only: how many, which folders, why, what to do."""
    n = plan.locked_files
    if not n:
        return ""
    dirs = plan.locked_dirs
    shown = "<br>".join(f"&nbsp;&nbsp;{escape(short_home(d))}" for d in dirs[:most])
    more = f"<br>&nbsp;&nbsp;…and {len(dirs) - most} more" if len(dirs) > most else ""
    hint = locked_hint(plan)
    return (f"<b>{n} file{' stays' if n == 1 else 's stay'} where {'it is' if n == 1 else 'they are'}:</b> "
            f"{'its folder is' if n == 1 and len(dirs) == 1 else 'their folders are'} read-only. {escape(hint)}"
            f"<br>{shown}{more}")


class TrashDoneDialog(QDialog):
    """After trashing: what moved where, and how much space each drive gets back once its Trash is emptied."""

    def __init__(self, report: TrashReport, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Moved to Trash")
        self.resize(820, 420 if report.skipped else 320)
        n = report.trashed
        stopped = "Stopped part-way. " if report.cancelled else ""
        head = QLabel(f"<h3>{stopped}Moved {plural(n, 'file')} to the Trash</h3>"
                      f"They still take up space until the Trash is emptied: <b>{human_size(report.freed)}</b> "
                      "comes back then. Until you empty it, everything can be put back from <b>History</b>. "
                      "mediasweep never empties the Trash for you.")
        head.setWordWrap(True)

        rows = sorted(report.space.values(), key=lambda s: s.name.lower())
        self.table = table = QTableWidget(len(rows), 6)
        table.setAccessibleName("Space per drive")
        table.setHorizontalHeaderLabels(["Drive", "Moved", "Free now", "Its Trash holds", "Free once emptied", "Trash"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionMode(QTableWidget.NoSelection)
        table.setFocusPolicy(Qt.NoFocus)
        for row, s in enumerate(rows):
            holds = "?" if s.in_trash is None else human_size(s.in_trash)
            if s.in_trash is not None and s.earlier:
                holds += f" ({human_size(s.earlier)} from before)"
            cells = [s.name, f"{plural(s.files, 'file')}, {human_size(s.freed)}", size_or_dash(s.free_now), holds,
                     size_or_dash(s.free_after_empty), s.trash_dir]
            for col, text in enumerate(cells):
                table.setItem(row, col, QTableWidgetItem(text))
        table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        table.resizeColumnsToContents()
        table.setMaximumHeight(36 + 30 * max(1, len(rows)))

        how = QLabel("To get the space back, open the Trash in Files and choose <b>Empty</b>. "
                     "A USB or external drive's Trash is only emptied while that drive is plugged in.")
        how.setWordWrap(True)
        theme.set_role(how, "muted")

        lay = QVBoxLayout(self)
        lay.addWidget(head)
        lay.addWidget(table)
        lay.addWidget(how)
        if report.skipped:
            lay.addWidget(QLabel(f"<b>{plural(len(report.skipped), 'file')} left alone, for safety</b>"))
            skipped = QTreeWidget()
            skipped.setAccessibleName("Files left alone")
            skipped.setHeaderLabels(["File", "Why"])
            skipped.setRootIsDecorated(False)
            skipped.setTextElideMode(Qt.ElideMiddle)
            for p, why in report.skipped:
                skipped.addTopLevelItem(QTreeWidgetItem([p, why]))
            skipped.header().setSectionResizeMode(0, QHeaderView.Stretch)
            lay.addWidget(skipped, 1)
            log = QLabel(f"Full log: {report.log_path}")
            log.setTextInteractionFlags(Qt.TextSelectableByMouse)
            lay.addWidget(log)
        else:
            lay.addStretch(1)

        buttons = QDialogButtonBox()
        self.open_trash = buttons.addButton("Open Trash", QDialogButtonBox.ActionRole)
        self.open_trash.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("trash:///")))
        close = buttons.addButton(QDialogButtonBox.Close)
        close.setDefault(True)
        buttons.rejected.connect(self.accept)
        lay.addWidget(buttons)


def size_or_dash(n: int | None) -> str:
    return "—" if n is None else human_size(n)


def free_change(now: int | None, after: int | None) -> str:
    return "—" if now is None or after is None else f"{human_size(now)} → {human_size(after)}"


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"
