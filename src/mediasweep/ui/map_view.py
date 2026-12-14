"""A small map of events, drawn with QGraphicsView (no web engine).

Offline by default: events are dots on a plain latitude/longitude grid. Online
OpenStreetMap tiles are opt-in (config.map_tiles_online) because the tile server
can see which area is being viewed. Tile requests only ever contain z/x/y: no photo
data. Tiles are cached in ~/.cache/mediasweep/tiles and fetched two at a time,
following the OpenStreetMap tile usage policy.
"""

from __future__ import annotations

import math
import os

from PySide6.QtCore import (
    QAbstractAnimation, QByteArray, QEasingCurve, QPointF, QRectF, Qt, QTimer, QUrl, QVariantAnimation, Signal,
)
from PySide6.QtGui import QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPixmap, QTransform
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QCheckBox, QGraphicsEllipseItem, QGraphicsItem, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QMenu,
    QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from shiboken6 import isValid

from ..core import paths
from . import theme

TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
USER_AGENT = "mediasweep/0.1 (desktop photo organiser; Linux)"
WORLD = 256.0  # scene units: the whole world at zoom 0
MAX_PARALLEL = 2


def project(lat: float, lon: float) -> QPointF:
    lat = max(-85.0511, min(85.0511, lat))
    x = (lon + 180.0) / 360.0 * WORLD
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * WORLD
    return QPointF(x, y)


CLUSTER_PX = 30      # dots closer than this on screen merge into one
ANIM_MS = 220        # wheel zoom glide (tests set 0)
FIT_MS = 380         # Fit / jump to an event
MIN_SCALE, MAX_SCALE = 2.0, 2.0 ** 19
WHEEL_STEP = 2 ** (1 / 3)   # one mouse-wheel notch; touchpads send fractions of a notch


def cluster_points(points: list[tuple[object, float, float, float]], radius: float) -> list[list[object]]:
    """Greedy clustering: biggest first; a point joins the first cluster whose anchor (its biggest
    member) is within `radius`. points: (key, x, y, weight). Returns lists of keys, biggest first."""
    clusters: list[tuple[float, float, list]] = []
    for key, x, y, _w in sorted(points, key=lambda p: -p[3]):
        for cx, cy, members in clusters:
            if (cx - x) ** 2 + (cy - y) ** 2 <= radius * radius:
                members.append(key)
                break
        else:
            clusters.append((x, y, [key]))
    return [m for _, _, m in clusters]


class _Marker(QGraphicsItem):
    """One dot (with a count when several events are merged) and its label, drawn at screen size."""
    FONT = QFont("Sans", 8)
    BOLD = QFont("Sans", 8, QFont.Bold)

    def __init__(self, keys: list[int], label: str, files: int, tooltip: str, selected: bool):
        super().__init__()
        self.keys = keys
        self.count = len(keys)
        self.r = (9 + min(5, math.log2(self.count)) if self.count > 1 else 5 + min(6, math.log2(max(1, files))))
        self.label = label
        self.selected = selected
        self.show_label = True
        fm = QFontMetricsF(self.FONT)
        self.text_w, self.text_h = fm.horizontalAdvance(label) + 8, fm.height() + 2
        self.setFlag(QGraphicsItem.ItemIgnoresTransformations)
        self.setZValue(10)
        self.setToolTip(tooltip)
        self.setCursor(Qt.PointingHandCursor)
        self.setData(0, keys[0] if self.count == 1 else list(keys))

    def label_rect(self) -> QRectF:
        return QRectF(self.r + 3, -self.text_h / 2, self.text_w, self.text_h)

    def boundingRect(self) -> QRectF:
        dot = QRectF(-self.r - 2, -self.r - 2, 2 * self.r + 4, 2 * self.r + 4)
        return dot.united(self.label_rect()) if self.show_label and self.label else dot

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addEllipse(QPointF(0, 0), self.r + 2, self.r + 2)
        if self.show_label and self.label:
            path.addRect(self.label_rect())
        return path

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(theme.colour("card"), 1.5))
        painter.setBrush(theme.colour("accent" if self.selected else "info"))
        painter.drawEllipse(QPointF(0, 0), self.r, self.r)
        if self.count > 1:
            painter.setPen(theme.colour("on_accent" if self.selected else "card"))
            painter.setFont(self.BOLD)
            painter.drawText(QRectF(-self.r, -self.r, 2 * self.r, 2 * self.r), Qt.AlignCenter, str(self.count))
        if self.show_label and self.label:
            rect = self.label_rect()
            painter.setPen(Qt.NoPen)
            bg = theme.colour("card")
            bg.setAlpha(225)
            painter.setBrush(bg)
            painter.drawRoundedRect(rect, 3, 3)
            painter.setPen(theme.colour("text"))
            painter.setFont(self.FONT)
            painter.drawText(rect, Qt.AlignCenter, self.label)


