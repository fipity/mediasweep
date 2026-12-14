"""Left-hand panel: mounted drives, extra folders and skipped folders."""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QListWidget, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..core.config import DRIVE_PREFIX, Config
from ..core.drives import Drive, list_drives, mount_signature
from .fmt import fs_label, human_size

ROLE_KEY = Qt.UserRole + 1


def _heading(text: str) -> QLabel:
    from . import theme

    lbl = QLabel(text)
    theme.set_role(lbl, "heading")
    return lbl


class DrivesPanel(QWidget):
    drives_changed = Signal(list)  # list[Drive] now mounted

    def __init__(self, config: Config, parent=None):
        super().__init__(parent)
        self.config = config
        self.drives: list[Drive] = []
        self._sig = ""

        self.tree = QTreeWidget()
        self.tree.setAccessibleName("Drives and folders to look in")
        self.tree.setHeaderLabels(["Scan", "Size", "Free", "Type"])
        self.tree.setRootIsDecorated(False)
        self.tree.setTextElideMode(Qt.ElideMiddle)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)  # the name gets the room
        self.tree.itemChanged.connect(self._save_ticks)

        add_btn = QPushButton("Add folder…")
        add_btn.clicked.connect(self._add_folder)
        rm_btn = QPushButton("Remove folder")
        rm_btn.clicked.connect(self._remove_folder)
        row = QHBoxLayout()
        row.addWidget(add_btn)
        row.addWidget(rm_btn)

        self.excludes = QListWidget()
        self.excludes.setAccessibleName("Folders and names to skip")
        self.excludes.addItems(config.excluded)
        ex_add = QPushButton("Folder…")
        ex_add.setToolTip("Skip a folder: it and everything in it is never scanned")
        ex_add.clicked.connect(self._add_exclude)
        ex_pat = QPushButton("Name…")
        ex_pat.setToolTip("Skip every folder with this name, e.g. node_modules")
        ex_pat.clicked.connect(self._add_exclude_name)
        ex_rm = QPushButton("Remove")
        ex_rm.clicked.connect(self._remove_exclude)
        ex_row = QHBoxLayout()
        for b in (ex_add, ex_pat, ex_rm):
            ex_row.addWidget(b)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(_heading("Drives and folders to scan"))
        lay.addWidget(self.tree, 3)
        lay.addLayout(row)
        lay.addWidget(_heading("Skipped folders"))
        lay.addWidget(self.excludes, 2)
        lay.addLayout(ex_row)

        self.refresh()
        # Watch for USB sticks being plugged in or pulled out.
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll_mounts)
        self._timer.start(2000)

    # Mount watching ---------------------------------------------------------

    def _poll_mounts(self) -> None:
        if mount_signature() != self._sig:
            self.refresh()

    def refresh(self) -> None:
        self._sig = mount_signature()
        self.drives = list_drives()
        self._rebuild()
        self.drives_changed.emit(self.drives)

    def _rebuild(self) -> None:
        ticked = set(self.config.scan_roots)
        self.tree.blockSignals(True)
        self.tree.clear()
        for d in self.drives:
            kind = "USB / external" if d.removable else "Internal"
            it = QTreeWidgetItem([d.display_name, human_size(d.size), human_size(d.free_bytes()), fs_label(d.fstype)])
            it.setToolTip(0, f"{kind}\nMounted at {d.mountpoint}\nUUID {d.uuid}")
            it.setData(0, ROLE_KEY, DRIVE_PREFIX + d.uuid)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(0, Qt.Checked if DRIVE_PREFIX + d.uuid in ticked else Qt.Unchecked)
            self.tree.addTopLevelItem(it)
        for path in self.config.scan_roots:
            if path.startswith(DRIVE_PREFIX):
                continue
            it = QTreeWidgetItem([path, "", "", "folder"])
            it.setData(0, ROLE_KEY, path)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            missing = not os.path.isdir(path)
            it.setCheckState(0, Qt.Unchecked if missing else Qt.Checked)
            if missing:
                it.setToolTip(0, "Not available right now (drive unplugged?)")
                it.setDisabled(True)
            self.tree.addTopLevelItem(it)
        for c in range(1, 4):
            self.tree.resizeColumnToContents(c)
        self.tree.blockSignals(False)

    # Selection ---------------------------------------------------------------

    def _save_ticks(self, *_):
        roots = []
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            key = it.data(0, ROLE_KEY)
            if key.startswith(DRIVE_PREFIX):
                if it.checkState(0) == Qt.Checked:
                    roots.append(key)
            else:
                roots.append(key)  # folders stay listed; unticked ones are kept but not scanned
        # Keep ticks for drives that are currently unplugged.
        mounted = {DRIVE_PREFIX + d.uuid for d in self.drives}
        roots += [r for r in self.config.scan_roots if r.startswith(DRIVE_PREFIX) and r not in mounted]
        self.config.scan_roots = list(dict.fromkeys(roots))
        self.config.save()

    def selected_roots(self) -> list[str]:
        by_key = {DRIVE_PREFIX + d.uuid: d.mountpoint for d in self.drives}
        out = []
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if it.checkState(0) != Qt.Checked or it.isDisabled():
                continue
            key = it.data(0, ROLE_KEY)
            out.append(by_key.get(key, key))
        return out

    def _add_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Choose a folder to scan", os.path.expanduser("~"))
        if path and path not in self.config.scan_roots:
            self.config.scan_roots.append(path)
            self.config.save()
            self._rebuild()

    def _remove_folder(self):
        it = self.tree.currentItem()
        if not it:
            return
        key = it.data(0, ROLE_KEY)
        if key.startswith(DRIVE_PREFIX):
            return
        self.config.scan_roots = [r for r in self.config.scan_roots if r != key]
        self.config.save()
        self._rebuild()

    # Exclusions --------------------------------------------------------------

    def _set_excludes(self, items: list[str]) -> None:
        self.config.excluded = items
        self.config.save()
        self.excludes.clear()
        self.excludes.addItems(items)

    def _add_exclude(self):
        path = QFileDialog.getExistingDirectory(self, "Choose a folder to skip", os.path.expanduser("~"))
        if path:
            self._set_excludes(self.config.excluded + [path])

    def _add_exclude_name(self):
        name, ok = QInputDialog.getText(self, "Skip a folder name", "Folder name to skip everywhere:")
        name = name.strip().strip("/")
        if ok and name:
            self._set_excludes(self.config.excluded + [f"**/{name}"])

    def _remove_exclude(self):
        row = self.excludes.currentRow()
        if row >= 0:
            items = list(self.config.excluded)
            del items[row]
            self._set_excludes(items)
