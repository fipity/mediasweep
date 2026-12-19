"""Space: the block map. Each child of the open folder is a block sized by the space it takes, coloured by what
it mostly holds. Click picks a block, double-click or Enter opens a folder, Space or the corner circle ticks it for
the Trash. Blocks are painted (one widget), so each block's words are given to screen readers as the widget's
description when it becomes the current one."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import theme
from .fmt import human_size

GAP = 2           # px between blocks
TICK = 18         # the corner circle that ticks a block
MIN_LABEL_W, MIN_LABEL_H = 56, 34


def squarify(sizes: list[float], x: float, y: float, w: float, h: float) -> list[tuple[float, float, float, float]]:
    """Squarified treemap (Bruls, Huizing, van Wijk): rectangles for sizes (largest first works best) filling
    the box, areas in proportion, as close to square as rows allow. Zero sizes get zero-area rectangles."""
    out: list[tuple[float, float, float, float]] = [(x, y, 0.0, 0.0)] * len(sizes)
    total = sum(s for s in sizes if s > 0)
    if total <= 0 or w <= 0 or h <= 0:
        return out
    scale = w * h / total
    todo = [(i, s * scale) for i, s in enumerate(sizes) if s > 0]
    if len(todo) == 1:
        out[todo[0][0]] = (x, y, w, h)
        return out

    def worst(row: list[tuple[int, float]], side: float) -> float:
        s = sum(a for _, a in row)
        return max(max(side * side * a / (s * s), s * s / (side * side * a)) for _, a in row)

    row: list[tuple[int, float]] = []
    while todo:
        side = min(w, h)
        if not row or worst(row + [todo[0]], side) <= worst(row, side):
            row.append(todo.pop(0))
            continue
        x, y, w, h = _lay_row(row, x, y, w, h, out)
        row = []
    _lay_row(row, x, y, w, h, out, last=True)
    return out


def _lay_row(row, x, y, w, h, out, last=False):
    s = sum(a for _, a in row)
    if w >= h:      # a column along the left edge
        t = w if last else s / h
        pos = y
        for n, (i, a) in enumerate(row):
            size = (y + h - pos) if n == len(row) - 1 else a / t
            out[i] = (x, pos, t, size)
            pos += size
        return x + t, y, w - t, h
    t = h if last else s / w      # a row along the top edge
    pos = x
    for n, (i, a) in enumerate(row):
        size = (x + w - pos) if n == len(row) - 1 else a / t
        out[i] = (pos, y, size, t)
        pos += size
    return x, y + t, w, h - t


def dominant_kind(cats: dict[str, int]) -> str:
    """The category holding more than half the bytes, else "mixed"."""
    total = sum(cats.values())
    for k, v in cats.items():
        if total and v * 2 > total:
            return k
    return "mixed"


@dataclass
class MapItem:
    key: str              # path ("" for the "N smaller" block)
    label: str
    size: int
    kind: str             # a scanstats category, "mixed" or "smaller"
    ticked: bool = False
    can_open: bool = True


class TreeMap(QWidget):
    opened = Signal(str)
    toggled = Signal(str)
    current_changed = Signal(str)
    MAX_BLOCKS = 24

    def __init__(self, parent=None):
        super().__init__(parent)
        self.blocks: list[MapItem] = []
        self.rects: list[QRectF] = []
        self.current = 0
        self._keyboard_focus = False
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(160)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAccessibleName("Block map")

    # --- data ------------------------------------------------------------------------------------------------

    def set_items(self, items: list[MapItem]) -> None:
        items = sorted(items, key=lambda i: -i.size)
        if len(items) > self.MAX_BLOCKS:
            rest = items[self.MAX_BLOCKS:]
            items = items[:self.MAX_BLOCKS] + [MapItem("", f"{len(rest)} smaller", sum(i.size for i in rest),
                                                       "smaller", can_open=False)]
        self.blocks = items
        self.current = 0
        self._relayout()
        self._say()
        self.update()

    def set_ticked(self, key: str, on: bool) -> None:
        for i, b in enumerate(self.blocks):
            if b.key and b.key == key:
                b.ticked = on
                if i == self.current:
                    self._say()
        self.update()

    def accessible_text(self, i: int) -> str:
        b = self.blocks[i]
        parts = [b.label, human_size(b.size)]
        if b.kind == "mixed":
            parts.append("mixed")
        elif b.kind != "smaller":
            parts.append(f"mostly {b.kind.lower()}")
        if b.ticked:
            parts.append("ticked for the Trash")
        return ", ".join(parts)

    def _say(self) -> None:
        self.setAccessibleDescription(self.accessible_text(self.current) if self.blocks else "Nothing here")

    def _set_current(self, i: int) -> None:
        if not self.blocks:
            return
        i = max(0, min(i, len(self.blocks) - 1))
        if i != self.current:
            self.current = i
            self._say()
            self.current_changed.emit(self.blocks[i].key)
            self.update()

    def _open(self, i: int) -> None:
        b = self.blocks[i]
        if b.key and b.can_open:
            self.opened.emit(b.key)

    def _toggle(self, i: int) -> None:
        b = self.blocks[i]
        if b.key:
            self.toggled.emit(b.key)

    # --- layout and painting ---------------------------------------------------------------------------------

    def _relayout(self) -> None:
        r = self.rect()
        rects = squarify([b.size for b in self.blocks], 0, 0, r.width(), r.height())
        self.rects = [QRectF(x + GAP / 2, y + GAP / 2, max(0, w - GAP), max(0, h - GAP)) for x, y, w, h in rects]

    def resizeEvent(self, ev) -> None:
        self._relayout()
        super().resizeEvent(ev)

    def _tick_rect(self, r: QRectF) -> QRectF | None:
        if r.width() < TICK * 2 or r.height() < TICK * 2:
            return None
        return QRectF(r.right() - TICK - 6, r.top() + 6, TICK, TICK)

    def paintEvent(self, _ev) -> None:
        c = theme.colours()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        for i, (b, r) in enumerate(zip(self.blocks, self.rects)):
            if r.width() <= 0 or r.height() <= 0:
                continue
            fill = getattr(c, "cat_" + b.kind.lower(), c.cat_other)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(fill))
            p.drawRoundedRect(r, 4, 4)
            ink = c.text if theme.contrast(fill, c.text) >= theme.contrast(fill, c.card) else c.card  # readable on it
            if b.ticked:
                p.setPen(QPen(QColor(c.trash), 3))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r.adjusted(1.5, 1.5, -1.5, -1.5), 4, 4)
            tr = self._tick_rect(r)
            if tr is not None and b.key:
                p.setPen(QPen(QColor(ink), 1.5))
                p.setBrush(QColor(c.trash) if b.ticked else Qt.NoBrush)
                p.drawEllipse(tr)
                if b.ticked:
                    path = QPainterPath(QPointF(tr.left() + 5, tr.center().y()))
                    path.lineTo(tr.left() + 8, tr.bottom() - 5)
                    path.lineTo(tr.right() - 4.5, tr.top() + 5)
                    p.setPen(QPen(QColor(c.on_accent), 2))
                    p.drawPath(path)
            if r.width() >= MIN_LABEL_W and r.height() >= MIN_LABEL_H:
                self._label(p, b, r, ink)
            if i == self.current and self.hasFocus() and self._keyboard_focus:
                p.setPen(QPen(QColor(c.accent), 2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r.adjusted(-1, -1, 1, 1), 5, 5)
        p.end()

    def _label(self, p: QPainter, b: MapItem, r: QRectF, ink: str) -> None:
        pad = 8
        f = QFont(self.font())
        f.setPixelSize(13)
        f.setWeight(QFont.DemiBold)
        fm = QFontMetrics(f)
        width = int(r.width() - pad * 2 - (TICK + 4 if self._tick_rect(r) else 0))
        p.setPen(QColor(ink))
        p.setFont(f)
        p.drawText(QPointF(r.left() + pad, r.top() + pad + fm.ascent()), fm.elidedText(b.label, Qt.ElideMiddle, width))
        f2 = QFont(self.font())
        f2.setPixelSize(12)
        p.setFont(f2)
        p.drawText(QPointF(r.left() + pad, r.top() + pad + fm.height() + QFontMetrics(f2).ascent()),
                   human_size(b.size))

    # --- input -----------------------------------------------------------------------------------------------

    def _at(self, pos) -> int:
        for i, r in enumerate(self.rects):
            if r.contains(QPointF(pos)):
                return i
        return -1

    def mousePressEvent(self, ev) -> None:
        i = self._at(ev.position())
        if i < 0:
            return
        self._set_current(i)
        tr = self._tick_rect(self.rects[i])
        if ev.button() == Qt.LeftButton and tr is not None and tr.adjusted(-4, -4, 4, 4).contains(ev.position()):
            self._toggle(i)

    def mouseDoubleClickEvent(self, ev) -> None:
        i = self._at(ev.position())
        if i >= 0:
            tr = self._tick_rect(self.rects[i])
            if tr is None or not tr.adjusted(-4, -4, 4, 4).contains(ev.position()):
                self._open(i)

    def focusInEvent(self, ev) -> None:
        self._keyboard_focus = ev.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)
        super().focusInEvent(ev)

    def focusOutEvent(self, ev) -> None:
        self.update()
        super().focusOutEvent(ev)

    def keyPressEvent(self, ev) -> None:
        if not self.blocks:
            return super().keyPressEvent(ev)
        k = ev.key()
        self._keyboard_focus = True
        if k in (Qt.Key_Right, Qt.Key_Down):
            self._set_current(self.current + 1)
        elif k in (Qt.Key_Left, Qt.Key_Up):
            self._set_current(self.current - 1)
        elif k == Qt.Key_Home:
            self._set_current(0)
        elif k == Qt.Key_End:
            self._set_current(len(self.blocks) - 1)
        elif k in (Qt.Key_Return, Qt.Key_Enter):
            self._open(self.current)
        elif k == Qt.Key_Space:
            self._toggle(self.current)
        else:
            return super().keyPressEvent(ev)
        self.update()
