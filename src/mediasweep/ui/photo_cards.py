"""Photos & Videos review: event cards (a 2x2 mosaic, place, dates, counts, a Sort/Skip pill) and a thumbnail
grid of the selected event's photos.

Both are views over models the photo sorter already has, sharing their selection models:
- EventCards shows the events QTreeWidget's rows (so selecting, merging and splitting work as before);
- PhotoGrid shows the PreviewTable's filtered rows (so ticks go through PreviewModel and are re-validated).
Neither changes any file."""

from __future__ import annotations

import os

from PySide6.QtCore import QModelIndex, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractItemView, QListView, QStyle, QStyledItemDelegate

from . import theme
from .icons import FILE_TYPES, icon
from .thumb_loader import loader

ROLE_GROUP = Qt.UserRole          # the events tree's own roles
ROLE_CARD = Qt.UserRole + 2       # dict the photo view fills in for each event row
CARD_H = 100
MOSAIC = 76
PILL_W = 84
CELL = QSize(176, 156)
THUMB = QSize(164, 112)
VIDEO = FILE_TYPES["video"]


def _font(base: QFont, px: float, weight: int = 400) -> QFont:
    f = QFont(base)
    f.setPixelSize(round(px))
    f.setWeight(QFont.Weight(weight))
    return f


def _pill(p: QPainter, r: QRectF, colour: str, text: str, icon_name: str | None = None) -> None:
    c = theme.colours()
    p.setPen(Qt.NoPen)
    p.setBrush(theme.tint(colour))
    p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
    p.setPen(QColor(getattr(c, colour)))
    if icon_name:
        w = 14 + 5 + p.fontMetrics().horizontalAdvance(text)
        x = r.center().x() - w / 2
        icon(icon_name, colour).paint(p, QRect(int(x), int(r.center().y() - 7), 14, 14))
        p.drawText(QRectF(x + 19, r.top(), r.width(), r.height()), Qt.AlignLeft | Qt.AlignVCenter, text)
    else:
        p.drawText(r, Qt.AlignCenter, text)


def _cover(p: QPainter, pix, target: QRectF) -> None:
    """Draw pix filling target (cropped, like a photo frame)."""
    s = pix.size().scaled(target.size().toSize(), Qt.KeepAspectRatioByExpanding)
    p.drawPixmap(QRectF(target.center().x() - s.width() / 2, target.center().y() - s.height() / 2,
                        s.width(), s.height()).toRect(), pix)


# --- events ----------------------------------------------------------------------------------------------


def pill_rect(r: QRect) -> QRect:
    return QRect(r.right() - PILL_W - 12, r.bottom() - 34, PILL_W, 24)


