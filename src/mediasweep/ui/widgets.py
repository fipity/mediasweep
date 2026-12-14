"""Painted building blocks of the design system: cards, badges, usage bars, charts, page headers.

All colours come from theme; every widget repaints on theme.manager().changed. Each one also
has an accessible name/description, so a screen reader gets the numbers a chart shows.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QObject, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from . import icons, theme
from .fmt import human_size


def _font(base: QFont, px: float, weight: int = 400) -> QFont:
    f = QFont(base)
    f.setPixelSize(round(px))
    f.setWeight(QFont.Weight(weight))
    return f


class Card(QFrame):
    """A rounded surface with a soft shadow (painted: no QGraphicsEffect, so many cards stay cheap)."""

    SHADOW = 4

    def __init__(self, parent=None, padding: int = theme.SPACE["l"]):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, False)
        m = padding + self.SHADOW
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(m, m - 2, m, m + 2)
        self.lay.setSpacing(theme.SPACE["m"])
        theme.manager().changed.connect(self.update)

    def paintEvent(self, _ev) -> None:
        c = theme.colours()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(self.SHADOW, self.SHADOW - 2, -self.SHADOW, -self.SHADOW - 2)
        rad = theme.RADIUS["card"]
        if not theme.manager().dark:  # soft shadow: a few widening, fading outlines
            shadow = QColor(c.shadow_rgb)
            for i, a in enumerate((14, 9, 5)):
                shadow.setAlpha(a)
                p.setPen(Qt.NoPen)
                p.setBrush(shadow)
                p.drawRoundedRect(r.adjusted(-i, -i + 2, i, i + 2), rad + i, rad + i)
        p.setBrush(QColor(c.card))
        p.setPen(QPen(QColor(c.border), 1))
        p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), rad, rad)


class Badge(QWidget):
    """A pill: icon + word in a semantic colour on its 10 % tint. Never colour alone."""

    KINDS = {"keep": "circle-check", "trash": "trash-2", "review": "triangle-alert", "info": "info",
             "accent": "sparkles", "muted": "info"}

    def __init__(self, text: str = "", kind: str = "info", icon_name: str | None = None, parent=None):
        super().__init__(parent)
        self.text, self.kind, self.icon_name = text, kind, icon_name
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        theme.manager().changed.connect(self.update)
        self._sync()

    def set(self, text: str, kind: str | None = None) -> None:
        self.text = text
        if kind:
            self.kind = kind
        self._sync()
        self.updateGeometry()
        self.update()

    def _sync(self) -> None:
        self.setAccessibleName(self.text)
        self.setVisible(bool(self.text))

    def sizeHint(self) -> QSize:
        f = _font(self.font(), 12, 600)
        from PySide6.QtGui import QFontMetrics

        w = QFontMetrics(f).horizontalAdvance(self.text)
        return QSize(w + 14 + 16, 22)

    def paintEvent(self, _ev) -> None:
        c = theme.colours()
        col = getattr(c, self.kind if self.kind != "muted" else "muted")
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor(theme.mix(col, c.card, 0.35)), 1))
        p.setBrush(QColor(theme.mix(col, c.card, theme.BADGE_TINT)))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        name = self.icon_name or self.KINDS.get(self.kind, "info")
        icons.icon(name, self.kind if self.kind != "muted" else "muted").paint(p, 7, 4, 14, 14)
        p.setPen(QColor(col))
        p.setFont(_font(self.font(), 12, 600))
        p.drawText(QRectF(25, 0, r.width() - 28, r.height()), Qt.AlignVCenter | Qt.AlignLeft, self.text)


class UsageBar(QWidget):
    """One drive's space: [(bytes, colour name, label)] out of `total`, rounded, with a gap per segment."""

    def __init__(self, parent=None, height: int = 10):
        super().__init__(parent)
        self.segments: list[tuple[int, str, str]] = []
        self.total = 0
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        theme.manager().changed.connect(self.update)

    def set(self, segments: list[tuple[int, str, str]], total: int) -> None:
        self.segments, self.total = [s for s in segments if s[0] > 0], total
        desc = ", ".join(f"{label} {human_size(v)}" for v, _c, label in self.segments)
        self.setAccessibleName("Space on this drive")
        self.setAccessibleDescription(desc)
        self.setToolTip("\n".join(f"{label}: {human_size(v)}" for v, _c, label in self.segments))
        self.update()

    def paintEvent(self, _ev) -> None:
        c = theme.colours()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        rad = r.height() / 2
        clip = QPainterPath()
        clip.addRoundedRect(r, rad, rad)
        p.setClipPath(clip)
        p.fillRect(r, QColor(c.free))
        if self.total <= 0:
            return
        x = 0.0
        for v, col, _label in self.segments:
            w = r.width() * v / self.total
            if col == "free":
                x += w
                continue
            p.fillRect(QRectF(x, 0, max(w, 2.0), r.height()), QColor(getattr(c, col)))
            x += w
            p.fillRect(QRectF(x - 1, 0, 1.5, r.height()), QColor(c.card))  # hairline gap between segments


