"""Compare a duplicate/similar group's photos side by side, with zoom and pan kept in step.

Ticks made here go into the Duplicates view's selection and pass the same last-copy guard
(rules.can_select) as ticking in the list. Nothing is trashed from this window.
"""

from __future__ import annotations

import os

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QImage, QImageReader, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QGraphicsPixmapItem, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from ..core import applog
from ..core.dupes import similar_videos
from ..core.dupes.exact import DupFile, DupGroup
from ..core.dupes.rules import can_select
from ..core.media import thumbs
from .fmt import human_size, human_time
from . import theme

MAX_SIDE = 6000        # larger photos are loaded scaled down to this (keeps memory sane)
SHARP_SIDE = 1024      # sharpness is measured on a copy this size, the same for every photo
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}


def load_image(path: str) -> tuple[QPixmap, QSize]:
    """The photo (EXIF rotation applied) and its real size in pixels."""
    ext = os.path.splitext(path)[1].lower()
    if ext in thumbs.HEIC_EXTS and thumbs.enable_heif():
        return _load_with_pillow(path)
    if ext not in IMAGE_EXT:
        t = thumbs.make(path) if thumbs.needs_helper(path) else None
        return (QPixmap(t) if t else QPixmap()), QSize()
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > MAX_SIDE:
        reader.setScaledSize(size.scaled(QSize(MAX_SIDE, MAX_SIDE), Qt.KeepAspectRatio))
    img = reader.read()
    if img.isNull():
        return QPixmap(), size
    real = size if size.isValid() else img.size()
    if (img.width() > img.height()) != (real.width() > real.height()) and real.width() != real.height():
        real = QSize(real.height(), real.width())   # turned upright by its EXIF orientation
    return QPixmap.fromImage(img), real


def _load_with_pillow(path: str) -> tuple[QPixmap, QSize]:
    """HEIC and other formats Qt can't read: full picture (up to MAX_SIDE), turned upright."""
    try:
        from PIL import Image, ImageOps

        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            real = QSize(*im.size)
            im = im.convert("RGBA")
            im.thumbnail((MAX_SIDE, MAX_SIDE))
            data = im.tobytes()
            img = QImage(data, im.width, im.height, 4 * im.width, QImage.Format_RGBA8888).copy()
        return QPixmap.fromImage(img), real
    except Exception as exc:
        applog.warn("Compare couldn't open %s", path, once=f"compare-open:{type(exc).__name__}")
        return QPixmap(), QSize()


def sharpness(path: str) -> float | None:
    """Variance of the Laplacian of a grey copy (higher = more fine detail = sharper)."""
    try:
        thumbs.enable_heif()
        import numpy as np
        from PIL import Image, ImageOps

        with Image.open(path) as im:
            im.draft("L", (SHARP_SIDE, SHARP_SIDE))
            im = ImageOps.exif_transpose(im).convert("L")
            im.thumbnail((SHARP_SIDE, SHARP_SIDE))
            a = np.asarray(im, dtype=np.float32)
        if a.shape[0] < 3 or a.shape[1] < 3:
            return None
        lap = (a[1:-1, :-2] + a[1:-1, 2:] + a[:-2, 1:-1] + a[2:, 1:-1] - 4 * a[1:-1, 1:-1])
        return float(lap.var())
    except Exception as exc:
        applog.warn("Compare couldn't measure the sharpness of %s", path, once=f"sharpness:{type(exc).__name__}")
        return None


class SyncView(QGraphicsView):
    """One photo. Zoom is relative to "fit in window" and the centre is a fraction of the
    photo, so photos of different resolutions show the same part at the same framing."""
    moved = Signal(object, float, float, float)   # self, zoom (1 = fit), centre x, centre y (0..1)

    def __init__(self, pix: QPixmap, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.item = QGraphicsPixmapItem(pix)
        self.item.setTransformationMode(Qt.SmoothTransformation)
        self.scene().addItem(self.item)
        self.scene().setSceneRect(QRectF(pix.rect()))
        self.setRenderHints(QPainter.SmoothPixmapTransform | QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setBackgroundBrush(theme.colour("canvas"))
        self.setMinimumSize(280, 200)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)   # fit the window, never push it
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)       # dragging still pans
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.zoom = 1.0
        self.fx = self.fy = 0.5
        self._quiet = False
        for bar in (self.horizontalScrollBar(), self.verticalScrollBar()):
            bar.valueChanged.connect(self._scrolled)

    def has_image(self) -> bool:
        return not self.item.pixmap().isNull()

    def fit_scale(self) -> float:
        r = self.scene().sceneRect()
        vp = self.viewport().size()
        if r.isEmpty() or vp.isEmpty():
            return 1.0
        return min(vp.width() / r.width(), vp.height() / r.height())

    def apply(self, zoom: float, fx: float, fy: float) -> None:
        """Show this zoom and centre without telling the others."""
        self.zoom, self.fx, self.fy = zoom, fx, fy
        if not self.has_image():
            return
        self._quiet = True
        s = self.fit_scale() * zoom
        self.resetTransform()
        self.scale(s, s)
        r = self.scene().sceneRect()
        self.centerOn(QPointF(fx * r.width(), fy * r.height()))
        self._quiet = False

    def _centre(self) -> tuple[float, float]:
        r = self.scene().sceneRect()
        c = self.mapToScene(self.viewport().rect().center())
        return (min(max(c.x() / r.width(), 0.0), 1.0), min(max(c.y() / r.height(), 0.0), 1.0)) \
            if not r.isEmpty() else (0.5, 0.5)

    def _tell(self) -> None:
        self.fx, self.fy = self._centre()
        self.moved.emit(self, self.zoom, self.fx, self.fy)

    def zoom_by(self, factor: float) -> None:
        new = min(max(self.zoom * factor, 1.0), 64.0)
        if not self.has_image() or new == self.zoom:
            return
        self._quiet = True
        f = new / self.zoom
        self.scale(f, f)
        self.zoom = new
        self._quiet = False
        self._tell()

    def wheelEvent(self, event) -> None:
        steps = event.angleDelta().y() / 120
        if steps:
            self.zoom_by(1.25 ** steps)
        event.accept()

    def _scrolled(self) -> None:
        if not self._quiet and self.has_image():
            self._tell()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.apply(self.zoom, self.fx, self.fy)


