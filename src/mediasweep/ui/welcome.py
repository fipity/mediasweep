"""First start: what mediasweep promises (looking only reads, nothing changes without a preview and a yes, every
change can be undone) and where to begin. Shown once; Help › Keyboard shortcuts and the Home page cover the rest."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout

from . import theme, widgets
from .icons import icon

PROMISES = [
    ("eye", "Looking only reads", "Scans never change, move or write anything on your drives."),
    ("list-filter", "You see every change first",
     "Nothing is renamed, moved or trashed until you've seen the preview and said yes."),
    ("undo-2", "Everything can be undone",
     "Every change is written to History. Deleted files go to the drive's own Trash, never straight away."),
]
STARTS = [
    ("duplicates", "copy", "Find duplicates", "Exact copies, similar photos, the same movie twice"),
    ("movies", "clapperboard", "Rename movies & TV", "Plex/Jellyfin names from TMDB (needs a free key)"),
    ("photos", "images", "Sort photos & videos", "Into dated folders named after where they were taken"),
]


class _Start(QPushButton):
    def __init__(self, icon_name: str, title: str, text: str):
        super().__init__()
        self.setAccessibleName(f"{title}: {text}")
        self.setFixedHeight(132)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)   # three equal tiles
        self.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(theme.SPACE["l"], theme.SPACE["l"], theme.SPACE["l"], theme.SPACE["l"])
        lay.setSpacing(4)
        lay.addWidget(widgets.IconLabel(icon_name, "accent", 26))
        lay.addWidget(widgets.label(title, "heading"))
        lay.addWidget(widgets.label(text, "muted", wrap=True), 1)
        for w in self.findChildren(QLabel):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)

    def sizeHint(self) -> QSize:   # QPushButton's own hint ignores the layout inside it
        return QSize(200, 132)

    def minimumSizeHint(self) -> QSize:
        return QSize(160, 132)


class WelcomeDialog(QDialog):
    start = Signal(str)   # page key, or "" to just look around

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Welcome to mediasweep")
        self.setMinimumWidth(720)
        head = QHBoxLayout()
        logo = QLabel()
        pm: QPixmap = icon("sparkles", "accent").pixmap(36, 36)
        logo.setPixmap(pm)
        head.addWidget(logo, 0, Qt.AlignTop)
        title = QVBoxLayout()
        title.setSpacing(2)
        title.addWidget(widgets.label("Welcome to mediasweep", "title"))
        title.addWidget(widgets.label("Tidy your drives: duplicates, movie names and photo folders.", "muted"))
        head.addLayout(title, 1)

        promises = QVBoxLayout()
        promises.setSpacing(theme.SPACE["m"])
        for icon_name, t, text in PROMISES:
            row = QHBoxLayout()
            row.setSpacing(theme.SPACE["m"])
            row.addWidget(widgets.IconLabel(icon_name, "keep", 22), 0, Qt.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(0)
            col.addWidget(widgets.label(t, "heading"))
            col.addWidget(widgets.label(text, "muted", wrap=True))
            row.addLayout(col, 1)
            promises.addLayout(row)
        card = widgets.Card()
        card.lay.addLayout(promises)

        starts = QHBoxLayout()
        starts.setSpacing(theme.SPACE["m"])
        self.buttons: dict[str, _Start] = {}
        for key, icon_name, t, text in STARTS:
            b = _Start(icon_name, t, text)
            b.clicked.connect(lambda _=False, k=key: self._go(k))
            starts.addWidget(b, 1)
            self.buttons[key] = b
        later = widgets.button("Just look around", "flat")
        later.clicked.connect(lambda: self._go(""))
        foot = QHBoxLayout()
        foot.addWidget(widgets.label("F1 lists the keyboard shortcuts. Space shows any file big.", "muted"), 1)
        foot.addWidget(later)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(theme.SPACE["xl"], theme.SPACE["xl"], theme.SPACE["xl"], theme.SPACE["l"])
        lay.setSpacing(theme.SPACE["l"])
        lay.addLayout(head)
        lay.addWidget(card)
        lay.addWidget(widgets.label("Where would you like to start?", "heading"))
        lay.addLayout(starts)
        lay.addLayout(foot)
        self.resize(760, lay.totalHeightForWidth(760))

    def _go(self, key: str) -> None:
        self.start.emit(key)
        self.accept()
