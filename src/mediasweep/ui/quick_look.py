"""Quick Look: Space on a file shows it big, like Files' preview. Arrows step through the list it came from (and move
that list's selection with it); Space or Esc closes. Only reads the file."""

from __future__ import annotations

import os
from datetime import datetime

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout

from ..core.media import thumbs
from . import file_actions, theme, widgets
from .compare_dialog import IMAGE_EXT, load_image
from .fmt import human_size
from .icons import FILE_TYPES, file_icon_name, icon
from .thumb_loader import loader

BIG = QSize(1600, 1600)


class QuickLook(QDialog):
    moved = Signal(int)   # the index now shown, so the list can follow

    def __init__(self, paths: list[str], index: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Quick Look")
        self.setModal(False)
        self.paths, self.index = paths, index
        self._pix = QPixmap()
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignCenter)
        self.image.setMinimumSize(320, 240)
        self.image.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.image.setProperty("surface", "well")
        self.image.setAccessibleName("Preview")
        self.name = widgets.label("", "heading")
        self.name.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.where = widgets.label("", "muted")
        self.where.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.facts = widgets.label("", "small")
        self.count = widgets.label("", "muted")
        self.prev_btn = widgets.tool_button("chevron-left", "Previous (Left arrow)")
        self.next_btn = widgets.tool_button("chevron-right", "Next (Right arrow)")
        self.prev_btn.clicked.connect(lambda: self.step(-1))
        self.next_btn.clicked.connect(lambda: self.step(1))
        open_btn = widgets.button("Open", "", "external-link")
        open_btn.clicked.connect(lambda: file_actions.open_file(self.path))
        dir_btn = widgets.button("Show in folder", "", "folder-open")
        dir_btn.clicked.connect(lambda: file_actions.show_in_folder(self.path))
        for b in (open_btn, dir_btn, self.prev_btn, self.next_btn):
            b.setFocusPolicy(Qt.NoFocus)   # arrows and Space belong to the preview

        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self.name)
        text.addWidget(self.where)
        text.addWidget(self.facts)
        bottom = QHBoxLayout()
        bottom.addLayout(text, 1)
        bottom.addWidget(self.prev_btn)
        bottom.addWidget(self.count)
        bottom.addWidget(self.next_btn)
        bottom.addSpacing(theme.SPACE["l"])
        bottom.addWidget(open_btn)
        bottom.addWidget(dir_btn)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(theme.SPACE["l"], theme.SPACE["l"], theme.SPACE["l"], theme.SPACE["l"])
        lay.setSpacing(theme.SPACE["m"])
        lay.addWidget(self.image, 1)
        lay.addLayout(bottom)
        loader().ready.connect(self._thumb_ready)
        if parent is not None:
            g = parent.window().geometry()
            self.resize(int(g.width() * 0.75), int(g.height() * 0.8))
        self.show_index(index)

    @property
    def path(self) -> str:
        return self.paths[self.index]

    def step(self, d: int) -> None:
        i = self.index + d
        if 0 <= i < len(self.paths):
            self.show_index(i)
            self.moved.emit(i)

    def show_index(self, i: int) -> None:
        self.index = i
        p = self.path
        self.setWindowTitle(f"{os.path.basename(p)} — Quick Look")
        self.name.setText(os.path.basename(p))
        home = os.path.expanduser("~")
        folder = os.path.dirname(p)
        self.where.setText("~" + folder[len(home):] if folder.startswith(home + os.sep) else folder)
        self.count.setText(f"{i + 1:,} of {len(self.paths):,}" if len(self.paths) > 1 else "")
        self.prev_btn.setEnabled(i > 0)
        self.next_btn.setEnabled(i + 1 < len(self.paths))
        self._load()

    def _load(self) -> None:
        p = self.path
        ext = os.path.splitext(p)[1].lower()
        facts = []
        try:
            st = os.stat(p)
            facts += [human_size(st.st_size), f"modified {datetime.fromtimestamp(st.st_mtime):%-d %b %Y %H:%M}"]
        except OSError:
            facts.append("not there any more (unplugged, moved or trashed)")
            self._set(None)
            self.facts.setText(" · ".join(facts))
            return
        pix, real = QPixmap(), QSize()
        if ext in IMAGE_EXT or ext in thumbs.HEIC_EXTS:
            pix, real = load_image(p)
        elif thumbs.needs_helper(p):          # video, RAW: a frame / the embedded preview, made in the background
            pix = loader().pixmap(p, BIG) or QPixmap()
        if real.isValid():
            facts.insert(1, f"{real.width():,} × {real.height():,}")
        if ext in FILE_TYPES["video"]:
            facts.insert(1, "video: Open plays it")
        self.facts.setText(" · ".join(facts))
        self._set(pix if not pix.isNull() else None)

    def _set(self, pix: QPixmap | None) -> None:
        self._pix = pix or QPixmap()
        if pix is None:
            self.image.setPixmap(icon(file_icon_name(self.path), "muted").pixmap(96, 96))
        else:
            self._fit()

    def _fit(self) -> None:
        if not self._pix.isNull():
            dpr = self.devicePixelRatioF()
            s = self._pix.scaled(self.image.size() * dpr, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            s.setDevicePixelRatio(dpr)
            self.image.setPixmap(s)

    def _thumb_ready(self, path: str) -> None:
        if path == self.path and self._pix.isNull():
            self._load()

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._fit()

    def keyPressEvent(self, ev) -> None:
        k = ev.key()
        if k in (Qt.Key_Space, Qt.Key_Escape):
            self.close()
        elif k in (Qt.Key_Right, Qt.Key_Down):
            self.step(1)
        elif k in (Qt.Key_Left, Qt.Key_Up):
            self.step(-1)
        elif k == Qt.Key_Home:
            self.step(-self.index)
        elif k == Qt.Key_End:
            self.step(len(self.paths) - 1 - self.index)
        elif k in (Qt.Key_Return, Qt.Key_Enter):
            file_actions.open_file(self.path)
        else:
            super().keyPressEvent(ev)


_open: QuickLook | None = None


def quick_look(parent, paths: list[str], index: int, follow=None) -> QuickLook | None:
    """Open (or, if it's already showing, close) Quick Look. `follow(i)` is called as the user steps."""
    global _open
    if _open is not None:
        try:
            if _open.isVisible():
                _open.close()
                _open = None
                return None
        except RuntimeError:
            pass
    if not paths:
        return None
    ql = QuickLook(paths, max(0, min(index, len(paths) - 1)), parent)
    ql.setAttribute(Qt.WA_DeleteOnClose)
    if follow is not None:
        ql.moved.connect(follow)
    ql.show()
    ql.raise_()
    ql.activateWindow()
    _open = ql
    return ql
