"""Space page: the Review step. A block map of the open folder on top, a path bar, and two lists (Biggest folders /
Biggest files) under a switch; ticks are shared by all three and the footer says what ticking them would free.
.options and .find_btn go on Choose.

Looking only reads. Ticked folders and files go to their drive's Trash through the journaled executor, with Undo.
"""

from __future__ import annotations

import os

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRectF, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QHeaderView, QStackedWidget, QStyledItemDelegate, QTreeView,
                               QVBoxLayout, QWidget)

from ..core import space
from ..core.config import Config
from ..core.drives import drive_for_path
from ..core.plan import validate
from ..core.scanner import ScanControl
from ..core.scanstats import category
from . import errors, icons, theme, widgets
from .fmt import human_size, human_time
from .space_dialog import ConfirmSpaceDialog, plural
from .treemap import MapItem, TreeMap, dominant_kind
from .workers import ApplyJob, SpaceJob

HINT = ("Looking only reads your drives. You'll see what takes the space first, and nothing goes to the Trash until "
        "you say so. Anything moved can be put back from History.")
SEP = " ▸ "
COVERED = "Goes with the ticked folder it's in"


class _Bars(QStyledItemDelegate):
    """The size column: a soft bar behind the number, as long as the row's share of the biggest row."""

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self.model = model

    def paint(self, p, opt, index) -> None:
        share = self.model.share(index.row())
        if share > 0:
            r = QRectF(opt.rect.adjusted(2, 3, -2, -3))
            p.save()
            p.setRenderHint(p.RenderHint.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.tint("accent", 0.18)))     # text keeps its contrast on this light tint
            p.drawRoundedRect(QRectF(r.x(), r.y(), max(3.0, r.width() * share), r.height()), 3, 3)
            p.restore()
        super().paint(p, opt, index)


class _Model(QAbstractTableModel):
    HEAD: tuple[str, ...] = ()

    def __init__(self, view: "SpaceView"):
        super().__init__()
        self.view = view
        self.rows: list = []

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(self.HEAD)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.HEAD[section]
        return None

    def set_rows(self, rows: list) -> None:
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def refresh(self) -> None:
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, len(self.HEAD) - 1))

    def share(self, row: int) -> float:
        top = max((self._size(r) for r in self.rows), default=0)
        return self._size(self.rows[row]) / top if top > 0 else 0.0

    def _size(self, r) -> int:
        raise NotImplementedError

    def _path(self, r) -> str:
        raise NotImplementedError

    def _why_not(self, r) -> str:
        raise NotImplementedError

    def flags(self, index):
        f = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        r = self.rows[index.row()]
        if index.column() == 0 and not self._why_not(r) and not self.view.covered(self._path(r)):
            f |= Qt.ItemIsUserCheckable
        return f

    def _check(self, r):
        path = self._path(r)
        return Qt.Checked if path in self.view._ticks or self.view.covered(path) else Qt.Unchecked

    def setData(self, index, value, role=Qt.EditRole) -> bool:
        if role != Qt.CheckStateRole or index.column() != 0:
            return False
        on = Qt.CheckState(value) == Qt.Checked if not isinstance(value, bool) else value
        return self.view.set_ticked(self._path(self.rows[index.row()]), on)


class Smaller:
    """The folders tab's last row: files under 1 MiB straight inside the open folder, not listed one by one."""

    def __init__(self, files: int, size: int):
        self.files, self.bytes = files, size
        self.name = f"{files:,} smaller file{'' if files == 1 else 's'}"


TOO_SMALL = "Files under 1 MB are counted here, not listed one by one"


