"""Toasts: short messages at the bottom of the window ("Undone: Sort 31 photos", "Finished tidying Demo disk"),
with an optional action button. They go away by themselves, stay while the mouse is over them, and screen readers
announce them. Never the only place something is said: the page or History has it too."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPropertyAnimation, Qt, QTimer
from PySide6.QtGui import QAccessible, QAccessibleEvent
from PySide6.QtWidgets import QGraphicsOpacityEffect, QHBoxLayout, QWidget

from . import theme, widgets

ICONS = {"ok": ("circle-check", "keep"), "info": ("info", "info"), "warn": ("triangle-alert", "review")}
MAX = 3
SHOW_MS = 6000


class Toast(widgets.Card):
    def __init__(self, text: str, kind: str, action, parent):
        super().__init__(parent, padding=theme.SPACE["m"])
        self.setAccessibleName(text)
        self.setObjectName("toast")
        icon_name, colour = ICONS.get(kind, ICONS["info"])
        row = QHBoxLayout()
        row.setSpacing(theme.SPACE["m"])
        row.addWidget(widgets.IconLabel(icon_name, colour, 20))
        self.label = widgets.label(text, "", wrap=True)
        self.label.setTextFormat(Qt.PlainText)
        self.label.setMaximumWidth(520)
        self.label.setMinimumWidth(min(self.label.fontMetrics().horizontalAdvance(text) + 4, 460))
        row.addWidget(self.label, 1)
        self.action_btn = None
        if action is not None:
            text_, fn = action
            self.action_btn = widgets.button(text_, "flat")
            self.action_btn.clicked.connect(fn)
            self.action_btn.clicked.connect(self.dismiss)
            row.addWidget(self.action_btn)
        close = widgets.tool_button("x", "Dismiss")
        close.clicked.connect(self.dismiss)
        row.addWidget(close)
        self.lay.addLayout(row)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.dismiss)
        self.gone = False

    def enterEvent(self, ev) -> None:   # reading it: don't vanish
        self.timer.stop()
        super().enterEvent(ev)

    def leaveEvent(self, ev) -> None:
        if not self.gone:
            self.timer.start(2500)
        super().leaveEvent(ev)

    def dismiss(self) -> None:
        if self.gone:
            return
        self.gone = True
        self.timer.stop()
        ms = theme.manager().ms("toast")
        if not ms:
            self._remove()
            return
        eff = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(eff)
        anim = QPropertyAnimation(eff, b"opacity", self)
        anim.setDuration(ms)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.finished.connect(self._remove)
        anim.start()
        self._anim = anim

    def _remove(self) -> None:
        self.hide()
        self.deleteLater()
        host = self.parent()
        if isinstance(getattr(host, "toaster", None), Toaster):
            host.toaster.place()


class Toaster(QObject):
    """Owned by the main window; keeps its toasts stacked at the bottom centre as the window resizes."""

    def __init__(self, window: QWidget):
        super().__init__(window)
        self.window = window
        self.toasts: list[Toast] = []
        window.installEventFilter(self)

    def show(self, text: str, kind: str = "info", action=None, ms: int = SHOW_MS) -> Toast:
        t = Toast(text, kind, action, self.window)
        self.toasts = [x for x in self.toasts if not x.gone][-(MAX - 1):] + [t]
        for old in [x for x in self.window.findChildren(Toast) if x not in self.toasts]:
            old.dismiss()
        t.adjustSize()
        t.show()
        t.raise_()
        self.place()
        if ms:
            t.timer.start(ms)
        ev = QAccessibleEvent(t, QAccessible.Alert)
        QAccessible.updateAccessibility(ev)
        return t

    def live(self) -> list[Toast]:
        return [t for t in self.toasts if not t.gone]

    def place(self) -> None:
        self.toasts = [t for t in self.toasts if not t.gone or t.isVisible()]
        y = self.window.height() - theme.SPACE["xl"]
        for t in reversed(self.toasts):
            if not t.isVisible():
                continue
            t.adjustSize()
            w = min(max(t.sizeHint().width(), 360), self.window.width() - 2 * theme.SPACE["xl"])
            h = t.heightForWidth(w) if t.hasHeightForWidth() else t.sizeHint().height()
            y -= h
            t.setGeometry((self.window.width() - w) // 2, y, w, h)
            y -= theme.SPACE["s"]

    def eventFilter(self, obj, ev) -> bool:
        if obj is self.window and ev.type() == QEvent.Resize:
            self.place()
        return False