class Legend(QWidget):
    """Coloured dots with a label and a value: what a chart's colours mean.
    columns=0: one line, each "● Label value" right after the other."""

    def __init__(self, parent=None, columns: int = 1):
        super().__init__(parent)
        self.items: list[tuple[str, str, str]] = []
        self.columns = columns
        theme.manager().changed.connect(self.update)

    def set(self, items: list[tuple[str, str, str]]) -> None:  # (colour name, label, value)
        self.items = items
        rows = (math.ceil(len(items) / self.columns) if self.columns else 1) if items else 0
        self.setMinimumHeight(rows * 22)
        self.setAccessibleName(", ".join(f"{label} {value}" for _c, label, value in items))
        self.update()

    def sizeHint(self) -> QSize:
        rows = math.ceil(len(self.items) / self.columns) if self.columns else 1
        return QSize(220, max(22, rows * 22))

    def paintEvent(self, _ev) -> None:
        c = theme.colours()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.columns:
            x = 0.0
            for col, label, value in self.items:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(getattr(c, col)))
                p.drawEllipse(QRectF(x + 1, 7, 9, 9))
                p.setFont(_font(self.font(), 13))
                fm = p.fontMetrics()
                p.setPen(QColor(c.text))
                p.drawText(QRectF(x + 16, 0, 400, 22), Qt.AlignVCenter | Qt.AlignLeft, label)
                x += 16 + fm.horizontalAdvance(label) + 6
                p.setPen(QColor(c.muted))
                p.drawText(QRectF(x, 0, 400, 22), Qt.AlignVCenter | Qt.AlignLeft, value)
                x += fm.horizontalAdvance(value) + 18
            return
        colw = self.width() / self.columns
        for i, (col, label, value) in enumerate(self.items):
            x, y = (i % self.columns) * colw, (i // self.columns) * 22
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(getattr(c, col)))
            p.drawEllipse(QRectF(x + 1, y + 7, 9, 9))
            p.setPen(QColor(c.text))
            p.setFont(_font(self.font(), 13))
            p.drawText(QRectF(x + 16, y, colw - 16, 22), Qt.AlignVCenter | Qt.AlignLeft, label)
            p.setPen(QColor(c.muted))
            p.drawText(QRectF(x + 16, y, colw - 20, 22), Qt.AlignVCenter | Qt.AlignRight, value)


class Donut(QWidget):
    """A donut chart with the total in the middle. segments: [(value, colour name, label)]."""

    def __init__(self, parent=None, size: int = 150):
        super().__init__(parent)
        self.segments: list[tuple[int, str, str]] = []
        self.centre = ("", "")
        self.setFixedSize(size, size)
        theme.manager().changed.connect(self.update)

    def set(self, segments: list[tuple[int, str, str]], centre: tuple[str, str]) -> None:
        self.segments = [s for s in segments if s[0] > 0]
        self.centre = centre
        self.setAccessibleName("Space by category")
        self.setAccessibleDescription(", ".join(f"{label} {human_size(v)}" for v, _c, label in self.segments))
        self.update()

    def paintEvent(self, _ev) -> None:
        c = theme.colours()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        thick = self.width() * 0.13
        r = QRectF(self.rect()).adjusted(thick / 2 + 1, thick / 2 + 1, -thick / 2 - 1, -thick / 2 - 1)
        total = sum(v for v, _c, _l in self.segments)
        pen = QPen(QColor(c.free), thick)
        pen.setCapStyle(Qt.FlatCap)
        p.setPen(pen)
        p.drawEllipse(r)
        if total:
            start = 90 * 16
            gap = 2 * 16 if len(self.segments) > 1 else 0
            for v, col, _l in self.segments:
                span = -360 * 16 * v / total
                pen.setColor(QColor(getattr(c, col)))
                p.setPen(pen)
                p.drawArc(r, int(start - gap / 2), int(min(-1, span + gap)))
                start += span
        p.setPen(QColor(c.text))
        p.setFont(_font(self.font(), 18, 600))
        mid = QRectF(self.rect())
        p.drawText(mid.adjusted(0, -16, 0, -16), Qt.AlignCenter, self.centre[0])
        p.setPen(QColor(c.muted))
        p.setFont(_font(self.font(), 12))
        p.drawText(mid.adjusted(0, 18, 0, 18), Qt.AlignCenter, self.centre[1])