class Panel(QWidget):
    toggled = Signal(object, bool)   # DupFile, trash?
    keep_only = Signal(object)       # DupFile

    def __init__(self, f: DupFile, drive: str, stale: bool, parent=None):
        super().__init__(parent)
        self.file = f
        pix, real = (QPixmap(), QSize()) if stale else load_image(f.path)
        self.real = real
        self.view = SyncView(pix)
        self.empty = QLabel("Drive not connected" if stale else "No preview")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setVisible(pix.isNull())
        self.view.setVisible(not pix.isNull())
        self.sharp = None if stale or pix.isNull() else sharpness(f.path)
        self.badges = QLabel()
        theme.set_role(self.badges, "keep")
        bf = self.badges.font()
        bf.setBold(True)
        self.badges.setFont(bf)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        dims = f"{real.width()} × {real.height()} px · " if real.isValid() else ""
        self.info.setText(f"<b>{os.path.basename(f.path)}</b><br>{dims}{human_size(f.entry.size)}<br>"
                          f"{human_time(f.entry.mtime_ns)} · {drive}<br>"
                          f"<small>{os.path.dirname(f.entry.relpath) or '/'}</small>")
        self.info.setToolTip(f.path)
        self.trash = QCheckBox("Move to Trash")
        self.trash.setEnabled(not stale)
        self.trash.toggled.connect(lambda on: self.toggled.emit(self.file, on))
        self.keep = QPushButton("Keep only this one")
        self.keep.setToolTip("Tick every other photo in this group for the Trash")
        self.keep.setEnabled(not stale)
        self.keep.clicked.connect(lambda: self.keep_only.emit(self.file))
        row = QHBoxLayout()
        row.addWidget(self.trash)
        row.addStretch(1)
        row.addWidget(self.keep)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addWidget(self.view, 1)
        lay.addWidget(self.empty, 1)
        lay.addWidget(self.badges)
        lay.addWidget(self.info)
        lay.addLayout(row)

    def set_trash(self, on: bool) -> None:
        self.trash.blockSignals(True)
        self.trash.setChecked(on)
        self.trash.blockSignals(False)
        self.setStyleSheet(f"Panel {{ background: {theme.tint('trash', 0.16).name()}; }}" if on else "")
        self.setAttribute(Qt.WA_StyledBackground, True)