class FolderModel(_Model):
    """The open folder's subfolders, its files of 1 MB or more, and one row for the smaller files."""

    HEAD = ("Name", "Size", "Files", "Notes")

    def _size(self, r) -> int:
        return r.size if isinstance(r, space.SpaceFile) else r.bytes

    def _path(self, r) -> str:
        return "" if isinstance(r, Smaller) else r.path

    def _why_not(self, r) -> str:
        if isinstance(r, Smaller):
            return TOO_SMALL
        if isinstance(r, space.SpaceFile):
            return self.view.result.file_why_not(r)
        return r.why_not

    def flags(self, index):
        if isinstance(self.rows[index.row()], Smaller):
            return Qt.ItemIsEnabled
        return super().flags(index)

    def data(self, index, role=Qt.DisplayRole):
        r, col = self.rows[index.row()], index.column()
        is_file, small = isinstance(r, space.SpaceFile), isinstance(r, Smaller)
        if role == Qt.DisplayRole:
            if col == 0:
                return os.path.basename(r.path) if is_file else r.name
            if col == 1:
                return human_size(self._size(r))
            if col == 2:
                return "" if is_file else f"{r.files:,}"
            if col == 3:
                return "" if small else self.view.file_notes(r) if is_file else self.view.folder_notes(r)
        elif role == Qt.CheckStateRole and col == 0 and not small:
            return self._check(r)
        elif role == Qt.DecorationRole and col == 0:
            return icons.icon("file" if is_file or small else "folder", "muted")
        elif role == Qt.ToolTipRole:
            if col == 0:
                return self._why_not(r) or (COVERED if self.view.covered(r.path) else r.path)
            if col == 3 and not small:
                drive = self.view.result.folders[r.folder].drive if is_file else r.drive
                return self.view.copy_tip(drive)
        elif role == Qt.ForegroundRole and col == 3 and not is_file and not small and r.unreadable:
            return theme.colour("review")
        elif role == Qt.TextAlignmentRole and col in (1, 2):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None


class FileModel(_Model):
    HEAD = ("File", "Folder", "Size", "Changed", "Copies")

    def _size(self, f) -> int:
        return f.size

    def _path(self, f) -> str:
        return f.path

    def _why_not(self, f) -> str:
        return self.view.result.file_why_not(f)

    def data(self, index, role=Qt.DisplayRole):
        f, col = self.rows[index.row()], index.column()
        if role == Qt.DisplayRole:
            if col == 0:
                return os.path.basename(f.path)
            if col == 1:
                drive = self.view.result.folders[f.folder].drive
                rel = os.path.relpath(os.path.dirname(f.path), drive.mountpoint)
                return drive.display_name if rel == "." else rel
            if col == 2:
                return human_size(f.size)
            if col == 3:
                return human_time(f.mtime_ns)
            if col == 4:
                return self.view.file_notes(f)
        elif role == Qt.CheckStateRole and col == 0:
            return self._check(f)
        elif role == Qt.ToolTipRole:
            if col == 0:
                return self._why_not(f) or (COVERED if self.view.covered(f.path) else f.path)
            if col == 4:
                return self.view.copy_tip(self.view.result.folders[f.folder].drive)
        elif role == Qt.TextAlignmentRole and col == 2:
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None


def _list(model: _Model, size_col: int) -> QTreeView:
    v = QTreeView()
    v.setRootIsDecorated(False)
    v.setUniformRowHeights(True)
    v.setAlternatingRowColors(True)
    v.setModel(model)
    v.setItemDelegateForColumn(size_col, _Bars(model, v))
    v.header().setStretchLastSection(True)
    v.header().setSectionResizeMode(0, QHeaderView.Interactive)
    v.setColumnWidth(0, 320)
    return v


