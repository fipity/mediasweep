"""Drop folders on a page to start its tool on them (Home and Duplicates: look for duplicates; Movies & TV; Photos &
Videos; Files: move from that folder). While dragging, the page shows what dropping will do. Folders only: a drop
never changes anything by itself, it only starts the tool's (read-only) look."""

from __future__ import annotations

import os

from PySide6.QtCore import QEvent, QObject, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import theme
from .icons import icon


def folders_in(mime) -> list[str]:
    if not mime.hasUrls():
        return []
    return [u.toLocalFile() for u in mime.urls()
            if u.isLocalFile() and os.path.isdir(u.toLocalFile()) and not os.path.islink(u.toLocalFile())]


class _Overlay(QWidget):
    def __init__(self, page: QWidget, text: str):
        super().__init__(page)
        self.text = text
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hide()

    def paintEvent(self, _ev) -> None:
        c = theme.colours()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        p.setBrush(QColor(c.window))
        p.setOpacity(0.85)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(r, theme.RADIUS["card"], theme.RADIUS["card"])
        p.setOpacity(1.0)
        p.setBrush(theme.tint("accent", 0.12))
        pen = QPen(QColor(c.accent), 2, Qt.DashLine)
        p.setPen(pen)
        p.drawRoundedRect(r, theme.RADIUS["card"], theme.RADIUS["card"])
        icon("folder-input", "accent").paint(p, int(r.center().x() - 24), int(r.center().y() - 60), 48, 48)
        f = p.font()
        f.setPixelSize(theme.TYPE["heading"][0])
        f.setWeight(f.Weight.DemiBold)
        p.setFont(f)
        p.setPen(QColor(c.text))
        p.drawText(QRectF(r.left(), r.center().y() + 4, r.width(), 30), Qt.AlignCenter, self.text)


class DropZone(QObject):
    """page accepts folder drops; on_drop(folders) runs the tool."""

    def __init__(self, page: QWidget, text: str, on_drop):
        super().__init__(page)
        self.page, self.on_drop = page, on_drop
        self.overlay = _Overlay(page, text)
        page.setAcceptDrops(True)
        page.installEventFilter(self)

    def eventFilter(self, obj, ev) -> bool:
        t = ev.type()
        if t in (QEvent.DragEnter, QEvent.DragMove):
            if folders_in(ev.mimeData()):
                ev.acceptProposedAction()
                if not self.overlay.isVisible():
                    self.overlay.setGeometry(self.page.rect())
                    self.overlay.show()
                    self.overlay.raise_()
                return True
            return False
        if t == QEvent.DragLeave:
            self.overlay.hide()
            return False
        if t == QEvent.Drop:
            self.overlay.hide()
            folders = folders_in(ev.mimeData())
            if folders:
                ev.acceptProposedAction()
                self.on_drop(folders)
                return True
        if t == QEvent.Resize and self.overlay.isVisible():
            self.overlay.setGeometry(self.page.rect())
        return False