class BarChart(QWidget):
    """Horizontal bars, one per row: [(label, value, colour name)]; values shown as sizes."""

    ROW = 30

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[tuple[str, int, str]] = []
        theme.manager().changed.connect(self.update)

    def set(self, rows: list[tuple[str, int, str]]) -> None:
        self.rows = rows
        self.setMinimumHeight(max(1, len(rows)) * self.ROW)
        self.setAccessibleName("Wasted space by drive")
        self.setAccessibleDescription(", ".join(f"{label} {human_size(v)}" for label, v, _c in rows))
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(300, max(1, len(self.rows)) * self.ROW)

    def paintEvent(self, _ev) -> None:
        c = theme.colours()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        top = max((v for _l, v, _c in self.rows), default=0) or 1
        label_w = min(140.0, self.width() * 0.35)
        value_w = 70.0
        bar_w = max(10.0, self.width() - label_w - value_w - 16)
        for i, (label, v, col) in enumerate(self.rows):
            y = i * self.ROW
            p.setFont(_font(self.font(), 13))
            p.setPen(QColor(c.text))
            fm = p.fontMetrics()
            p.drawText(QRectF(0, y, label_w - 8, self.ROW), Qt.AlignVCenter | Qt.AlignLeft,
                       fm.elidedText(label, Qt.ElideMiddle, int(label_w - 8)))
            track = QRectF(label_w, y + self.ROW / 2 - 5, bar_w, 10)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c.free))
            p.drawRoundedRect(track, 5, 5)
            if v:
                p.setBrush(QColor(getattr(c, col)))
                p.drawRoundedRect(QRectF(track.x(), track.y(), max(10.0, bar_w * v / top), 10), 5, 5)
            p.setPen(QColor(c.muted))
            p.drawText(QRectF(label_w + bar_w + 8, y, value_w, self.ROW), Qt.AlignVCenter | Qt.AlignRight,
                       human_size(v))


class IconLabel(QLabel):
    """An icon from the set, re-coloured when the theme changes."""

    def __init__(self, name: str, colour: str = "muted", size: int = 20, parent=None):
        super().__init__(parent)
        self.name, self.colour, self.px = name, colour, size
        self.setFixedSize(size, size)
        theme.manager().changed.connect(self._paint)
        self._paint()

    def set(self, name: str, colour: str | None = None) -> None:
        self.name = name
        self.colour = colour or self.colour
        self._paint()

    def _paint(self) -> None:
        self.setPixmap(icons.icon(self.name, self.colour).pixmap(QSize(self.px, self.px), self.devicePixelRatioF()))


def label(text: str = "", role: str = "", parent=None, wrap: bool = False) -> QLabel:
    lbl = QLabel(text, parent)
    if role:
        theme.set_role(lbl, role)
    lbl.setWordWrap(wrap)
    return lbl


class OnTheme(QObject):
    """Runs fn now and on every theme change, for as long as `owner` lives (a plain lambda
    connected to the shared theme signal would outlive its widget)."""

    def __init__(self, owner: QObject, fn):
        super().__init__(owner)
        self.fn = fn
        theme.manager().changed.connect(self.run)
        fn()

    def run(self) -> None:
        self.fn()


def button(text: str, kind: str = "", icon_name: str | None = None, parent=None) -> QPushButton:
    b = QPushButton((" " + text) if icon_name else text, parent)  # a little air between icon and text
    b.setAccessibleName(text.replace("&&", "&"))
    if kind:
        theme.set_kind(b, kind)
    if icon_name:
        colour = "on_accent" if kind in ("primary", "big") else ("trash" if kind == "danger" else "text")
        OnTheme(b, lambda: b.setIcon(icons.icon(icon_name, colour)))
    return b