class SpaceView(QWidget):
    stage = Signal(str)                    # scan / review / apply / done / choose
    progressed = Signal(str, int, int, str)
    said = Signal(str)
    applied = Signal()

    def __init__(self, drives_panel, config: Config, parent=None):
        super().__init__(parent)
        self.drives_panel = drives_panel
        self.config = config
        self.control: ScanControl | None = None
        self.result: space.SpaceResult | None = None
        self.current: int | None = None     # open folder id; None = the chosen folders side by side
        self.last_report = None
        self.last_message = ""
        self._ticks: dict[str, bool] = {}   # ticked paths, in the order they were ticked
        self._token = 0
        # Choose step
        self.options = QWidget()
        ol = QVBoxLayout(self.options)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.addWidget(widgets.label(
            "Shows the biggest folders and files. Tick whole folders or single files to move them to the Trash. "
            "Drive tops, the folders you chose, your home folders, libraries, hidden folders and the insides of "
            "code projects can't be ticked as a whole; open them to pick what's inside.", "muted", wrap=True))
        self.find_btn = widgets.button("Look at what takes space", "big", "hard-drive")
        self.find_btn.clicked.connect(lambda: self.find())
        # Review step
        self.up_btn = widgets.tool_button("chevron-left", "Up one folder (Backspace)")
        self.up_btn.setShortcut("Backspace")
        self.up_btn.setAccessibleName("Up one folder")
        self.up_btn.clicked.connect(self.go_up)
        self.path_bar = widgets.label("", "heading")
        self.path_bar.setAccessibleName("Open folder")
        self.hint = widgets.label("", "muted", wrap=True)
        self.map = TreeMap()
        self.map.opened.connect(lambda key: self._open_path(key))
        self.map.toggled.connect(lambda key: self.set_ticked(key, key not in self._ticks))
        self.tabs = widgets.Segmented([("folders", "Biggest folders", "folder"), ("files", "Biggest files", "file")])
        self.tabs.setAccessibleName("Show")
        self.folder_model, self.file_model = FolderModel(self), FileModel(self)
        self.folders_list = _list(self.folder_model, 1)
        self.folders_list.setAccessibleName("Biggest folders")
        self.folders_list.doubleClicked.connect(self._list_open)
        self.files_list = _list(self.file_model, 2)
        self.files_list.setAccessibleName("Biggest files")
        self.lists = QStackedWidget()
        self.lists.addWidget(self.folders_list)
        self.lists.addWidget(self.files_list)
        self.tabs.changed.connect(lambda k: self.lists.setCurrentIndex(0 if k == "folders" else 1))
        self.footer = widgets.label("Nothing ticked", "", wrap=True)
        self.footer.setAccessibleName("Ticked")
        self.trash_btn = widgets.button("Move to Trash…", "danger", "trash-2")
        self.trash_btn.setEnabled(False)
        self.trash_btn.clicked.connect(self.apply)
        top = QHBoxLayout()
        top.addWidget(self.up_btn)
        top.addWidget(self.path_bar, 1)
        bottom = QHBoxLayout()
        bottom.addWidget(self.footer, 1)
        bottom.addWidget(self.trash_btn)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(top)
        lay.addWidget(self.map, 3)
        lay.addWidget(self.hint)
        lay.addWidget(self.tabs, 0, Qt.AlignLeft)
        lay.addWidget(self.lists, 4)
        lay.addLayout(bottom)

    # --- look ----------------------------------------------------------------------------------------------

    def find(self, roots: list[str] | None = None) -> None:
        roots = roots or self.drives_panel.selected_roots()
        if not roots:
            self.said.emit("Tick a drive or folder first.")
            return
        self._token += 1
        token = self._token
        self.control = ScanControl()
        job = SpaceJob(roots, self.drives_panel.drives, self.config, self.control)
        job.signals.progress.connect(lambda *a: token == self._token and self.progressed.emit(*a))
        job.signals.finished.connect(lambda res: self._found(res, token))
        job.signals.cancelled.connect(lambda: self._stopped(token))
        job.signals.failed.connect(lambda tb: self._find_failed(tb, token))
        self._job = job
        self.stage.emit("scan")
        QThreadPool.globalInstance().start(job)

    def cancel(self) -> None:
        if self.control:
            self.control.cancel()

    def _found(self, res: space.SpaceResult, token: int) -> None:
        if token != self._token:
            return
        self.control = None
        gone = [d.display_name for d in self.drives_panel.drives if d.uuid in res.stale_drives]
        unplugged = ""
        if gone:
            one = len(gone) == 1
            unplugged = (f"{' and '.join(gone)} {'was' if one else 'were'} unplugged while looking, so nothing was "
                         f"found on {'it' if one else 'them'}. Plug {'it' if one else 'them'} in and look again.")
        if not res.roots:
            self.said.emit(unplugged or "Nothing to show there.")
            self.stage.emit("choose")
            return
        if unplugged:
            self.said.emit(unplugged)
        self.result = res
        self._ticks = {}
        self.current = res.roots[0] if len(res.roots) == 1 else None
        self.tabs.set("folders")
        self._show()
        self.stage.emit("review")

    def _stopped(self, token: int) -> None:
        if token == self._token:
            self.control = None
            self.said.emit("Stopped. Nothing was changed.")
            self.stage.emit("choose")

    def _find_failed(self, tb: str, token: int) -> None:
        if token != self._token:
            return
        self.control = None
        errors.show_failure(tb, "looking at what takes space", self)
        self.stage.emit("choose")

    # --- moving around -------------------------------------------------------------------------------------

    def open_folder(self, fid: int | None) -> None:
        self.current = fid
        self._show()

    def _open_path(self, path: str) -> None:
        fid = self.result.by_path.get(os.path.normpath(path)) if self.result else None
        if fid is not None:
            self.open_folder(fid)

    def _list_open(self, index) -> None:
        if index.isValid() and isinstance(self.folder_model.rows[index.row()], space.Folder):
            self.open_folder(self.folder_model.rows[index.row()].id)

    def go_up(self) -> None:
        if self.result is None or self.current is None:
            return
        parent = self.result.folders[self.current].parent
        if parent >= 0:
            self.open_folder(parent)
        elif len(self.result.roots) > 1:
            self.open_folder(None)

    def _crumbs(self) -> str:
        if self.current is None:
            return "The chosen folders"
        chain = []
        fid = self.current
        while fid >= 0:
            chain.append(self.result.folders[fid])
            fid = self.result.folders[fid].parent
        root = chain[-1]
        rel = os.path.relpath(root.path, root.drive.mountpoint)
        names = [root.drive.display_name] + ([] if rel == "." else rel.split(os.sep))
        return SEP.join(names + [f.name for f in reversed(chain[:-1])])

    def _show(self) -> None:
        res = self.result
        if res is None:
            return
        if self.current is None:
            folders = sorted((res.folders[r] for r in res.roots), key=lambda f: -f.bytes)
            files = sorted((f for r in res.roots for f in res.biggest_files(r)), key=lambda f: -f.size)[:200]
            here = []
        else:
            folders = res.children(self.current)
            files = res.biggest_files(self.current)
            here = res.files_in(self.current)
        cur = res.folders[self.current] if self.current is not None else None
        small = Smaller(cur.small_files, cur.small_bytes) if cur is not None and cur.small_files else None
        self.path_bar.setText(self._crumbs())
        self.up_btn.setEnabled(self.current is not None and (res.folders[self.current].parent >= 0
                                                             or len(res.roots) > 1))
        items = [MapItem(f.path, f.name, f.bytes, dominant_kind(f.cats), f.path in self._ticks) for f in folders]
        items += [MapItem(f.path, os.path.basename(f.path), f.size, category(f.path), f.path in self._ticks,
                          can_open=False) for f in here]
        if small is not None:
            items.append(MapItem("", small.name, small.bytes, "smaller", can_open=False))
        self.map.set_items(items)
        rows = sorted([*folders, *here], key=lambda r: -(r.size if isinstance(r, space.SpaceFile) else r.bytes))
        self.folder_model.set_rows(rows + ([small] if small is not None else []))
        self.file_model.set_rows(files)
        drives = {res.folders[r].drive.uuid: res.folders[r].drive for r in res.roots}
        words = [res.copies.scan_words(d) for d in drives.values()] if res.copies else []
        if words and all(words):
            self.hint.setText(f"Copies come from {words[0]}.")
        else:
            self.hint.setText("Run a duplicate scan of this drive to see which files have a copy elsewhere.")
        self._footer()

    # --- ticks ---------------------------------------------------------------------------------------------

    def covered(self, path: str) -> bool:
        """Inside a ticked folder (so it goes with it)."""
        return any(path != t and path.startswith(t.rstrip("/") + "/") for t in self._ticks)

    def set_ticked(self, path: str, on: bool) -> bool:
        """The one place a tick changes, for the map and both lists. False if it may not be ticked."""
        if self.result is None:
            return False
        path = os.path.normpath(path)
        if on:
            hit = self.result.find(path)
            if hit is None or self.covered(path):
                return False
            if isinstance(hit, space.Folder) and hit.why_not:
                return False
            if isinstance(hit, space.SpaceFile) and self.result.file_why_not(hit):
                return False
            self._ticks[path] = True
            for t in [t for t in self._ticks if t.startswith(path.rstrip("/") + "/")]:
                self._ticks.pop(t)          # now inside a ticked folder: it goes with it
                self.map.set_ticked(t, False)
        else:
            if path not in self._ticks:
                return False
            self._ticks.pop(path)
        self.map.set_ticked(path, on)
        self.folder_model.refresh()
        self.file_model.refresh()
        self._footer()
        return True

    def ticked(self) -> list[str]:
        return list(self._ticks)

    def _space_of(self, drive) -> tuple[int | None, int]:
        """Free now and what's already in that drive's Trash, measured by the look's worker (never here)."""
        return self.result.space.get(drive.uuid, (None, 0))

    def _footer(self) -> None:
        paths = self.ticked()
        self.trash_btn.setEnabled(bool(paths))
        if not paths:
            self.footer.setText("Nothing ticked")
            return
        res = self.result
        by_drive: dict[str, list[str]] = {}
        drives = {}
        for p in paths:
            hit = res.find(p)
            d = hit.drive if isinstance(hit, space.Folder) else res.folders[hit.folder].drive
            by_drive.setdefault(d.uuid, []).append(p)
            drives[d.uuid] = d
        text = f"{len(paths):,} ticked · {human_size(res.freed_bytes(paths))}"
        for uuid, ps in by_drive.items():
            free_now, held = self._space_of(drives[uuid])
            if free_now is not None:
                text += (f" · {drives[uuid].display_name} would have "
                         f"{human_size(free_now + held + res.freed_bytes(ps))} free once the Trash is emptied")
        unreadable = sum(f.unreadable for p in paths if isinstance(f := res.find(p), space.Folder))
        if unreadable:
            text += f". {plural(unreadable, 'folder')} inside couldn't be read; they'll go to the Trash too"
        self.footer.setText(text)

    # --- words for the lists -------------------------------------------------------------------------------

    def folder_notes(self, f: space.Folder) -> str:
        notes = []
        if f.unreadable:
            notes.append(f"⚠ {plural(f.unreadable, 'folder')} couldn't be read")
        if f.no_copy_bytes:
            notes.append(f"{human_size(f.no_copy_bytes)} with no copy found")
        elif f.copy_bytes:
            notes.append(f"{human_size(f.copy_bytes)} also elsewhere")
        if f.why_not and f.why_not != space.UNREADABLE:
            notes.append(f.why_not)
        return " · ".join(notes)

    def file_notes(self, f: space.SpaceFile) -> str:
        if f.mark == space.NO_COPY:
            return "Only copy"
        if f.mark == space.COPY and self.result.copies is not None:
            drive = self.result.folders[f.folder].drive
            rel = os.path.relpath(f.path, drive.mountpoint)
            where = {(drive_for_path(t, self.drives_panel.drives) or drive).display_name
                     for t in self.result.copies.twins(drive, rel)}
            return "Also on " + ", ".join(sorted(where))
        return ""

    def copy_tip(self, drive) -> str:
        words = self.result.copies.scan_words(drive) if self.result and self.result.copies else ""
        return f"From {words}" if words else "No duplicate scan of this drive yet"

    # --- trash ---------------------------------------------------------------------------------------------

    def apply(self) -> None:
        if self.result is None or not self._ticks:
            return
        plan = validate(space.build_plan(self.result, self.ticked()))
        dlg = ConfirmSpaceDialog(plan, self.result, self)
        if dlg.exec() != QDialog.Accepted or not plan.active():
            return
        self._sizes = {m.src: self.result.freed_bytes([m.src]) for m in plan.active()}
        self.control = ScanControl()
        job = ApplyJob(plan, self.control)
        job.signals.progress.connect(lambda i, k, p: self.progressed.emit("Moving to the Trash", i + 1, k, p))
        job.signals.finished.connect(self._applied)
        job.signals.failed.connect(self._apply_failed)
        self._job = job
        self.stage.emit("apply")
        QThreadPool.globalInstance().start(job)

    def _applied(self, report) -> None:
        self.control = None
        moved = sum(self._sizes.get(p, 0) for p in report.trashed)
        msg = f"Moved {plural(len(report.trashed), 'item')} ({human_size(moved)}) to the Trash"
        if report.cancelled:
            msg = "Stopped part way. " + msg
        msg += ". The space comes back once the Trash is emptied; undo any time from History."
        if report.failed:
            msg += f" {len(report.failed):,} left alone: " + "; ".join(
                f"{os.path.basename(p)}: {why}" for p, why in report.failed[:5])
        for uuid, (free_now, held) in list(self.result.space.items()):
            drive = next((self.result.folders[r].drive for r in self.result.roots
                          if self.result.folders[r].drive.uuid == uuid), None)
            went = sum(self._sizes.get(p, 0) for p in report.trashed
                       if drive is not None and p.startswith(drive.mountpoint.rstrip("/") + "/"))
            self.result.space[uuid] = (drive.free_bytes() if drive else free_now, held + went)
        self.result.forget(report.trashed)
        for p in report.trashed:
            self._ticks.pop(os.path.normpath(p), None)
        self.last_report, self.last_message = report, msg
        self.applied.emit()
        self.stage.emit("done")

    def keep_looking(self) -> None:
        """Back to the review after trashing, without looking again (what went is taken out of the totals)."""
        if self.result is not None and self.current is not None and \
                self.result.folders[self.current].path not in self.result.by_path:
            self.current = self.result.roots[0] if len(self.result.roots) == 1 else None
        self._show()
        self.stage.emit("review")

    def _apply_failed(self, tb: str) -> None:
        self.control = None
        errors.show_failure(tb, "moving to the Trash", self)
        self.stage.emit("review")
