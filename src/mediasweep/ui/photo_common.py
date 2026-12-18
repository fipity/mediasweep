"""Small pieces the Photos & Videos page shares: row thumbnails, a middle-eliding path label, and the
event wording (when, count_text, details)."""

from __future__ import annotations

import html
import os

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QFontMetrics, QImageReader, QPixmap
from PySide6.QtWidgets import QLabel, QSizePolicy

from ..core import phones
from ..core.plan import FileMove
from ..core.media import thumbs
from .thumb_loader import loader

_thumbs: dict[str, QPixmap | None] = {}
_QT_READABLE = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".tif", ".tiff", ".bmp"}


def thumbnail(m: FileMove) -> QPixmap | None:
    path = m.info.get("thumb")
    if not path:
        return None
    if phones.is_phone(m.src_drive):  # over USB: read in the background, cached on disk
        return loader().pixmap(path, QSize(72, 48))
    if os.path.splitext(path)[1].lower() not in _QT_READABLE:
        # videos, RAW, HEIC: made in the background; the row repaints when it's ready
        return loader().pixmap(path, QSize(72, 48)) if thumbs.needs_helper(path) else None
    if path not in _thumbs:
        r = QImageReader(path)
        r.setAutoTransform(True)
        size = r.size()
        if size.isValid() and size.height() > 0:
            r.setScaledSize(QSize(max(1, size.width() * 48 // size.height()), 48))
        img = r.read()
        _thumbs[path] = QPixmap.fromImage(img) if not img.isNull() else None
    return _thumbs[path]


class PathLabel(QLabel):
    """A bold folder path shortened in the middle to fit, or a coloured note."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.RichText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(80)
        self.path = ""

    def set_path(self, path: str) -> None:
        self.path = path
        self.setToolTip(path)
        self._elide()

    def set_rich(self, text: str) -> None:
        self.path = ""
        self.setToolTip("")
        self.setText(text)

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        if self.path:
            self._elide()

    def _elide(self) -> None:
        f = self.font()
        f.setBold(True)
        fm = QFontMetrics(f)
        self.setText(f"<b>{html.escape(fm.elidedText(self.path, Qt.ElideMiddle, max(60, self.width() - 2)))}</b>")


def when(start, end) -> str:
    """'Sat 5 Apr 2025', '12–13 Apr 2025 · 2 days', '30 Apr – 2 May 2025 · 3 days'."""
    days = (end.date() - start.date()).days + 1
    if days == 1:
        return f"{start:%a} {start.day} {start:%b %Y}"
    if (start.year, start.month) == (end.year, end.month):
        span = f"{start.day}–{end.day} {end:%b %Y}"
    elif start.year == end.year:
        span = f"{start.day} {start:%b} – {end.day} {end:%b %Y}"
    else:
        span = f"{start.day} {start:%b %Y} – {end.day} {end:%b %Y}"
    return f"{span} · {days} days"


def count_text(mains: list[FileMove]) -> str:
    from .icons import FILE_TYPES

    videos = sum(1 for m in mains if os.path.splitext(m.src)[1].lower() in FILE_TYPES["video"])
    photos = len(mains) - videos
    bits = [f"{photos:,} photo{'s' if photos != 1 else ''}"] if photos else []
    if videos:
        bits.append(f"{videos:,} video{'s' if videos != 1 else ''}")
    return " · ".join(bits) or "Nothing to sort"


def details(m: FileMove) -> str:
    return m.info.get("details", "")
