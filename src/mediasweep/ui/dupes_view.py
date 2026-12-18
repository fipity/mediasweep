"""Duplicate tabs (exact copies, similar photos, same movie in different quality):
groups, keep rules, manual ticks and a preview pane. One class, three kinds."""

from __future__ import annotations

import html
import os

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QHBoxLayout, QLabel, QLineEdit, QSplitter, QStackedWidget,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..core.drives import Drive
from ..core.media import thumbs
from ..core.dupes import similar_videos
from ..core.dupes.exact import DupFile, DupGroup, DupResult
from ..core.dupes.rules import KEEP_RULES, apply_rule, can_select
from .fmt import human_size, human_time, short_home
from .dupe_cards import GroupCards
from .thumb_loader import loader
from . import theme, widgets


def plural_word(n: int, word: str) -> str:
    return word if n == 1 else word + "s"

ROLE_FILE = Qt.UserRole + 1
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff"}


class PreviewPane(widgets.Card):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.image = QLabel("Select a file to preview it")
        self.image.setAlignment(Qt.AlignCenter)
        self.image.setMinimumSize(240, 200)
        self.image.setProperty("surface", "well")
        self.image.setAttribute(Qt.WA_StyledBackground, True)
        theme.set_role(self.image, "muted")
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.open_file = widgets.button("Open", "", "external-link")
        self.open_file.setAccessibleName("Open file")
        self.open_dir = widgets.button("Show in folder", "", "folder-open")
        self.open_dir.setAccessibleName("Open folder")
        self.open_file.clicked.connect(lambda: self._open(False))
        self.open_dir.clicked.connect(lambda: self._open(True))
        btns = QHBoxLayout()
        btns.addWidget(self.open_file)
        btns.addWidget(self.open_dir)
        self.lay.addWidget(self.image, 1)
        self.lay.addWidget(self.info)
        self.lay.addLayout(btns)
        self.setMinimumWidth(280)
        self.setMaximumWidth(420)
        self.path: str | None = None
        self._last: tuple | None = None
        loader().ready.connect(self._thumb_ready)
        self.show_file(None, "")
        widgets.OnTheme(self, lambda: self._last and self.show_file(*self._last))  # muted path follows the theme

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
            f"<b>{html.escape(os.path.basename(f.path))}</b>" + (f" · {f.details}" if f.details else ""),
            theme.span(html.escape(short_home(os.path.dirname(f.path))), "muted"),
            f"{drive_name} · {human_size(f.entry.size)}" + (f" · {dims}" if dims else ""),
            f"Modified {human_time(f.entry.mtime_ns)}",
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
    "similar": {"empty": "No similar photos or videos found.",
                "start": "Run a scan to find photos and videos that look alike (resized, re-saved, re-encoded or "
                         "burst shots).",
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
        self.summary.setTextFormat(Qt.RichText)
        self.rule = QComboBox()
        self.rule.setAccessibleName("Which copy to keep")
        for key in TEXTS[kind]["rules"]:
            self.rule.addItem(KEEP_RULES[key], key)
        self.rule_drive = QComboBox()
        self.rule_drive.setToolTip("Drive whose copy is kept")
        self.rule_drive.setAccessibleName("Drive whose copy is kept")
        self.rule.currentIndexChanged.connect(
            lambda: self.rule_drive.setVisible(self.rule.currentData() == "drive"))
        self.rule_drive.setVisible(False)
        apply_btn = widgets.button("Mark the extra copies" if kind == "exact" else "Mark all but one", "",
                                   "sparkles")
        apply_btn.setToolTip("Tick every copy except the one the rule keeps. You can change any tick by hand."
                             if kind == "exact" else
                             "In each group, tick everything except the one the rule keeps. Groups marked ⚠ "
                             "are left for you.\nThese are not identical copies: look before you trash.")
        apply_btn.clicked.connect(self.apply_rule)
        clear_btn = widgets.button("Keep all", "flat", "undo-2")
        clear_btn.setToolTip("Mark every file Keep again")
        clear_btn.clicked.connect(self.clear_selection)
        self.compare_btn = widgets.button("Compare…", "", "eye")
        self.compare_btn.setToolTip("See the selected group's photos side by side, zoomed together "
                                    "(or double-click a photo)")
        self.compare_btn.clicked.connect(self.compare)
        self.compare_btn.setVisible(kind != "versions")

        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter by name…")
        self.filter.setClearButtonEnabled(True)
        self.filter.setAccessibleName("Filter groups by name or folder")
        self.filter.setMinimumWidth(200)
        self.filter.setMaximumWidth(280)
        self.filter.textChanged.connect(self._filter_changed)
        self.mode_cards = widgets.tool_button("layout-grid", "Cards")
        self.mode_list = widgets.tool_button("list", "List (sortable columns)")
        modes = QButtonGroup(self)
        for i, b in enumerate((self.mode_cards, self.mode_list)):
            b.setCheckable(True)
            modes.addButton(b, i)
        self.mode_cards.setChecked(True)
        modes.idToggled.connect(lambda i, on: on and self.set_mode("cards" if i == 0 else "list"))

        top = QHBoxLayout()
        top.addWidget(self.summary, 1)
        top.addWidget(self.filter)
        top.addWidget(self.mode_cards)
        top.addWidget(self.mode_list)
        rules = QHBoxLayout()
        rules.setSpacing(theme.SPACE["s"])
        rules.addWidget(widgets.label("Keep", "muted"))
        rules.addWidget(self.rule)
        rules.addWidget(self.rule_drive)
        rules.addWidget(apply_btn)
        rules.addWidget(clear_btn)
        rules.addStretch(1)
        rules.addWidget(self.compare_btn)

        self.tree = QTreeWidget()
        self.tree.setAccessibleName("Duplicate groups")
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

        self.cards = GroupCards(self)
        self.cards.current_changed.connect(self._card_current)
        self.cards.toggle.connect(lambda path: self.set_ticked(path, path not in self.selected))
        self.cards.mark.connect(self.set_ticked)
        self.cards.peek.connect(self.quick_look)
        self.cards.menu.connect(self._file_menu)
        if kind != "versions":
            self.cards.activated.connect(self.compare)
        self.body = QStackedWidget()
        self.body.addWidget(self.cards)
        self.body.addWidget(self.tree)
        self._shown: list[int] = []

        self.preview = PreviewPane()
        split = QSplitter()
        split.addWidget(self.body)
        split.addWidget(self.preview)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setChildrenCollapsible(False)

        self.notice = QLabel()
        self.notice.setWordWrap(True)
        theme.set_role(self.notice, "review")
        self.ticked = widgets.label("", "")
        self.ticked.setTextFormat(Qt.RichText)
        self.trash_btn = widgets.button("Move to Trash…", "danger", "trash-2")
        self.trash_btn.setAccessibleName("Move the files marked Trash to the Trash")
        self.trash_btn.setEnabled(False)
        self.trash_btn.setToolTip("Shows exactly what will move, per drive, before anything happens.")
        self.trash_btn.clicked.connect(self.trash_requested)
        bottom = QHBoxLayout()
        bottom.addWidget(self.notice, 1)
        bottom.addWidget(self.ticked)
        bottom.addWidget(self.trash_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, theme.SPACE["s"], 0, 0)
        lay.addLayout(top)
        lay.addLayout(rules)
        lay.addWidget(split, 1)
        lay.addLayout(bottom)
        self._items: dict[str, QTreeWidgetItem] = {}

    def set_mode(self, mode: str) -> None:
        """'cards' (default) or 'list' (the old tree with columns). Same ticks in both."""
        self.body.setCurrentWidget(self.cards if mode == "cards" else self.tree)
        (self.mode_cards if mode == "cards" else self.mode_list).setChecked(True)
        if mode == "list":
            self._sync_tree()

    def mode(self) -> str:
        return "cards" if self.body.currentWidget() is self.cards else "list"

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
        if self.cards.current is None and self.cards.groups:
            self.cards.set_current(0, 0, ensure_visible=False)
        self._card_current(self.cards.current_file())   # never a file from the previous scan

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
        self._items = {}
        if r is None:
            self.tree.blockSignals(False)
            self.cards.set_groups([], [])
            return
        grey = theme.brush("faint")
        cols = self.tree.columnCount()
        for g in r.groups:
            n = len(g.files)
            drives = ", ".join(sorted(self.drive_names.get(u, u) for u in g.drive_uuids))
            if g.kind == "exact":
                label = f"{n} copies · {human_size(g.size)} each · {human_size(g.wasted)} wasted"
            elif g.kind == "similar":
                label = f"{n} similar {similar_videos.noun(g)} · {human_size(g.wasted)} to gain"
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
                self._items[f.path] = ci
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
        self._filter_changed()
        self._update_summary()

    def _filter_changed(self, *_) -> None:
        """Show only groups with a file whose name or folder contains the filter text (both views)."""
        r = self.result
        if r is None:
            return
        words = self.filter.text().casefold().split()
        shown = [i for i, g in enumerate(r.groups)
                 if not words or any(all(w in f.entry.relpath.casefold() for w in words) for f in g.files)]
        keep = set(shown)
        for i in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(i).setHidden(i not in keep)
        cur = self.cards.current_file()
        self._shown = shown
        self.cards.set_groups([r.groups[i] for i in shown], shown)
        if cur is not None:
            for gi, i in enumerate(shown):
                for fj, f in enumerate(r.groups[i].files):
                    if f.path == cur.path:
                        self.cards.current = (gi, fj)

    def set_ticked(self, path: str, on: bool) -> bool:
        """Mark one file Trash (on) or Keep. The last-copy guard lives here, for cards, list and Compare."""
        if self.result is None or path not in self._group_of:
            return False
        if on and path not in self.selected:
            group = self._group_of[path]
            if not can_select(group, self.selected, path, self.result.stale_drives):
                self.notice.setText("At least one copy in each group must stay (on a connected drive).")
                self.cards.refresh()
                return False
            self.selected.add(path)
        elif not on:
            self.selected.discard(path)
        it = self._items.get(path)
        if it is not None and it.flags() & Qt.ItemIsUserCheckable:
            self.tree.blockSignals(True)
            it.setCheckState(0, Qt.Checked if path in self.selected else Qt.Unchecked)
            self.tree.blockSignals(False)
        self.notice.setText("")
        self.cards.refresh()
        self._update_summary()
        return True

    def _sync_tree(self) -> None:
        self.tree.blockSignals(True)
        for path, it in self._items.items():
            if it.flags() & Qt.ItemIsUserCheckable:
                it.setCheckState(0, Qt.Checked if path in self.selected else Qt.Unchecked)
        self.tree.blockSignals(False)

    def _update_summary(self) -> None:
        r = self.result
        if r is None:
            return
        self.trash_btn.setEnabled(bool(self.selected))
        if not r.groups:
            self.summary.setText(TEXTS[self.kind]["empty"] + (
                f" ({r.skipped:,} files couldn't be read or are too plain or short to compare.)" if r.skipped else ""))
            self.ticked.setText("Nothing marked Trash yet")   # not what an earlier scan had marked
            self.selection_changed.emit(0, 0)
        else:
            sizes = {f.path: f.entry.size for g in r.groups for f in g.files}
            freed = sum(sizes[p] for p in self.selected)
            if self.kind == "exact":
                head = f"<b>{len(r.groups)}</b> {plural_word(len(r.groups), 'group')} · " \
                       f"<b>{human_size(r.total_wasted)}</b> wasted in total"
            else:
                head = (f"<b>{len(r.groups)}</b> {plural_word(len(r.groups), 'group')} · up to <b>{human_size(r.total_wasted)}</b> to gain. "
                        "<i>These are not identical copies: look at each one before trashing.</i>")
            self.summary.setText(head)
            self.ticked.setText(f"<b>{len(self.selected):,}</b> {plural_word(len(self.selected), 'file')} marked "
                                f"Trash · <b>{human_size(freed)}</b>" if self.selected else "Nothing marked Trash yet")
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
        if self.mode() == "cards":
            return self._shown[self.cards.current[0]] if self.cards.current and self._shown else 0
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
            if dlg.index in self._shown:
                self.cards.set_current(self._shown.index(dlg.index), 0)

    def clear_selection(self) -> None:
        self.selected = set()
        self.notice.setText("")
        self._rebuild()

    def _on_item_changed(self, item: QTreeWidgetItem, col: int) -> None:
        f: DupFile | None = item.data(0, ROLE_FILE)
        if f is None or col != 0:
            return
        on = item.checkState(0) == Qt.Checked
        if not self.set_ticked(f.path, on) and on:
            self.tree.blockSignals(True)
            item.setCheckState(0, Qt.Unchecked)
            self.tree.blockSignals(False)

    def _on_current(self, cur: QTreeWidgetItem | None, _prev) -> None:
        f = cur.data(0, ROLE_FILE) if cur else None
        top = cur.parent() or cur if cur else None
        gi = self.tree.indexOfTopLevelItem(top) if top is not None else -1
        if gi in self._shown:  # keep the cards on the same file, so switching views (or Compare) agrees
            row = self._shown.index(gi)
            files = self.result.groups[gi].files
            self.cards.current = (row, next((j for j, x in enumerate(files) if f and x.path == f.path), 0))
            self.cards.refresh()
        self._show(f)

    def quick_look(self) -> None:
        """Space: the current file big; arrows go through every file of the shown groups."""
        from .quick_look import quick_look

        files = [(i, j, f) for i, g in enumerate(self.cards.groups) for j, f in enumerate(g.files)]
        if not files or self.cards.current is None:
            return
        start = next((n for n, (i, j, _f) in enumerate(files) if (i, j) == tuple(self.cards.current)), 0)
        quick_look(self, [f.path for _i, _j, f in files], start,
                   lambda n: self.cards.set_current(files[n][0], files[n][1]))

    def _file_menu(self, f: DupFile, pos) -> None:
        from .file_actions import file_menu

        trash = f.path in self.selected
        extra = [("Keep this one" if trash else "Mark for the Trash", "check" if trash else "trash-2",
                  lambda: self.set_ticked(f.path, not trash))]
        if self.kind != "versions":
            extra.append(("Compare…", "eye", self.compare))
        file_menu(self, f.path, quick_look=self.quick_look, extra=extra).exec(pos)

    def _card_current(self, f: DupFile | None) -> None:
        it = self._items.get(f.path) if f else None
        if it is not None and self.tree.currentItem() is not it:
            self.tree.blockSignals(True)
            self.tree.setCurrentItem(it)
            self.tree.blockSignals(False)
        self._show(f)

    def _show(self, f: DupFile | None) -> None:
        if f is None:
            self.preview.show_file(None, "")
            return
        stale = bool(self.result and self.result.is_stale(f))
        self.preview.show_file(f, self.drive_names.get(f.entry.drive_uuid, f.entry.drive_uuid), stale)