class EventDelegate(QStyledItemDelegate):
    def __init__(self, cards: "EventCards"):
        super().__init__(cards)
        self.cards = cards

    def sizeHint(self, option, index) -> QSize:
        return QSize(300, CARD_H)

    def paint(self, p: QPainter, option, index) -> None:
        c = theme.colours()
        card = index.data(ROLE_CARD) or {}
        r = QRectF(option.rect).adjusted(2, 3, -2, -3)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        focus = bool(option.state & QStyle.State_HasFocus) and self.cards.hasFocus()
        p.setPen(QPen(QColor(c.accent if selected else c.border), 2 if selected and focus else 1))
        p.setBrush(theme.tint("accent", 0.08) if selected else QColor(c.card_hover if hovered else c.card))
        p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), theme.RADIUS["card"], theme.RADIUS["card"])
        # Mosaic of the first photos
        m = QRectF(r.left() + 10, r.center().y() - MOSAIC / 2, MOSAIC, MOSAIC)
        clip = QPainterPath()
        clip.addRoundedRect(m, 6, 6)
        p.setClipPath(clip)
        p.fillRect(m, QColor(c.sidebar))
        thumbs = [t for t in card.get("thumbs", []) if t]
        pix = [loader().pixmap(t, QSize(MOSAIC * 2, MOSAIC * 2)) for t in thumbs[:4]]
        pix = [x for x in pix if x is not None and not x.isNull()]
        if len(pix) >= 4:
            half = (MOSAIC - 2) / 2
            for k, x in enumerate(pix[:4]):
                cell = QRectF(m.left() + (k % 2) * (half + 2), m.top() + (k // 2) * (half + 2), half, half)
                _cover(p, x, cell)
        elif pix:
            _cover(p, pix[0], m)
        else:
            icon("images", "muted").paint(p, m.adjusted(24, 24, -24, -24).toRect())
        p.setClipping(False)
        # Text
        x = m.right() + 12
        pill = QRectF(pill_rect(option.rect))
        w = r.right() - x - 10
        base = option.font
        p.setFont(_font(base, theme.TYPE["heading"][0] - 1, 600))
        p.setPen(QColor(c.text))
        title = card.get("title", index.data(Qt.DisplayRole) or "")
        p.drawText(QRectF(x, r.top() + 8, w, 22), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(title, Qt.ElideRight, int(w)))
        p.setFont(_font(base, theme.TYPE["small"][0]))
        p.setPen(QColor(c.muted))
        fm = p.fontMetrics()
        p.drawText(QRectF(x, r.top() + 30, w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(card.get("when", ""), Qt.ElideRight, int(w)))
        p.drawText(QRectF(x, r.top() + 48, w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(card.get("counts", ""), Qt.ElideRight, int(w)))
        # Flags (guessed dates, copies already in the library, renamed by you)
        fx = x
        p.setFont(_font(base, theme.TYPE["small"][0] - 1, 600))
        for text, colour in card.get("flags", []):
            fw = p.fontMetrics().horizontalAdvance(text) + 14
            if fx + fw > pill.left() - 6:
                break
            _pill(p, QRectF(fx, pill.top() + 3, fw, 18), colour, text)
            fx += fw + 6
        state = self.cards.state(index)
        p.setFont(_font(base, theme.TYPE["small"][0], 600))
        verb = self.cards.verb
        if state == "on":
            _pill(p, pill, "keep", verb, "check")
        elif state == "some":
            _pill(p, pill, "review", "Some", "check")
        elif state == "off":
            _pill(p, pill, "muted", "Skip")
        elif state == "blocked":
            _pill(p, pill, "muted", "Left alone")
        p.restore()


class EventCards(QListView):
    """The events as cards. Shares the events tree's model and selection; the pill ticks a whole event."""

    toggled = Signal()

    def __init__(self, tree, preview, parent=None):
        super().__init__(parent)
        self.tree, self.preview = tree, preview
        self.verb = "Sort"
        self.setModel(tree.model())
        self.setSelectionModel(tree.selectionModel())
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setItemDelegate(EventDelegate(self))
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.setFrameShape(QListView.NoFrame)
        self.setSpacing(1)
        self.setAccessibleName("Events")
        self.doubleClicked.connect(lambda idx: idx.data(ROLE_GROUP) is not None and self.rename())
        self.rename = lambda: None
        theme.manager().changed.connect(self.viewport().update)
        loader().ready.connect(self._thumb_ready)   # a bound slot: dropped when this widget goes

    def _thumb_ready(self, _path: str) -> None:
        self.viewport().update()

    def rows_of(self, index: QModelIndex) -> list[int]:
        """Plan rows of this event (or of all events)."""
        pm = self.preview.model
        if pm is None:
            return []
        g = index.data(ROLE_GROUP)
        return [i for i, m in enumerate(pm.plan.moves) if g is None or m.group == g]

    def state(self, index: QModelIndex) -> str:
        pm = self.preview.model
        if pm is None:
            return ""
        moves = [pm.plan.moves[i] for i in self.rows_of(index)]
        ok = [m for m in moves if m.ok and m.info.get("role", "main") == "main"]
        if not ok:
            return "blocked"
        on = sum(m.checked for m in ok)
        return "on" if on == len(ok) else ("off" if not on else "some")

    def toggle(self, index: QModelIndex) -> None:
        pm = self.preview.model
        if pm is None:
            return
        on = self.state(index) != "on"
        for i in self.rows_of(index):
            if pm.plan.moves[i].ok and pm.plan.moves[i].checked != on:
                pm.setData(pm.index(i, 0), Qt.Checked if on else Qt.Unchecked, Qt.CheckStateRole)
        self.viewport().update()
        self.toggled.emit()

    def mousePressEvent(self, ev) -> None:
        idx = self.indexAt(ev.position().toPoint())
        if idx.isValid() and ev.button() == Qt.LeftButton and pill_rect(self.visualRect(idx)).contains(
                ev.position().toPoint()):
            self.toggle(idx)
            return
        super().mousePressEvent(ev)

    def keyPressEvent(self, ev) -> None:
        idx = self.currentIndex()
        if idx.isValid() and ev.key() == Qt.Key_Space:
            self.toggle(idx)
            return
        if idx.isValid() and ev.key() == Qt.Key_F2:
            self.rename()
            return
        super().keyPressEvent(ev)


# --- photos of the selected event ---------------------------------------------------------------------------


class PhotoDelegate(QStyledItemDelegate):
    def __init__(self, grid: "PhotoGrid"):
        super().__init__(grid)
        self.grid = grid

    def sizeHint(self, option, index) -> QSize:
        return CELL

    def paint(self, p: QPainter, option, index) -> None:
        c = theme.colours()
        m = self.grid.move(index)
        if m is None:
            return
        r = QRectF(option.rect).adjusted(4, 4, -4, -4)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        selected = bool(option.state & QStyle.State_Selected)
        if selected:
            p.setPen(QPen(QColor(c.accent), 2))
            p.setBrush(theme.tint("accent", 0.10))
            p.drawRoundedRect(r, 8, 8)
        t = QRectF(r.left() + (r.width() - THUMB.width()) / 2, r.top() + 4, THUMB.width(), THUMB.height())
        clip = QPainterPath()
        clip.addRoundedRect(t, 6, 6)
        p.setClipPath(clip)
        p.fillRect(t, QColor(c.sidebar))
        path = m.info.get("thumb")
        pix = loader().pixmap(path, QSize(THUMB.width() * 2, THUMB.height() * 2)) if path else None
        ticked = m.checked and m.ok
        if pix is not None and not pix.isNull():
            p.setOpacity(1.0 if ticked else 0.45)
            _cover(p, pix, t)
            p.setOpacity(1.0)
        else:
            icon("file-video" if os.path.splitext(m.src)[1].lower() in VIDEO else "image", "muted").paint(
                p, t.adjusted(t.width() / 2 - 16, t.height() / 2 - 16, -t.width() / 2 + 16, -t.height() / 2 + 16)
                .toRect())
        p.setClipping(False)
        # Tick badge (top-left) and a video / problem marker (top-right)
        b = QRectF(t.left() + 6, t.top() + 6, 22, 22)
        if not m.ok:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c.card))
            p.drawEllipse(b)
            icon("triangle-alert", "review").paint(p, b.adjusted(3, 3, -3, -3).toRect())
        elif ticked:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c.accent))
            p.drawEllipse(b)
            icon("check", "on_accent").paint(p, b.adjusted(4, 4, -4, -4).toRect())
        else:
            p.setPen(QPen(QColor(c.card), 2))
            p.setBrush(theme.tint("muted", 0.35))
            p.drawEllipse(b)
        if os.path.splitext(m.src)[1].lower() in VIDEO:
            v = QRectF(t.right() - 28, t.top() + 6, 22, 22)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c.card))
            p.drawEllipse(v)
            icon("play", "text").paint(p, v.adjusted(5, 5, -5, -5).toRect())
        # Name and time
        base = option.font
        p.setFont(_font(base, theme.TYPE["small"][0]))
        p.setPen(QColor(c.text if ticked else c.muted))
        fm = p.fontMetrics()
        p.drawText(QRectF(r.left() + 4, t.bottom() + 4, r.width() - 8, 16), Qt.AlignHCenter | Qt.AlignVCenter,
                   fm.elidedText(os.path.basename(m.src), Qt.ElideMiddle, int(r.width() - 8)))
        item = m.info.get("item")
        sub = (f"{item.taken:%H:%M}" + (" · guessed" if item.guessed else "")) if item is not None else ""
        if m.problems:
            sub = m.problems[0]
        p.setPen(QColor(c.review if (m.problems or (item is not None and item.guessed)) else c.muted))
        p.drawText(QRectF(r.left() + 4, t.bottom() + 20, r.width() - 8, 16), Qt.AlignHCenter | Qt.AlignVCenter,
                   fm.elidedText(sub, Qt.ElideRight, int(r.width() - 8)))
        p.restore()