def tool_button(icon_name: str, tip: str, parent=None, colour: str = "muted") -> QToolButton:
    b = QToolButton(parent)
    theme.set_kind(b, "flat")
    b.setToolTip(tip)
    b.setAccessibleName(tip)
    b.setProperty("icon_name", icon_name)
    OnTheme(b, lambda: b.setIcon(icons.icon(b.property("icon_name"), colour)))
    return b


class Segmented(QWidget):
    """A row of joined toggle buttons, one always on (Cards | List, Matches | Before & after | All files)."""

    changed = Signal(str)

    def __init__(self, options: list[tuple[str, str, str | None]], parent=None):  # (key, label, icon name)
        super().__init__(parent)
        self.buttons: dict[str, QPushButton] = {}
        self.group = QButtonGroup(self)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        for i, (key, text, icon_name) in enumerate(options):
            b = button(text, "segment", icon_name)
            b.setCheckable(True)
            b.setProperty("pos", "first" if i == 0 else ("last" if i == len(options) - 1 else "mid"))
            b.toggled.connect(lambda on, key=key: on and self.changed.emit(key))
            self.group.addButton(b)
            self.buttons[key] = b
            lay.addWidget(b)
        next(iter(self.buttons.values())).setChecked(True)

    def value(self) -> str:
        return next(k for k, b in self.buttons.items() if b.isChecked())

    def set(self, key: str) -> None:
        self.buttons[key].setChecked(True)


class PageHeader(QWidget):
    """Big page title, a muted one-line explanation, and actions on the right."""

    def __init__(self, title: str, subtitle: str = "", parent=None):
        super().__init__(parent)
        self.title = label(title, "title")
        self.title.setAccessibleName(title)
        self.subtitle = label(subtitle, "muted", wrap=True)
        self.subtitle.setVisible(bool(subtitle))
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self.title)
        text.addWidget(self.subtitle)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(theme.SPACE["s"])
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(text, 1)
        lay.addLayout(self.actions)


class Stat(QWidget):
    """A number with a caption, for the summary strip."""

    clicked = Signal()

    def __init__(self, icon_name: str, colour: str, caption: str, parent=None):
        super().__init__(parent)
        self.icon = IconLabel(icon_name, colour, 22)
        self.value = label("—", "stat")
        self.caption = label(caption, "small")
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(self.value)
        col.addWidget(self.caption)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(theme.SPACE["m"])
        lay.addWidget(self.icon, 0, Qt.AlignTop)
        lay.addLayout(col, 1)

    def set(self, value: str, caption: str | None = None) -> None:
        self.value.setText(value)
        if caption is not None:
            self.caption.setText(caption)
        self.setAccessibleName(f"{value} {self.caption.text()}")


class EmptyState(QWidget):
    """Centred icon, title, a line of help and buttons; for pages with nothing to show yet."""

    def __init__(self, icon_name: str, title: str, text: str, parent=None):
        super().__init__(parent)
        self.icon = IconLabel(icon_name, "accent", 48)
        self.title = label(title, "heading")
        self.text = label(text, "muted", wrap=True)
        for w in (self.title, self.text):
            w.setAlignment(Qt.AlignCenter)
        self.buttons = QHBoxLayout()
        self.buttons.setSpacing(theme.SPACE["s"])
        self.buttons.addStretch(1)
        lay = QVBoxLayout(self)
        lay.setSpacing(theme.SPACE["m"])
        lay.addStretch(1)
        lay.addWidget(self.icon, 0, Qt.AlignHCenter)
        lay.addWidget(self.title)
        lay.addWidget(self.text)
        lay.addSpacing(theme.SPACE["s"])
        lay.addLayout(self.buttons)
        lay.addStretch(2)

    def add_button(self, b: QPushButton) -> None:
        self.buttons.insertWidget(self.buttons.count(), b)

    def finish(self) -> None:
        self.buttons.addStretch(1)


def dot(colour: str, size: int = 10) -> QWidget:
    """A small round colour swatch (always next to a label)."""
    w = QWidget()
    w.setFixedSize(size, size)

    def paint(_ev, w=w):
        p = QPainter(w)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.colour(colour))
        p.drawEllipse(QRectF(0, 0, size, size))
    w.paintEvent = paint
    theme.manager().changed.connect(w.update)
    return w

