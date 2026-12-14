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

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QCheckBox, QGraphicsEllipseItem, QGraphicsScene, QGraphicsSimpleTextItem, QGraphicsView, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from shiboken6 import isValid

from ..core import paths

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


class _Canvas(QGraphicsView):
    zoomed = Signal()
    clicked = Signal(int)

    def __init__(self, scene):
        super().__init__(scene)
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setBackgroundBrush(QColor("#eef2f5"))

    def wheelEvent(self, event) -> None:
        factor = 1.25 if event.angleDelta().y() > 0 else 0.8
        scale = self.transform().m11() * factor
        if 2 <= scale <= 2 ** 19:
            self.scale(factor, factor)
            self.zoomed.emit()

    def mousePressEvent(self, event) -> None:
        self._down = event.position()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        down = getattr(self, "_down", None)
        if down is not None and (event.position() - down).manhattanLength() < 5:
            for item in self.items(event.position().toPoint()):
                if item.data(0) is not None:
                    self.clicked.emit(int(item.data(0)))
                    break

    def scrollContentsBy(self, dx, dy) -> None:
        super().scrollContentsBy(dx, dy)
        self.zoomed.emit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.zoomed.emit()


class MapView(QWidget):
    event_clicked = Signal(int)

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self.scene = QGraphicsScene(QRectF(0, 0, WORLD, WORLD), self)
        self.view = _Canvas(self.scene)
        self.view.zoomed.connect(self._refresh)
        self.view.clicked.connect(self.event_clicked)
        self.online = QCheckBox("Online map tiles (OpenStreetMap)")
        self.online.setChecked(bool(getattr(config, "map_tiles_online", False)))
        self.online.toggled.connect(self._online_toggled)
        fit = QPushButton("Fit")
        fit.clicked.connect(self.fit)
        self.credit = QLabel("© <a href='https://www.openstreetmap.org/copyright'>OpenStreetMap</a> contributors")
        self.credit.setOpenExternalLinks(True)
        self.note = QLabel("Offline map: dots are events. Scroll to zoom, drag to move.")
        self.note.setStyleSheet("color: #666")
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
        self._pending: dict[tuple[int, int, int], QNetworkReply] = {}
        self._queue: list[tuple[int, int, int]] = []
        self._markers: dict[int, tuple] = {}
        self._points: list = []
        self._selected: int | None = None
        self.net = QNetworkAccessManager(self)
        self.tile_dir = os.path.join(paths.ensure(paths.cache_dir()), "tiles")
        self._update_labels()

    # --- data ---------------------------------------------------------------------

    def set_events(self, events: list[tuple[int, str, float, float, int]]) -> None:
        """(event id, label, lat, lon, files) for events that have a location."""
        for dot, text in self._markers.values():
            self.scene.removeItem(dot)
            self.scene.removeItem(text)
        self._markers.clear()
        self.set_points([])
        for eid, label, lat, lon, n in events:
            p = project(lat, lon)
            r = 5 + min(6, math.log2(max(1, n)))
            dot = QGraphicsEllipseItem(-r, -r, 2 * r, 2 * r)
            dot.setPos(p)
            dot.setFlag(QGraphicsEllipseItem.ItemIgnoresTransformations)
            dot.setBrush(QBrush(QColor("#2f6fb5")))
            dot.setPen(QPen(Qt.white, 1.5))
            dot.setZValue(10)
            dot.setToolTip(f"{label} · {n} files")
            dot.setData(0, eid)
            dot.setCursor(Qt.PointingHandCursor)
            text = QGraphicsSimpleTextItem(label)
            text.setFont(QFont("Sans", 8))
            text.setPos(p)
            text.setFlag(QGraphicsSimpleTextItem.ItemIgnoresTransformations)
            text.setZValue(11)
            self.scene.addItem(dot)
            self.scene.addItem(text)
            self._markers[eid] = (dot, text)
        self._highlight()
        self.fit()

    def set_points(self, points: list[tuple[float, float]]) -> None:
        """Individual photo locations of the selected event."""
        for it in self._points:
            self.scene.removeItem(it)
        self._points = []
        for lat, lon in points:
            d = QGraphicsEllipseItem(-3, -3, 6, 6)
            d.setPos(project(lat, lon))
            d.setFlag(QGraphicsEllipseItem.ItemIgnoresTransformations)
            d.setBrush(QBrush(QColor("#e67e22")))
            d.setPen(QPen(Qt.white, 1))
            d.setZValue(9)
            self.scene.addItem(d)
            self._points.append(d)

    def select(self, eid: int | None, points: list[tuple[float, float]] = ()) -> None:
        self._selected = eid
        self._highlight()
        self.set_points(points)
        if points:
            self._fit_to([project(la, lo) for la, lo in points], min_span=0.015)  # at least ~2 km across
        elif eid in self._markers:
            self.view.centerOn(self._markers[eid][0].pos())

    def _highlight(self) -> None:
        for eid, (dot, _) in self._markers.items():
            dot.setBrush(QBrush(QColor("#d35400" if eid == self._selected else "#2f6fb5")))

    def fit(self) -> None:
        self._fit_to([d.pos() for d, _ in self._markers.values()], min_span=0.02)

    def _fit_to(self, pts: list[QPointF], min_span: float) -> None:
        if not pts:
            self.view.fitInView(self.scene.sceneRect(), Qt.KeepAspectRatio)
        else:
            xs, ys = [p.x() for p in pts], [p.y() for p in pts]
            w, h = max(max(xs) - min(xs), min_span), max(max(ys) - min(ys), min_span)
            self.view.fitInView(QRectF(min(xs) - w * 0.15, min(ys) - h * 0.15, w * 1.3, h * 1.3), Qt.KeepAspectRatio)
        self._refresh()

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

    def _draw_grid(self) -> None:
        for it in self._grid:
            self.scene.removeItem(it)
        self._grid = []
        rect = self._visible()
        if rect.isEmpty():
            return
        lon_span = rect.width() / WORLD * 360
        step = next(s for s in (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 30, 60) if lon_span / s <= 12)
        pen = QPen(QColor("#c9d3dc"))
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
        for key, item in list(self._tiles.items()):  # keep only this zoom level
            if key[0] != z:
                self.scene.removeItem(item)
                del self._tiles[key]
        self._queue = [k for k in wanted if k not in self._tiles and k not in self._pending]
        for k in list(self._queue):
            if self._from_disk(k):
                self._queue.remove(k)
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
