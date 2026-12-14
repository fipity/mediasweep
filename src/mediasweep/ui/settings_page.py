"""Settings as a page: Appearance (applied at once) above the existing settings tabs (Save / Revert)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QDialogButtonBox, QFormLayout, QHBoxLayout, QVBoxLayout, QWidget

from ..core.config import Config
from . import theme
from .widgets import Card, PageHeader, button, label

THEMES = [("system", "Same as Ubuntu"), ("light", "Light"), ("dark", "Dark")]


class SettingsPage(QWidget):
    saved = Signal()

    def __init__(self, config: Config, drives_fn, about, parent=None):
        super().__init__(parent)
        self.config = config
        self.drives_fn = drives_fn
        self.dialog = None

        header = PageHeader("Settings", "Libraries, keys, languages, your home area and how mediasweep looks.")
        about_btn = button("About mediasweep", "flat", "info")
        about_btn.clicked.connect(about)
        header.actions.addWidget(about_btn)

        look = Card()
        look.lay.addWidget(label("Appearance", "heading"))
        self.theme = QComboBox()
        self.theme.setAccessibleName("Theme")
        self.theme.setMaximumWidth(260)
        for key, text in THEMES:
            self.theme.addItem(text, key)
        self.theme.setCurrentIndex(max(0, [k for k, _ in THEMES].index(config.ui_theme)
                                       if config.ui_theme in dict(THEMES) else 0))
        self.theme.currentIndexChanged.connect(self._theme_changed)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft)
        form.addRow("Theme:", self.theme)
        form.addRow("", label("“Same as Ubuntu” follows Settings › Appearance and switches with it. "
                              "Applied straight away.", "small", wrap=True))
        look.lay.addLayout(form)

        self.holder = QVBoxLayout()
        self.holder.setContentsMargins(0, 0, 0, 0)
        self.note = label("", "keep")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(theme.SPACE["xxl"], theme.SPACE["xl"], theme.SPACE["xl"], theme.SPACE["l"])
        lay.setSpacing(theme.SPACE["l"])
        lay.addWidget(header)
        lay.addWidget(look)
        lay.addLayout(self.holder, 1)
        row = QHBoxLayout()
        row.addWidget(self.note, 1)
        lay.addLayout(row)

    def _theme_changed(self) -> None:
        self.config.ui_theme = self.theme.currentData()
        self.config.save()
        theme.manager().set_mode(self.config.ui_theme)

    def load(self) -> None:
        """(Re)build the settings tabs from the saved config, e.g. when the page is shown."""
        from .settings_dialog import SettingsDialog

        if self.dialog is not None:
            if getattr(self.dialog, "_places", None):  # the place search database it opened
                self.dialog._places.close()
                self.dialog._places = None
            self.dialog.setParent(None)
            self.dialog.deleteLater()
        d = SettingsDialog(self.config, self.drives_fn(), self)
        d.setWindowFlags(Qt.Widget)
        bb = d.findChild(QDialogButtonBox)
        if bb is not None:
            bb.button(QDialogButtonBox.Cancel).setText("Revert")
            theme.set_kind(bb.button(QDialogButtonBox.Save), "primary")
        d.finished.connect(self._finished)
        self.dialog = d
        self.holder.addWidget(d)
        d.show()

    def _finished(self, result: int) -> None:
        if result:
            self.note.setText("Saved.")
            self.saved.emit()
        else:
            self.note.setText("Changes undone.")
        self.load()
