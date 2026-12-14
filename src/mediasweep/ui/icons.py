"""Lucide icons (ISC, bundled in resources/icons), recoloured from the theme.

icon("trash-2", "trash") -> a QIcon drawn in the theme's "trash" colour at every size Qt asks
for (sharp on HiDPI). Cached per theme; widgets that keep an icon re-ask on theme.changed.
"""

from __future__ import annotations

import os
from functools import lru_cache
from importlib.resources import files

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QIcon, QIconEngine, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from . import theme

ICON_DIR = str(files("mediasweep") / "resources" / "icons")

FILE_TYPES = {  # extension -> icon
    "image": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp", ".dng", ".cr2",
              ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2", ".svg"},
    "video": {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".wmv", ".mpg", ".mpeg", ".mts", ".m2ts", ".ts", ".3gp",
              ".webm", ".flv"},
    "audio": {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma"},
    "text": {".txt", ".md", ".pdf", ".doc", ".docx", ".odt", ".rtf", ".srt", ".ass", ".vtt", ".csv", ".xlsx",
             ".ods", ".pptx", ".odp", ".nfo"},
    "archive": {".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar", ".zst", ".iso"},
}


@lru_cache(maxsize=None)
def _svg(name: str) -> str:
    with open(os.path.join(ICON_DIR, f"{name}.svg"), encoding="utf-8") as fh:
        return fh.read()


class _Engine(QIconEngine):
    def __init__(self, name: str, colour: str, disabled: str):
        super().__init__()
        self.name, self.colour, self.disabled = name, colour, disabled

    def _renderer(self, colour: str) -> QSvgRenderer:
        return QSvgRenderer(QByteArray(_svg(self.name).replace("currentColor", colour).encode()))

    def paint(self, painter: QPainter, rect, mode, state) -> None:
        r = self._renderer(self.disabled if mode == QIcon.Disabled else self.colour)
        r.render(painter, QRectF(rect))

    def pixmap(self, size: QSize, mode, state) -> QPixmap:
        pm = QPixmap(size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        self.paint(p, pm.rect(), mode, state)
        p.end()
        return pm

    def scaledPixmap(self, size: QSize, mode, state, scale: float) -> QPixmap:
        pm = self.pixmap(QSize(round(size.width() * scale), round(size.height() * scale)), mode, state)
        pm.setDevicePixelRatio(scale)
        return pm

    def clone(self):
        return _Engine(self.name, self.colour, self.disabled)


_cache: dict[tuple[str, str, bool], QIcon] = {}


def icon(name: str, colour: str = "text") -> QIcon:
    """`colour` is a theme colour name (text, muted, accent, on_accent, keep, trash, review, info)."""
    c = theme.colours()
    hex_ = getattr(c, colour)
    key = (name, hex_, theme.manager().dark)
    if key not in _cache:
        _cache[key] = QIcon(_Engine(name, hex_, c.faint))
    return _cache[key]


def file_icon_name(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    for kind, exts in FILE_TYPES.items():
        if ext in exts:
            return {"image": "file-image", "video": "file-video", "audio": "file-audio", "text": "file-text",
                    "archive": "file-archive"}[kind]
    return "file"


def file_icon(path: str) -> QIcon:
    return icon(file_icon_name(path), "muted")


def drive_icon_name(drive) -> str:
    if getattr(drive, "fstype", "") in ("mtp", "ptp"):
        return "smartphone"
    if drive.removable:
        return "usb"
    return "hard-drive" if drive.mountpoint != "/" else "laptop"


def exists(name: str) -> bool:
    return os.path.exists(os.path.join(ICON_DIR, f"{name}.svg"))