class PhotoGrid(QListView):
    """Thumbnails of the rows the file list shows (same filter, same selection). Click the round badge or press
    Enter (or X) to tick / untick; Space or a double-click opens Quick Look. Companions (RAW+JPEG pairs,
    sidecars) follow their main file and aren't shown."""

    def __init__(self, preview, parent=None):
        super().__init__(parent)
        self.preview = preview
        self.setViewMode(QListView.IconMode)
        self.setResizeMode(QListView.Adjust)
        self.setMovement(QListView.Static)
        self.setUniformItemSizes(True)
        self.setGridSize(CELL)
        self.setSpacing(0)
        self.setModel(preview.proxy)
        self.setSelectionModel(preview.view.selectionModel())
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setItemDelegate(PhotoDelegate(self))
        self.setMouseTracking(True)
        self.setFrameShape(QListView.NoFrame)
        self.setAccessibleName("Photos and videos")
        self.setAccessibleDescription("Space: Quick Look. Enter: tick or untick.")
        self.doubleClicked.connect(lambda _i: self.quick_look())
        for sig in (preview.proxy.modelReset, preview.proxy.layoutChanged, preview.proxy.rowsInserted,
                    preview.proxy.rowsRemoved):
            sig.connect(self.hide_companions)
        theme.manager().changed.connect(self.viewport().update)
        loader().ready.connect(self._thumb_ready)   # a bound slot: dropped when this widget goes

    def _thumb_ready(self, _path: str) -> None:
        self.viewport().update()

    def move(self, index: QModelIndex):
        pm = self.preview.model
        if pm is None or not index.isValid():
            return None
        return pm.plan.moves[self.preview.proxy.mapToSource(index).row()]

    def hide_companions(self, *_) -> None:
        for row in range(self.preview.proxy.rowCount()):
            m = self.move(self.preview.proxy.index(row, 0))
            self.setRowHidden(row, m is None or m.info.get("role", "main") != "main")

    def toggle(self, index: QModelIndex) -> None:
        m = self.move(index)
        if m is None or not m.ok:
            return
        src = self.preview.proxy.mapToSource(index)
        self.preview.model.setData(src.siblingAtColumn(0), Qt.Unchecked if m.checked else Qt.Checked,
                                   Qt.CheckStateRole)
        self.viewport().update()

    def _badge(self, index: QModelIndex) -> QRect:
        r = self.visualRect(index).adjusted(4, 4, -4, -4)
        left = r.left() + (r.width() - THUMB.width()) // 2
        return QRect(left + 2, r.top() + 6, 32, 32)

    def mousePressEvent(self, ev) -> None:
        idx = self.indexAt(ev.position().toPoint())
        if idx.isValid() and ev.button() == Qt.LeftButton and self._badge(idx).contains(ev.position().toPoint()):
            self.setCurrentIndex(idx)
            self.toggle(idx)
            return
        super().mousePressEvent(ev)

    def shown(self) -> list:
        return [self.preview.proxy.index(r, 0) for r in range(self.preview.proxy.rowCount()) if not self.isRowHidden(r)]

    def quick_look(self) -> None:
        from .quick_look import quick_look

        idx = self.currentIndex()
        shown = self.shown()
        if not idx.isValid() or not shown:
            return
        rows = [i.row() for i in shown]
        start = rows.index(idx.row()) if idx.row() in rows else 0
        quick_look(self, [self.move(i).src for i in shown], start, lambda n: self.setCurrentIndex(shown[n]))

    def contextMenuEvent(self, ev) -> None:
        from .file_actions import file_menu

        idx = self.indexAt(ev.pos())
        m = self.move(idx)
        if m is None:
            return
        self.setCurrentIndex(idx)
        extra = [] if not m.ok else [("Untick" if m.checked else "Tick", "check", lambda: self.toggle(idx))]
        file_menu(self, m.src, quick_look=self.quick_look, extra=extra).exec(ev.globalPos())

    def keyPressEvent(self, ev) -> None:
        if self.currentIndex().isValid() and ev.key() == Qt.Key_Space:
            self.quick_look()
            return
        if self.currentIndex().isValid() and ev.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_X):
            for idx in (self.selectedIndexes() or [self.currentIndex()]):
                if idx.column() == 0:
                    self.toggle(idx)
            return
        super().keyPressEvent(ev)
