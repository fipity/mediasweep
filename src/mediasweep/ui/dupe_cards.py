"""Duplicate groups as cards: one card per group, one row per file with a thumbnail and a Keep / Trash badge.

Painted and virtualised (only the cards on screen are drawn), so 50,000 groups scroll smoothly. It is only a
view: ticking goes through ExactDupesView.set_ticked, which holds the last-copy guard (rules.can_select)."""

from __future__ import annotations

import bisect
import os
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractScrollArea

from ..core.dupes import similar_videos
from .fmt import human_size, human_time
from .icons import FILE_TYPES, file_icon_name, icon
from .thumb_loader import loader
from . import theme

PAD = theme.SPACE["l"]          # inside a card
GAP = theme.SPACE["m"]          # between cards
HEAD = 44                       # group title line
NOTE = 22                       # extra line for a warning
ROW = 60                        # one file
THUMB = 44
BADGE_W = 96
MEDIA = FILE_TYPES["image"] | FILE_TYPES["video"]


@dataclass
class Hit:
    group: int
    file: int = -1              # -1: the card's header
    badge: bool = False


def _font(base: QFont, px: float, weight: int = 400) -> QFont:
    f = QFont(base)
    f.setPixelSize(round(px))
    f.setWeight(QFont.Weight(weight))
    return f