class _Canvas(QGraphicsView):
    zoomed = Signal()        # the scale changed (each animation frame, resize)
    moved = Signal()         # panned
    settled = Signal()       # nothing has changed for a moment: time to load tiles
    clicked = Signal(object)  # an event id, or a list of ids (a merged dot)

    def __init__(self, scene):
        super().__init__(scene)
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.SmartViewportUpdate)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setBackgroundBrush(theme.colour("map_bg"))
        self.anim = QVariantAnimation(self)
        self.anim.setStartValue(0.0)
        self.anim.setEndValue(1.0)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.anim.valueChanged.connect(self._step)
        self.anim.finished.connect(self._settle_soon)
        self._plan: tuple | None = None   # (s0, c0, s1, c1, anchor or None)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(120)
        self._settle.timeout.connect(self.settled)

    # view state ------------------------------------------------------------------

    def scale_now(self) -> float:
        return self.transform().m11()

    def centre_now(self) -> QPointF:
        return self.mapToScene(self.viewport().rect().center())

    def set_view(self, scale: float, centre: QPointF) -> None:
        self.setTransform(QTransform.fromScale(scale, scale))
        self.centerOn(centre)
        self.zoomed.emit()
        self._settle_soon()

    def glide(self, scale: float, centre: QPointF | None = None, anchor: tuple | None = None,
              ms: int | None = None):
        """Animate to `scale` (log-interpolated). With `anchor` (scene point, view point) the scene point
        stays under that view point all the way (wheel zoom); else the centre moves to `centre`."""
        scale = min(max(scale, MIN_SCALE), MAX_SCALE)
        s0, c0 = self.scale_now(), self.centre_now()
        if anchor is not None:
            a = anchor[0]
            centre = QPointF(a.x() + (c0.x() - a.x()) * s0 / scale, a.y() + (c0.y() - a.y()) * s0 / scale)
        self.anim.stop()
        ms = FIT_MS if ms is None else ms
        if ms <= 0 or not self.isVisible():
            self._plan = None
            self.set_view(scale, centre)
            return
        self._plan = (s0, c0, scale, centre, anchor)
        self.anim.setDuration(ms)
        self.anim.start()

    def target_scale(self) -> float:
        if self.anim.state() == QAbstractAnimation.Running and self._plan:
            return self._plan[2]
        return self.scale_now()

    def _step(self, t) -> None:
        if not self._plan:
            return
        s0, c0, s1, c1, anchor = self._plan
        s = math.exp(math.log(s0) + (math.log(s1) - math.log(s0)) * float(t))
        if anchor is not None:
            a = anchor[0]
            c = QPointF(a.x() + (c0.x() - a.x()) * s0 / s, a.y() + (c0.y() - a.y()) * s0 / s)
        else:
            c = QPointF(c0.x() + (c1.x() - c0.x()) * float(t), c0.y() + (c1.y() - c0.y()) * float(t))
        self.setTransform(QTransform.fromScale(s, s))
        self.centerOn(c)
        self.zoomed.emit()

    def _settle_soon(self) -> None:
        self._settle.start()

    # input -------------------------------------------------------------------------

    def wheelEvent(self, event) -> None:
        dy = event.angleDelta().y()
        if not dy:
            return
        target = self.target_scale() * WHEEL_STEP ** (dy / 120)
        pos = event.position().toPoint()
        self.glide(target, anchor=(self.mapToScene(pos), pos), ms=ANIM_MS)
        event.accept()

    def mousePressEvent(self, event) -> None:
        self._down = event.position()
        self.anim.stop()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        down = getattr(self, "_down", None)
        if down is not None and (event.position() - down).manhattanLength() < 5:
            for item in self.items(event.position().toPoint()):
                if item.data(0) is not None:
                    self.clicked.emit(item.data(0))
                    break

    def mouseDoubleClickEvent(self, event) -> None:
        pos = event.position().toPoint()
        self.glide(self.target_scale() * 2, anchor=(self.mapToScene(pos), pos))

    def scrollContentsBy(self, dx, dy) -> None:
        super().scrollContentsBy(dx, dy)
        if self.anim.state() != QAbstractAnimation.Running:
            self.moved.emit()
            self._settle_soon()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.zoomed.emit()
        self._settle_soon()