class CompareDialog(QDialog):
    """`view` is the ExactDupesView whose groups and selection are shown and edited."""

    def __init__(self, view, index: int = 0, parent=None):
        super().__init__(parent or view)
        self.setWindowTitle("Compare")
        self.resize(1400, 860)
        self.dview = view
        self.index = index
        self.panels: list[Panel] = []

        self.title = QLabel()
        self.title.setStyleSheet("font-weight: bold")
        fit = QPushButton("Fit")
        fit.clicked.connect(lambda: self._sync_all(1.0, 0.5, 0.5))
        actual = QPushButton("100%")
        actual.setToolTip("Actual pixels of the largest photo")
        actual.clicked.connect(self._actual)
        self.prev_btn = QPushButton("‹ Previous")
        self.prev_btn.clicked.connect(lambda: self.show_group(self.index - 1))
        self.next_btn = QPushButton("Next ›")
        self.next_btn.clicked.connect(lambda: self.show_group(self.index + 1))
        done = QPushButton("Done")
        done.setDefault(True)
        done.clicked.connect(self.accept)
        top = QHBoxLayout()
        top.addWidget(self.title, 1)
        top.addWidget(QLabel("Mouse wheel zooms, drag moves: all photos follow."))
        top.addWidget(fit)
        top.addWidget(actual)
        self.row = QHBoxLayout()
        holder = QWidget()
        holder.setLayout(self.row)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # many photos scroll sideways only
        self.scroll.setWidget(holder)
        self.notice = QLabel()
        theme.set_role(self.notice, "review")
        bottom = QHBoxLayout()
        bottom.addWidget(self.notice, 1)
        bottom.addWidget(self.prev_btn)
        bottom.addWidget(self.next_btn)
        bottom.addWidget(done)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.scroll, 1)
        lay.addLayout(bottom)
        self.show_group(index)

    @property
    def groups(self) -> list[DupGroup]:
        return self.dview.result.groups if self.dview.result else []

    def show_group(self, index: int) -> None:
        if not self.groups:
            return
        self.index = max(0, min(index, len(self.groups) - 1))
        g = self.groups[self.index]
        for p in self.panels:
            self.row.removeWidget(p)
            p.deleteLater()
        self.panels = []
        r = self.dview.result
        for f in g.files:
            p = Panel(f, self.dview.drive_names.get(f.entry.drive_uuid, f.entry.drive_uuid), r.is_stale(f))
            p.view.moved.connect(self._moved)
            p.toggled.connect(self._toggled)
            p.keep_only.connect(self._keep_only)
            p.setMinimumWidth(320)
            self.row.addWidget(p, 1)
            self.panels.append(p)
        self._badges()
        kind = {"exact": "identical copies", "similar": f"similar {similar_videos.noun(g)}"}.get(g.kind, "versions")
        self.title.setText(f"Group {self.index + 1} of {len(self.groups)} · {len(g.files)} {kind}"
                           + (f" · ⚠ {g.note}" if g.note else ""))
        self.prev_btn.setEnabled(self.index > 0)
        self.next_btn.setEnabled(self.index < len(self.groups) - 1)
        self.notice.setText("")
        self._refresh_ticks()
        self._sync_all(1.0, 0.5, 0.5)

    def _badges(self) -> None:
        sharp = [p for p in self.panels if p.sharp is not None]
        best_sharp = max(sharp, key=lambda p: p.sharp) if len(sharp) > 1 else None
        sized = [p for p in self.panels if p.real.isValid()]
        best_px = max(sized, key=lambda p: p.real.width() * p.real.height()) if len(sized) > 1 else None
        if best_px and all(p.real == best_px.real for p in sized):
            best_px = None
        if best_sharp and best_sharp.sharp <= 1.05 * min(p.sharp for p in sharp):
            best_sharp = None   # all about the same: no badge
        for p in self.panels:
            marks = (["Sharpest"] if p is best_sharp else []) + (["Most pixels"] if p is best_px else [])
            p.badges.setText(" · ".join(marks))

    def _refresh_ticks(self) -> None:
        for p in self.panels:
            p.set_trash(p.file.path in self.dview.selected)

    # zoom / pan -------------------------------------------------------------

    def _moved(self, source: SyncView, zoom: float, fx: float, fy: float) -> None:
        for p in self.panels:
            if p.view is not source:
                p.view.apply(zoom, fx, fy)

    def _sync_all(self, zoom: float, fx: float, fy: float) -> None:
        for p in self.panels:
            p.view.apply(zoom, fx, fy)

    def _actual(self) -> None:
        shown = [p for p in self.panels if p.view.has_image()]
        if not shown:
            return
        big = max(shown, key=lambda p: p.view.scene().sceneRect().width())
        z = max(1.0, 1.0 / big.view.fit_scale())
        self._sync_all(z, big.view.fx, big.view.fy)

    # ticks --------------------------------------------------------------------

    def _toggled(self, f: DupFile, trash: bool) -> None:
        g = self.groups[self.index]
        if trash:
            if not can_select(g, self.dview.selected, f.path, self.dview.result.stale_drives):
                self.notice.setText("At least one photo in each group must stay (on a connected drive).")
                self._refresh_ticks()
                return
            self.dview.selected.add(f.path)
        else:
            self.dview.selected.discard(f.path)
        self.notice.setText("")
        self._refresh_ticks()

    def _keep_only(self, keep: DupFile) -> None:
        g = self.groups[self.index]
        others = {f.path for f in g.files if f is not keep and not self.dview.result.is_stale(f)}
        group_paths = {f.path for f in g.files}
        trial = (self.dview.selected - group_paths) | others
        for p in sorted(others):
            if not can_select(g, trial - {p}, p, self.dview.result.stale_drives):
                self.notice.setText("At least one photo in each group must stay (on a connected drive).")
                return
        self.dview.selected = trial
        self.notice.setText("")
        self._refresh_ticks()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Right, Qt.Key_PageDown) and self.next_btn.isEnabled():
            self.show_group(self.index + 1)
        elif event.key() in (Qt.Key_Left, Qt.Key_PageUp) and self.prev_btn.isEnabled():
            self.show_group(self.index - 1)
        else:
            super().keyPressEvent(event)
