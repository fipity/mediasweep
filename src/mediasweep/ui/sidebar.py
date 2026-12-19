"""Sidebar navigation: one entry per page with an icon, a label and a count badge.

Collapses to icons only (with tooltips) on narrow windows or when the user folds it.
Keyboard: Tab reaches the list, Up/Down move, Enter/Space open; Ctrl+1-8 from anywhere.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QBoxLayout, QButtonGroup, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget,
)

from . import icons, theme
from .widgets import tool_button

PAGES = [  # key, label, icon, one-line description (tooltip)
    ("home", "Home", "house", "Your drives at a glance"),
    ("duplicates", "Duplicates", "copy", "Exact copies, similar photos, movie versions"),
    ("movies", "Movies & TV", "clapperboard", "Rename into Plex/Jellyfin folders"),
    ("photos", "Photos & Videos", "images", "Sort into event folders, import from a phone"),
    ("files", "Files", "folder-tree", "Move files to a folder, add subtitles"),
    ("empty", "Empty folders", "folder-x", "Find and remove empty folders"),
    ("space", "Space", "hard-drive", "What takes the space, and clearing it"),
    ("history", "History", "history", "Everything mediasweep changed, with Undo"),
    ("settings", "Settings", "settings", "Libraries, keys, theme, home area"),
]


class NavButton(QAbstractButton):
    def __init__(self, key: str, text: str, icon_name: str, tip: str, parent=None):
        super().__init__(parent)
        self.key, self.icon_name = key, icon_name
        self.setText(text)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(text)
        self.setAccessibleDescription(tip)
        self.setToolTip(tip)
        self.badge = 0
        self.compact = False
        self._hover = False
        self._keyboard_focus = False  # the focus ring shows only when you got here with the keyboard
        theme.manager().changed.connect(self.update)

    def focusInEvent(self, ev) -> None:
        self._keyboard_focus = ev.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)
        super().focusInEvent(ev)

    def keyPressEvent(self, ev) -> None:
        if ev.key() in (Qt.Key_Up, Qt.Key_Down):  # arrows move through the list, like a real sidebar
            group = self.group()
            buttons = group.buttons() if group else []
            i = buttons.index(self) + (1 if ev.key() == Qt.Key_Down else -1)
            if 0 <= i < len(buttons):
                buttons[i].setFocus(Qt.TabFocusReason)
            return
        if ev.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.click()
            return
        super().keyPressEvent(ev)

    def set_badge(self, n: int) -> None:
        if n != self.badge:
            self.badge = n
            self.setAccessibleName(self.text() + (f", {n} waiting" if n else ""))
            self.update()

    def sizeHint(self) -> QSize:
        return QSize(44 if self.compact else 200, 40)

    def enterEvent(self, ev) -> None:
        self._hover = True
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(ev)

    def paintEvent(self, _ev) -> None:
        c = theme.colours()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        on = self.isChecked()
        if on:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.mix(c.accent, c.sidebar, 0.16)))
            p.drawRoundedRect(r, theme.RADIUS["small"] + 2, theme.RADIUS["small"] + 2)
            p.setBrush(QColor(c.accent))
            p.drawRoundedRect(QRectF(r.x(), r.y() + 9, 3, r.height() - 18), 1.5, 1.5)
        elif self._hover:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c.card_hover))
            p.drawRoundedRect(r, theme.RADIUS["small"] + 2, theme.RADIUS["small"] + 2)
        if self.hasFocus() and self._keyboard_focus:
            p.setPen(QPen(QColor(c.accent), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), theme.RADIUS["small"] + 1, theme.RADIUS["small"] + 1)
        colour = "accent" if on else "muted"
        x = (r.width() - 20) / 2 + 1 if self.compact else 14
        icons.icon(self.icon_name, colour).paint(p, int(x), int(r.center().y() - 9), 20, 20)
        if not self.compact:
            f = QFont(self.font())
            f.setPixelSize(14)
            f.setWeight(QFont.DemiBold if on else QFont.Normal)
            p.setFont(f)
            p.setPen(QColor(c.accent if on else c.text))
            p.drawText(QRectF(46, 0, r.width() - 90, r.height() + 2), Qt.AlignVCenter | Qt.AlignLeft, self.text())
        if self.badge:
            text = f"{self.badge:,}" if self.badge < 100000 else "99k+"
            f = QFont(self.font())
            f.setPixelSize(11)
            f.setWeight(QFont.DemiBold)
            p.setFont(f)
            w = max(20, p.fontMetrics().horizontalAdvance(text) + 12)
            if self.compact:
                f.setPixelSize(10)
                p.setFont(f)
                w = max(16, p.fontMetrics().horizontalAdvance(text) + 8)
                pill = QRectF(r.right() - w + 2, r.y(), w, 14)
            else:
                pill = QRectF(r.right() - w - 8, r.center().y() - 9, w, 18)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c.accent))
            p.drawRoundedRect(pill, 9, 9)
            p.setPen(QColor(c.on_accent))
            p.drawText(pill, Qt.AlignCenter, text)


class Sidebar(QWidget):
    page_selected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("surface", "sidebar")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.compact = False
        self.user_compact = False
        self.buttons: dict[str, NavButton] = {}
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)

        self.logo = QLabel()
        self.logo.setPixmap(_app_pixmap(26, self.devicePixelRatioF()))
        self.logo.setFixedSize(26, 26)
        self.name = QLabel("mediasweep")
        theme.set_role(self.name, "heading")
        head = QHBoxLayout()
        head.setContentsMargins(10, 4, 4, 12)
        head.setSpacing(10)
        head.addWidget(self.logo)
        head.addWidget(self.name, 1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 16, 10, 12)
        lay.setSpacing(2)
        lay.addLayout(head)
        for key, text, icon_name, tip in PAGES:
            b = NavButton(key, text, icon_name, tip)
            b.clicked.connect(lambda _=False, k=key: self.page_selected.emit(k))
            self.group.addButton(b)
            self.buttons[key] = b
            if key == "settings":
                lay.addStretch(1)
            lay.addWidget(b)
        self.fold = tool_button("panel-left-close", "Show icons only")
        self.fold.clicked.connect(self.toggle)
        self.menu_btn = tool_button("menu", "Main menu")   # the window fills in its menu
        self.menu_btn.setPopupMode(QToolButton.InstantPopup)
        self.foot = QBoxLayout(QBoxLayout.LeftToRight)
        self.foot.setContentsMargins(4, 8, 0, 0)
        self.foot.setSpacing(4)
        self.foot.addWidget(self.fold)
        self.foot.addWidget(self.menu_btn)
        self.foot.addStretch(1)
        lay.addLayout(self.foot)
        self.set_compact(False)

    def select(self, key: str) -> None:
        self.buttons[key].setChecked(True)

    def set_badge(self, key: str, n: int) -> None:
        self.buttons[key].set_badge(n)

    def toggle(self) -> None:
        self.user_compact = not self.compact
        self.set_compact(self.user_compact)

    def set_compact(self, on: bool) -> None:
        self.compact = on
        for b in self.buttons.values():
            b.compact = on
            b.updateGeometry()
            b.update()
        self.name.setVisible(not on)
        self.foot.setDirection(QBoxLayout.TopToBottom if on else QBoxLayout.LeftToRight)
        width = theme.SIDEBAR_WIDTH["compact" if on else "full"]
        self.setFixedWidth(width)
        name = "panel-left-open" if on else "panel-left-close"
        tip = "Show labels" if on else "Show icons only"
        self.fold.setToolTip(tip)
        self.fold.setAccessibleName(tip)
        self.fold.setProperty("icon_name", name)
        self.fold.setIcon(icons.icon(name, "muted"))


def _app_pixmap(size: int, dpr: float):
    from importlib.resources import files

    from PySide6.QtGui import QIcon

    return QIcon(str(files("mediasweep") / "resources" / "mediasweep.svg")).pixmap(QSize(size, size), dpr)