class MapView(QWidget):
    event_clicked = Signal(int)

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self.scene = QGraphicsScene(QRectF(0, 0, WORLD, WORLD), self)
        self.view = _Canvas(self.scene)
        self.view.setAccessibleName("Map of the events")
        self.view.zoomed.connect(self._zoomed)
        self.view.moved.connect(self._draw_background_quick)
        self.view.settled.connect(self._refresh)
        self.view.clicked.connect(self._clicked)
        self.online = QCheckBox("Online map tiles (OpenStreetMap)")
        self.online.setChecked(bool(getattr(config, "map_tiles_online", False)))
        self.online.toggled.connect(self._online_toggled)
        fit = QPushButton("Fit")
        fit.clicked.connect(lambda: self.fit(animate=True))
        self.credit = QLabel("© <a href='https://www.openstreetmap.org/copyright'>OpenStreetMap</a> contributors")
        self.credit.setOpenExternalLinks(True)
        self.note = QLabel("Offline map: dots are events (a number = several close together). "
                           "Scroll or double-click to zoom, drag to move.")
        theme.set_role(self.note, "small")
        bar = QHBoxLayout()
        bar.addWidget(self.online)
        bar.addWidget(fit)
        bar.addStretch(1)
        bar.addWidget(self.note)
        bar.addWidget(self.credit)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(bar)
        lay.addWidget(self.view, 1)

        self._grid: list = []
        self._tiles: dict[tuple[int, int, int], object] = {}
        self._wanted: set[tuple[int, int, int]] = set()
        self._pending: dict[tuple[int, int, int], QNetworkReply] = {}
        self._queue: list[tuple[int, int, int]] = []
        self._events: dict[int, tuple[str, QPointF, int]] = {}   # id -> (label, position, files)
        self._markers: list[_Marker] = []
        self._layout_scale = 0.0
        self._points: list = []
        self._selected: int | None = None
        self.net = QNetworkAccessManager(self)
        self.tile_dir = os.path.join(paths.ensure(paths.cache_dir()), "tiles")
        self._update_labels()

    # --- data ---------------------------------------------------------------------

    def set_events(self, events: list[tuple[int, str, float, float, int]]) -> None:
        """(event id, label, lat, lon, files) for events that have a location."""
        self._events = {eid: (label, project(lat, lon), n) for eid, label, lat, lon, n in events}
        self.set_points([])
        self.fit(animate=False)
        self._layout(force=True)

    def set_points(self, points: list[tuple[float, float]]) -> None:
        """Individual photo locations of the selected event."""
        for it in self._points:
            self.scene.removeItem(it)
        self._points = []
        for lat, lon in points:
            d = QGraphicsEllipseItem(-3, -3, 6, 6)
            d.setPos(project(lat, lon))
            d.setFlag(QGraphicsEllipseItem.ItemIgnoresTransformations)
            d.setBrush(theme.brush("accent"))
            d.setPen(QPen(theme.colour("card"), 1))
            d.setZValue(9)
            self.scene.addItem(d)
            self._points.append(d)

    def select(self, eid: int | None, points: list[tuple[float, float]] = ()) -> None:
        self._selected = eid
        self.set_points(points)
        self._layout(force=True)
        if points:
            self._fit_to([project(la, lo) for la, lo in points], min_span=0.015, animate=True)  # >= ~2 km across
        elif eid in self._events:
            self.view.glide(max(self.view.scale_now(), self._separating_scale([eid])), self._events[eid][1])

    def fit(self, animate: bool = False) -> None:
        self._fit_to([pos for _, pos, _ in self._events.values()], min_span=0.02, animate=animate)

    def _fit_to(self, pts: list[QPointF], min_span: float, animate: bool = False) -> None:
        if not pts:
            rect = self.scene.sceneRect()
        else:
            xs, ys = [p.x() for p in pts], [p.y() for p in pts]
            w, h = max(max(xs) - min(xs), min_span), max(max(ys) - min(ys), min_span)
            rect = QRectF(min(xs) - w * 0.15, min(ys) - h * 0.15, w * 1.3, h * 1.3)
        vp = self.view.viewport().rect()
        scale = min(vp.width() / rect.width(), vp.height() / rect.height()) if not vp.isEmpty() else MIN_SCALE
        self.view.glide(scale, rect.center(), ms=None if animate else 0)
        self._refresh()

    # --- dots and labels ----------------------------------------------------------------

    def _zoomed(self) -> None:
        self._layout()
        self._draw_background_quick()

    def _layout(self, force: bool = False) -> None:
        """Merge dots that would overlap at this zoom, and hide labels that would collide."""
        if not isValid(self.scene):
            return
        scale = self.view.scale_now()
        if not force and self._layout_scale and abs(scale / self._layout_scale - 1) < 0.02:
            return
        self._layout_scale = scale
        for m in self._markers:
            self.scene.removeItem(m)
        self._markers = []
        ev = self._events
        groups = cluster_points([(eid, pos.x(), pos.y(), n) for eid, (_, pos, n) in ev.items()],
                                CLUSTER_PX / max(scale, 1e-9))
        placed: list[QRectF] = []
        for keys in groups:            # biggest first: they get their labels before smaller neighbours
            first = keys[0]
            label, pos, n = ev[first]
            files = sum(ev[k][2] for k in keys)
            names = [ev[k][0] or "(no name)" for k in keys]
            if len(keys) > 1:
                label = f"{label or names[0]} + {len(keys) - 1} more"
                tip = "\n".join(f"{ev[k][0] or '(no name)'} · {ev[k][2]} file{'s' if ev[k][2] != 1 else ''}"
                                 for k in keys) + "\nClick to zoom in"
            else:
                tip = f"{label} · {n} file{'s' if n != 1 else ''}"
            m = _Marker(keys, label, files, tip, self._selected in keys)
            m.setPos(pos)
            at = self.view.mapFromScene(pos)
            rect = m.label_rect().translated(at.x(), at.y())
            m.show_label = bool(label) and not any(rect.intersects(r) for r in placed)
            if m.show_label:
                placed.append(rect)
            placed.append(QRectF(at.x() - m.r, at.y() - m.r, 2 * m.r, 2 * m.r))
            self.scene.addItem(m)
            self._markers.append(m)

    def _separating_scale(self, keys: list[int]) -> float:
        """The zoom at which these events no longer merge (inf if they're at the same spot)."""
        pts = [self._events[k][1] for k in keys if k in self._events]
        closest = min((math.hypot(a.x() - b.x(), a.y() - b.y()) for i, a in enumerate(pts) for b in pts[i + 1:]),
                      default=0.0)
        return CLUSTER_PX * 1.3 / closest if closest > 0 else math.inf

    def _clicked(self, data) -> None:
        if not isinstance(data, list):
            self.event_clicked.emit(int(data))
            return
        need = self._separating_scale(data)
        if need <= MAX_SCALE:
            pts = [self._events[k][1] for k in data]
            centre = QPointF(sum(p.x() for p in pts) / len(pts), sum(p.y() for p in pts) / len(pts))
            self.view.glide(max(need, self.view.scale_now() * 1.5), centre)
            return
        menu = QMenu(self)   # same spot: they can never be pulled apart, so pick from a list
        for k in data:
            label, _, n = self._events[k]
            menu.addAction(f"{label or '(no name)'} · {n} file{'s' if n != 1 else ''}",
                           lambda k=k: self.event_clicked.emit(k))
        menu.popup(self.view.mapToGlobal(self.view.viewport().rect().center()))

    # --- background: grid (offline) or tiles (online) ---------------------------------

    def _online_toggled(self, on: bool) -> None:
        if on and not getattr(self.config, "map_tiles_online", False):
            ok = QMessageBox.question(
                self, "Online map tiles",
                "Map pictures will be downloaded from OpenStreetMap's tile servers.\n\n"
                "Those servers can see which area of the map you are looking at (for example, where your "
                "holiday photos were taken). Your photos and their GPS data are never sent.\n\n"
                "Turn on online map tiles?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ok != QMessageBox.Yes:
                self.online.blockSignals(True)
                self.online.setChecked(False)
                self.online.blockSignals(False)
                return
        self.config.map_tiles_online = on
        self.config.save()
        if not on:
            for reply in self._pending.values():
                reply.abort()
            self._pending.clear()
            self._queue.clear()
            for item in self._tiles.values():
                self.scene.removeItem(item)
            self._tiles.clear()
        self._update_labels()
        self._refresh()

    def _update_labels(self) -> None:
        on = self.online.isChecked()
        self.credit.setVisible(on)
        self.note.setVisible(not on)

    def _zoom_level(self) -> int:
        scale = self.view.transform().m11()
        return max(0, min(19, int(round(math.log2(max(scale, 1.0))))))

    def _visible(self) -> QRectF:
        return self.view.mapToScene(self.view.viewport().rect()).boundingRect().intersected(self.scene.sceneRect())

    def _refresh(self) -> None:
        if not isValid(self.scene):  # being torn down
            return
        if self.online.isChecked():
            self._load_tiles()
        else:
            self._draw_grid()

    def _draw_background_quick(self) -> None:
        """While zooming/panning: the cheap grid follows at once; tiles wait until the view settles."""
        if isValid(self.scene) and not self.online.isChecked():
            self._draw_grid()

    def _draw_grid(self) -> None:
        for it in self._grid:
            self.scene.removeItem(it)
        self._grid = []
        rect = self._visible()
        if rect.isEmpty():
            return
        lon_span = rect.width() / WORLD * 360
        step = next(s for s in (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 30, 60) if lon_span / s <= 12)
        pen = QPen(theme.colour("map_grid"))
        pen.setCosmetic(True)
        lon = math.floor((rect.left() / WORLD * 360 - 180) / step) * step
        while lon <= rect.right() / WORLD * 360 - 180:
            x = (lon + 180) / 360 * WORLD
            self._grid.append(self.scene.addLine(x, rect.top(), x, rect.bottom(), pen))
            lon += step
        top_lat = _lat_of(rect.top())
        lat = math.floor(_lat_of(rect.bottom()) / step) * step
        while lat <= top_lat:
            y = project(lat, 0).y()
            self._grid.append(self.scene.addLine(rect.left(), y, rect.right(), y, pen))
            lat += step
        for it in self._grid:
            it.setZValue(-5)

    def _load_tiles(self) -> None:
        for it in self._grid:
            self.scene.removeItem(it)
        self._grid = []
        z = self._zoom_level()
        n = 2 ** z
        size = WORLD / n
        rect = self._visible()
        x0, x1 = int(max(0, rect.left() // size)), int(min(n - 1, rect.right() // size))
        y0, y1 = int(max(0, rect.top() // size)), int(min(n - 1, rect.bottom() // size))
        wanted = [(z, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
        if len(wanted) > 64:
            return
        self._wanted = set(wanted)
        for key, item in self._tiles.items():  # other zoom levels stay underneath until this one is in
            item.setZValue(-10 if key[0] == z else -20 - abs(key[0] - z))
        self._queue = [k for k in wanted if k not in self._tiles and k not in self._pending]
        for k in list(self._queue):
            if self._from_disk(k):
                self._queue.remove(k)
        self._purge_tiles()
        self._pump()

    def _tile_path(self, key) -> str:
        z, x, y = key
        return os.path.join(self.tile_dir, str(z), str(x), f"{y}.png")

    def _from_disk(self, key) -> bool:
        path = self._tile_path(key)
        if os.path.exists(path):
            pix = QPixmap(path)
            if not pix.isNull():
                self._place(key, pix)
                return True
        return False

    def _place(self, key, pix: QPixmap) -> None:
        z, x, y = key
        size = WORLD / (2 ** z)
        item = self.scene.addPixmap(pix)
        item.setTransformationMode(Qt.SmoothTransformation)
        item.setScale(size / 256.0)
        item.setPos(x * size, y * size)
        item.setZValue(-10)
        self._tiles[key] = item
        self._purge_tiles()

    def _purge_tiles(self) -> None:
        """Drop other zoom levels once every tile of the current view is in (or when too many pile up)."""
        if not self._wanted:
            return
        z = next(iter(self._wanted))[0]
        complete = all(k in self._tiles for k in self._wanted)
        others = [k for k in self._tiles if k[0] != z]
        if complete or len(self._tiles) > 300:
            for k in others:
                self.scene.removeItem(self._tiles.pop(k))

    def _pump(self) -> None:
        while self._queue and len(self._pending) < MAX_PARALLEL and self.online.isChecked():
            key = self._queue.pop(0)
            z, x, y = key
            req = QNetworkRequest(QUrl(TILE_URL.format(z=z, x=x, y=y)))
            req.setRawHeader(QByteArray(b"User-Agent"), QByteArray(USER_AGENT.encode()))
            reply = self.net.get(req)
            self._pending[key] = reply
            reply.finished.connect(lambda k=key, r=reply: self._got(k, r))

    def _got(self, key, reply: QNetworkReply) -> None:
        self._pending.pop(key, None)
        if reply.error() == QNetworkReply.NoError:
            data = bytes(reply.readAll())
            pix = QPixmap()
            if pix.loadFromData(data) and self.online.isChecked():
                path = self._tile_path(key)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path + ".part", "wb") as f:
                    f.write(data)
                os.replace(path + ".part", path)
                if key[0] == self._zoom_level():
                    self._place(key, pix)
        reply.deleteLater()
        self._pump()


def _lat_of(y: float) -> float:
    n = math.pi - 2 * math.pi * y / WORLD
    return math.degrees(math.atan(math.sinh(n)))