class GroupCards(QAbstractScrollArea):
    """Signals: current_changed(DupFile or None), toggle(path), activated() (double-click / Enter)."""

    current_changed = Signal(object)
    toggle = Signal(str)
    mark = Signal(str, bool)          # path, trash? (keyboard: K keeps, Delete trashes)
    activated = Signal()
    peek = Signal()                   # Space: Quick Look
    menu = Signal(object, object)     # file, global position: right-click

    def __init__(self, view, parent=None):
        super().__init__(parent)
        self.view = view               # ExactDupesView: result, selected, drive_names
        self.groups: list = []         # the groups shown (after the filter)
        self.index: list[int] = []     # position in view.result.groups of each shown group
        self.tops: list[int] = []
        self.total = 0
        self.current: tuple[int, int] | None = None
        self.hover: Hit | None = None
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFrameShape(QAbstractScrollArea.NoFrame)
        self.viewport().setAutoFillBackground(False)
        self.setAccessibleName("Duplicate groups")
        self.verticalScrollBar().setSingleStep(ROW // 2)
        theme.manager().changed.connect(self.viewport().update)
        loader().ready.connect(self._thumb_ready)

    # Layout ----------------------------------------------------------------------

    def set_groups(self, groups: list, index: list[int]) -> None:
        self.groups, self.index = groups, index
        self.tops = []
        y = GAP // 2
        for g in groups:
            self.tops.append(y)
            y += self._height(g) + GAP
        self.total = y
        if self.current and (self.current[0] >= len(groups) or self.current[1] >= len(groups[self.current[0]].files)):
            self.current = None
        self._scrollbar()
        self.viewport().update()

    def _height(self, g) -> int:
        return PAD + HEAD + (NOTE if g.note else 0) + ROW * len(g.files) + PAD // 2

    def _scrollbar(self) -> None:
        sb = self.verticalScrollBar()
        sb.setRange(0, max(0, self.total - self.viewport().height()))
        sb.setPageStep(self.viewport().height())

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._scrollbar()

    def sizeHint(self) -> QSize:
        return QSize(640, 480)

    def _card_rect(self, i: int) -> QRectF:
        y = self.tops[i] - self.verticalScrollBar().value()
        return QRectF(1, y, self.viewport().width() - 2, self._height(self.groups[i]))

    def _row_rect(self, i: int, j: int) -> QRectF:
        card = self._card_rect(i)
        top = card.top() + PAD + HEAD + (NOTE if self.groups[i].note else 0)
        return QRectF(card.left() + PAD // 2, top + j * ROW, card.width() - PAD, ROW)

    def _badge_rect(self, row: QRectF) -> QRectF:
        return QRectF(row.right() - BADGE_W - PAD // 2, row.center().y() - 14, BADGE_W, 28)

    def hit(self, pos) -> Hit | None:
        y = pos.y() + self.verticalScrollBar().value()
        i = bisect.bisect_right(self.tops, y) - 1
        if i < 0 or i >= len(self.groups) or y > self.tops[i] + self._height(self.groups[i]):
            return None
        for j in range(len(self.groups[i].files)):
            r = self._row_rect(i, j)
            if r.contains(QPointF(pos)):
                return Hit(i, j, self._badge_rect(r).adjusted(-4, -6, 4, 6).contains(QPointF(pos)))
        return Hit(i)

    # State -----------------------------------------------------------------------

    def file(self, i: int, j: int):
        return self.groups[i].files[j]

    def current_file(self):
        return self.file(*self.current) if self.current else None

    def set_current(self, i: int, j: int, ensure_visible: bool = True) -> None:
        if not self.groups:
            return
        i = max(0, min(i, len(self.groups) - 1))
        j = max(0, min(j, len(self.groups[i].files) - 1))
        self.current = (i, j)
        if ensure_visible:
            r = self._row_rect(i, j)
            sb = self.verticalScrollBar()
            if r.top() < 0:
                sb.setValue(int(sb.value() + r.top() - (PAD + HEAD if j == 0 else 8)))
            elif r.bottom() > self.viewport().height():
                sb.setValue(int(sb.value() + r.bottom() - self.viewport().height() + 8))
        self.refresh()
        self.current_changed.emit(self.file(i, j))

    def refresh(self) -> None:
        """Repaint, and tell screen readers what the current file is and whether it's kept."""
        f = self.current_file()
        if f is not None:
            i = self.current[0]
            self.setAccessibleDescription(
                f"Group {i + 1} of {len(self.groups)}. {os.path.basename(f.path)} in "
                f"{os.path.dirname(f.entry.relpath) or '/'} on {self.view.drive_names.get(f.entry.drive_uuid, '')}: "
                f"{self._state(f)}. K keeps it, Delete marks it for the Trash.")
        self.viewport().update()

    def _state(self, f) -> str:
        if self.view.result and self.view.result.is_stale(f):
            return "not connected"
        return "trash" if f.path in self.view.selected else "keep"

    # Input -----------------------------------------------------------------------

    def mousePressEvent(self, ev) -> None:
        h = self.hit(ev.position().toPoint())
        if h is None or ev.button() != Qt.LeftButton:
            return super().mousePressEvent(ev)
        if h.file < 0:
            self.set_current(h.group, 0, ensure_visible=False)
            return
        self.set_current(h.group, h.file, ensure_visible=False)
        if h.badge:
            self.toggle.emit(self.file(h.group, h.file).path)

    def contextMenuEvent(self, ev) -> None:
        h = self.hit(self.viewport().mapFromGlobal(ev.globalPos()))
        if h is not None and h.file >= 0:
            self.set_current(h.group, h.file, ensure_visible=False)
            self.menu.emit(self.file(h.group, h.file), ev.globalPos())

    def mouseDoubleClickEvent(self, ev) -> None:
        h = self.hit(ev.position().toPoint())
        if h is not None and h.file >= 0 and not h.badge:
            self.activated.emit()

    def mouseMoveEvent(self, ev) -> None:
        h = self.hit(ev.position().toPoint())
        if h != self.hover:
            self.hover = h
            self.viewport().setCursor(Qt.PointingHandCursor if h and h.badge else Qt.ArrowCursor)
            self.viewport().update()

    def leaveEvent(self, ev) -> None:
        self.hover = None
        self.viewport().update()
        super().leaveEvent(ev)

    def keyPressEvent(self, ev) -> None:
        if not self.groups:
            return super().keyPressEvent(ev)
        i, j = self.current or (0, -1)
        k = ev.key()
        if k == Qt.Key_Down:
            if self.current is None:
                self.set_current(0, 0)
            elif j + 1 < len(self.groups[i].files):
                self.set_current(i, j + 1)
            elif i + 1 < len(self.groups):
                self.set_current(i + 1, 0)
        elif k == Qt.Key_Up:
            if j > 0:
                self.set_current(i, j - 1)
            elif i > 0:
                self.set_current(i - 1, len(self.groups[i - 1].files) - 1)
        elif k == Qt.Key_PageDown:
            self.set_current(min(i + 1, len(self.groups) - 1), 0)
        elif k == Qt.Key_PageUp:
            self.set_current(max(i - 1, 0), 0)
        elif k == Qt.Key_Home:
            self.set_current(0, 0)
        elif k == Qt.Key_End:
            self.set_current(len(self.groups) - 1, 0)
        elif k == Qt.Key_K and self.current:
            self.mark.emit(self.current_file().path, False)
        elif k in (Qt.Key_Delete, Qt.Key_T) and self.current:
            self.mark.emit(self.current_file().path, True)
        elif k in (Qt.Key_Return, Qt.Key_Enter) and self.current:
            self.activated.emit()
        elif k == Qt.Key_Space and self.current:
            self.peek.emit()
        elif k == Qt.Key_Menu and self.current:
            i, j = self.current
            r = self._row_rect(i, j)
            self.menu.emit(self.current_file(), self.viewport().mapToGlobal(r.center().toPoint()))
        else:
            return super().keyPressEvent(ev)

    def focusInEvent(self, ev) -> None:
        if self.current is None and self.groups:
            self.set_current(0, 0, ensure_visible=False)
        super().focusInEvent(ev)
        self.viewport().update()

    def focusOutEvent(self, ev) -> None:
        super().focusOutEvent(ev)
        self.viewport().update()

    def scrollContentsBy(self, dx, dy) -> None:
        self.viewport().update()

    def _thumb_ready(self, path: str) -> None:
        self.viewport().update()

    # Painting --------------------------------------------------------------------

    def paintEvent(self, _ev) -> None:
        c = theme.colours()
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.Antialiasing)
        if not self.groups:
            p.setPen(QColor(c.muted))
            p.setFont(_font(self.font(), theme.TYPE["body"][0]))
            p.drawText(self.viewport().rect(), Qt.AlignCenter, "Nothing to show here.")
            return
        top = self.verticalScrollBar().value()
        bottom = top + self.viewport().height()
        first = max(0, bisect.bisect_right(self.tops, top) - 1)
        for i in range(first, len(self.groups)):
            if self.tops[i] > bottom:
                break
            self._paint_card(p, i, c)

    def _paint_card(self, p: QPainter, i: int, c) -> None:
        g = self.groups[i]
        card = self._card_rect(i)
        rad = theme.RADIUS["card"]
        p.setPen(QPen(QColor(c.border), 1))
        p.setBrush(QColor(c.card))
        p.drawRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), rad, rad)
        base = self.font()
        x = card.left() + PAD
        # Header: what the group is, and what it costs
        n = len(g.files)
        if g.kind == "exact":
            title, cost = f"{n} copies · {human_size(g.size)} each", f"{human_size(g.wasted)} wasted"
        elif g.kind == "similar":
            title, cost = f"{n} similar {similar_videos.noun(g)}", f"{human_size(g.wasted)} to gain"
        else:
            title, cost = f"{g.title} · {n} versions", f"{human_size(g.wasted)} to gain"
        head = QRectF(x, card.top() + PAD - 4, card.width() - 2 * PAD, HEAD - 8)
        p.setFont(_font(base, theme.TYPE["heading"][0] - 1, 600))
        p.setPen(QColor(c.text))
        fm = p.fontMetrics()
        p.drawText(head, Qt.AlignLeft | Qt.AlignVCenter, fm.elidedText(title, Qt.ElideRight, int(head.width() - 200)))
        p.setFont(_font(base, theme.TYPE["small"][0], 600))
        bw = p.fontMetrics().horizontalAdvance(cost) + 20
        pill = QRectF(head.right() - bw, head.center().y() - 11, bw, 22)
        self._pill(p, pill, "review", cost)
        drives = sorted(self.view.drive_names.get(u, u) for u in g.drive_uuids)
        p.setFont(_font(base, theme.TYPE["small"][0]))
        p.setPen(QColor(c.muted))
        left = head.left() + QFontMetrics(_font(base, theme.TYPE["heading"][0] - 1, 600)).horizontalAdvance(title) + 12
        p.drawText(QRectF(left, head.top(), max(0, pill.left() - left - 8), head.height()),
                   Qt.AlignLeft | Qt.AlignVCenter, p.fontMetrics().elidedText(
                       "on " + ", ".join(drives), Qt.ElideRight, int(max(0, pill.left() - left - 8))))
        y = card.top() + PAD + HEAD
        if g.note:
            r = QRectF(x, y - 6, card.width() - 2 * PAD, NOTE)
            icon("triangle-alert", "review").paint(p, QRect(int(r.left()), int(r.top() + 3), 16, 16))
            p.setPen(QColor(c.review))
            p.drawText(r.adjusted(22, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter,
                       p.fontMetrics().elidedText(g.note, Qt.ElideRight, int(r.width() - 22)))
        best = None
        if g.kind != "exact":
            best = max(g.files, key=lambda f: (f.quality, -len(f.path))).path
        for j, f in enumerate(g.files):
            self._paint_row(p, i, j, f, c, base, best)

    def _pill(self, p: QPainter, r: QRectF, colour: str, text: str, icon_name: str | None = None) -> None:
        c = theme.colours()
        p.setPen(Qt.NoPen)
        p.setBrush(theme.tint(colour))  # BADGE_TINT: the pairs test_theme checks
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        p.setPen(QColor(getattr(c, colour)))
        if icon_name:
            fm = p.fontMetrics()
            w = 16 + 6 + fm.horizontalAdvance(text)
            x = r.center().x() - w / 2
            icon(icon_name, colour).paint(p, QRect(int(x), int(r.center().y() - 8), 16, 16))
            p.drawText(QRectF(x + 22, r.top(), r.width(), r.height()), Qt.AlignLeft | Qt.AlignVCenter, text)
        else:
            p.drawText(r, Qt.AlignCenter, text)

    def _paint_row(self, p: QPainter, i: int, j: int, f, c, base: QFont, best: str | None) -> None:
        r = self._row_rect(i, j)
        state = self._state(f)
        current = self.current == (i, j)
        hovered = self.hover is not None and self.hover.group == i and self.hover.file == j
        if current or hovered:
            p.setPen(Qt.NoPen)
            p.setBrush(theme.tint("accent", 0.12) if current else QColor(c.card_hover))
            p.drawRoundedRect(r, theme.RADIUS["small"], theme.RADIUS["small"])
            if current and self.hasFocus():
                p.setPen(QPen(QColor(c.accent), 2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r.adjusted(1, 1, -1, -1), theme.RADIUS["small"], theme.RADIUS["small"])
        elif j:
            p.setPen(QPen(QColor(c.border), 1))
            p.drawLine(QPointF(r.left() + PAD // 2 + THUMB + 12, r.top()), QPointF(r.right() - PAD // 2, r.top()))
        # Thumbnail (or a file-type icon)
        t = QRectF(r.left() + PAD // 2, r.center().y() - THUMB / 2, THUMB, THUMB)
        pix = None
        if state != "not connected" and os.path.splitext(f.path)[1].lower() in MEDIA:
            pix = loader().pixmap(f.path, QSize(THUMB * 2, THUMB * 2))
        path = QPainterPath()
        path.addRoundedRect(t, 6, 6)
        p.save()
        p.setClipPath(path)
        p.fillRect(t, QColor(c.sidebar))
        if pix is not None and not pix.isNull():
            scaled = pix.size().scaled(QSize(THUMB, THUMB), Qt.KeepAspectRatioByExpanding)
            target = QRectF(t.center().x() - scaled.width() / 2, t.center().y() - scaled.height() / 2,
                            scaled.width(), scaled.height())
            if state == "trash":
                p.setOpacity(0.55)
            p.drawPixmap(target.toRect(), pix)
            p.setOpacity(1.0)
        else:
            icon(file_icon_name(f.path), "muted").paint(p, t.adjusted(11, 11, -11, -11).toRect())
        p.restore()
        # Name, then folder · drive
        badge = self._badge_rect(r)
        detail_w = 190
        tx = t.right() + 12
        tw = badge.left() - detail_w - tx - 12
        name = os.path.basename(f.path) + (f"  (+{len(f.aliases)} hard link)" if f.aliases else "")
        p.setFont(_font(base, theme.TYPE["body"][0], 600 if state == "keep" else 400))
        fm = p.fontMetrics()
        p.setPen(QColor(c.faint if state == "not connected" else (c.muted if state == "trash" else c.text)))
        name_rect = QRectF(tx, r.top() + 9, tw, 22)
        shown = fm.elidedText(name, Qt.ElideMiddle, int(tw))
        p.drawText(name_rect, Qt.AlignLeft | Qt.AlignVCenter, shown)
        if state == "trash":  # struck through: this copy goes
            y = name_rect.center().y() + 1
            p.setPen(QPen(QColor(c.trash), 1.2))
            p.drawLine(QPointF(tx, y), QPointF(tx + fm.horizontalAdvance(shown), y))
        if best == f.path:
            p.setFont(_font(base, theme.TYPE["small"][0] - 1, 600))
            bx = tx + min(fm.horizontalAdvance(shown), tw) + 8
            label = "Best quality"
            bw2 = p.fontMetrics().horizontalAdvance(label) + 14
            if bx + bw2 < tx + tw + detail_w:
                self._pill(p, QRectF(bx, name_rect.center().y() - 9, bw2, 18), "info", label)
        p.setFont(_font(base, theme.TYPE["small"][0]))
        p.setPen(QColor(c.faint if state == "not connected" else c.muted))
        where = f"{os.path.dirname(f.entry.relpath) or '/'} · {self.view.drive_names.get(f.entry.drive_uuid, '')}"
        p.drawText(QRectF(tx, r.top() + 31, tw, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(where, Qt.ElideMiddle, int(tw)))
        # Size, date, details
        dx = badge.left() - detail_w - 8
        p.drawText(QRectF(dx, r.top() + 9, detail_w, 22), Qt.AlignRight | Qt.AlignVCenter,
                   _detail_line(p.fontMetrics(), human_size(f.entry.size), f.details, detail_w))
        p.drawText(QRectF(dx, r.top() + 31, detail_w, 18), Qt.AlignRight | Qt.AlignVCenter,
                   human_time(f.entry.mtime_ns))
        # Keep / Trash
        p.setFont(_font(base, theme.TYPE["small"][0], 600))
        if state == "not connected":
            self._pill(p, badge, "muted", "Unplugged")
        elif state == "trash":
            self._pill(p, badge, "trash", "Trash", "trash-2")
        else:
            self._pill(p, badge, "keep", "Keep", "check")
        if hovered and self.hover.badge and state != "not connected":
            p.setPen(QPen(QColor(getattr(c, "trash" if state == "keep" else "keep")), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(badge.adjusted(-1, -1, 1, 1), 15, 15)


def _detail_line(fm: QFontMetrics, size: str, details: str, width: int) -> str:
    """Size and details when they fit; else the details alone (the size is in the side pane), cut at the end."""
    for text in (f"{size} · {details}" if details else size, details):
        if text and fm.horizontalAdvance(text) <= width:
            return text
    return fm.elidedText(details or size, Qt.ElideRight, width)
