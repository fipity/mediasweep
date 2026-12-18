"""Background thumbnails for videos, RAW and HEIC files (ffmpeg/exiftool run off the UI thread).

pixmap(path) answers at once: a cached QPixmap, or None while the thumbnail is being
made (ready(path) is emitted when it's done) or if it can't be made.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QPixmap

from ..core.media import thumbs
from ..core import applog


class _Signals(QObject):
    done = Signal(str, object)  # source path, thumbnail file or None


class _Job(QRunnable):
    def __init__(self, path: str, signals: _Signals):
        super().__init__()
        self.setAutoDelete(True)
        self.path, self.signals = path, signals

    def run(self) -> None:
        try:
            out = thumbs.make(self.path)
        except Exception as exc:  # a thumbnail must never take anything down
            out = None
            applog.warn("Couldn't make a thumbnail for %s", self.path, once=f"thumb:{type(exc).__name__}")
        try:
            self.signals.done.emit(self.path, out)
        except RuntimeError:  # the app closed while this thumbnail was being made
            pass


class ThumbLoader(QObject):
    ready = Signal(str)  # source path whose thumbnail is now available (or known to be impossible)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)  # ffmpeg is heavy; keep the machine responsive
        self.signals = _Signals()
        self.signals.done.connect(self._done)
        self._files: dict[str, str | None] = {}   # source -> thumbnail file (None = impossible)
        self._pix: dict[tuple[str, int], QPixmap | None] = {}
        self._pending: set[str] = set()

    def pending(self, path: str) -> bool:
        return path in self._pending

    def pixmap(self, path: str, size: QSize) -> QPixmap | None:
        if path not in self._files:
            c = thumbs.cached(path)
            if c is None:
                self._request(path)
                return None
            self._files[path] = c if _non_empty(c) else None
        f = self._files[path]
        if f is None:
            return None
        key = (path, size.width() * 100000 + size.height())
        if key not in self._pix:
            pix = QPixmap(f)
            self._pix[key] = pix.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation) if not pix.isNull() else None
        return self._pix[key]

    def _request(self, path: str) -> None:
        if path in self._pending:
            return
        self._pending.add(path)
        self.pool.start(_Job(path, self.signals))

    def _done(self, path: str, out) -> None:
        self._pending.discard(path)
        self._files[path] = out
        self.ready.emit(path)

    def shutdown(self) -> None:
        self.pool.clear()
        self.pool.waitForDone(3000)


def _non_empty(p: str) -> bool:
    import os

    try:
        return os.path.getsize(p) > 0
    except OSError:
        return False


_loader: ThumbLoader | None = None


def loader() -> ThumbLoader:
    global _loader
    if _loader is None:
        _loader = ThumbLoader()
    return _loader
