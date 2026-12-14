"""Settings: TMDB key and language, library folder for each drive."""

from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..core.config import Config
from ..core.drives import Drive
from .fmt import fs_label


class SettingsDialog(QDialog):
    def __init__(self, config: Config, drives: list[Drive], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(820, 520)
        self.config = config
        self.drives = drives
        self.roots = dict(config.library_roots)

        # TMDB ---------------------------------------------------------------
        self.key = QLineEdit(config.tmdb_api_key)
        self.key.setEchoMode(QLineEdit.Password)
        self.key.setPlaceholderText("Paste your TMDB API key (v3) or read access token")
        show = QCheckBox("Show")
        show.toggled.connect(lambda on: self.key.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password))
        test = QPushButton("Test key")
        test.clicked.connect(self._test_key)
        key_row = QHBoxLayout()
        key_row.addWidget(self.key, 1)
        key_row.addWidget(show)
        key_row.addWidget(test)
        self.lang = QLineEdit(config.metadata_language)
        self.lang.setToolTip("TMDB language code for titles, e.g. en-AU, en-US, fr-FR")
        how = QLabel("Get a free key: create an account at themoviedb.org, then Settings → API → "
                     "request an API key. It's stored only in ~/.config/mediasweep/config.toml "
                     "(readable only by you).")
        how.setWordWrap(True)
        how.setStyleSheet("color: #555")
        env_note = QLabel()
        if not config.tmdb_api_key and config.tmdb_key():
            env_note.setText("A key from TMDB_API_KEY / .env is being used for now.")
        tmdb = QWidget()
        f = QFormLayout(tmdb)
        f.addRow("TMDB API key:", key_row)
        f.addRow("", how)
        f.addRow("", env_note)
        f.addRow("Title language:", self.lang)

        # Libraries ------------------------------------------------------------
        libs = QWidget()
        intro = QLabel("Choose a library folder on each drive. Movies and TV episodes found on a drive are "
                       "moved into that drive's library, so nothing is ever copied between drives.")
        intro.setWordWrap(True)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Drive", "Type", "Library folder", ""])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.movies = QLineEdit(config.movies_folder)
        self.tv = QLineEdit(config.tv_folder)
        names = QFormLayout()
        names.addRow("Movies go in:", self.movies)
        names.addRow("TV shows go in:", self.tv)
        lay = QVBoxLayout(libs)
        lay.addWidget(intro)
        lay.addWidget(self.table, 1)
        lay.addLayout(names)
        self._fill_table()

        tabs = QTabWidget()
        tabs.addTab(tmdb, "Movies && TV (TMDB)")
        tabs.addTab(libs, "Library folders")
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        main = QVBoxLayout(self)
        main.addWidget(tabs)
        main.addWidget(buttons)

    def _fill_table(self) -> None:
        self.table.setRowCount(len(self.drives))
        for row, d in enumerate(self.drives):
            rel = self.roots.get(d.uuid)
            shown = "— not set —" if rel is None else (os.path.join(d.mountpoint, rel) if rel else d.mountpoint)
            self.table.setItem(row, 0, QTableWidgetItem(d.display_name))
            self.table.setItem(row, 1, QTableWidgetItem(fs_label(d.fstype)))
            item = QTableWidgetItem(shown)
            if rel is None:
                item.setForeground(Qt.gray)
            self.table.setItem(row, 2, item)
            btns = QWidget()
            h = QHBoxLayout(btns)
            h.setContentsMargins(0, 0, 0, 0)
            choose = QPushButton("Choose…")
            choose.clicked.connect(lambda _=False, drv=d: self._choose(drv))
            clear = QPushButton("Clear")
            clear.clicked.connect(lambda _=False, drv=d: self._clear(drv))
            h.addWidget(choose)
            h.addWidget(clear)
            self.table.setCellWidget(row, 3, btns)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)

    def _choose(self, d: Drive) -> None:
        start = os.path.join(d.mountpoint, self.roots.get(d.uuid) or "")
        if d.mountpoint == "/" and not self.roots.get(d.uuid):
            start = os.path.expanduser("~")
        path = QFileDialog.getExistingDirectory(self, f"Library folder on {d.display_name}", start)
        if not path:
            return
        path = os.path.abspath(path)
        if not (path == d.mountpoint or path.startswith(d.mountpoint.rstrip("/") + "/")):
            QMessageBox.warning(self, "Different drive", f"Pick a folder on {d.display_name} ({d.mountpoint}).")
            return
        # A deeper mount inside this drive would be a different drive.
        if any(o.uuid != d.uuid and len(o.mountpoint) > len(d.mountpoint) and
               (path == o.mountpoint or path.startswith(o.mountpoint.rstrip("/") + "/")) for o in self.drives):
            QMessageBox.warning(self, "Different drive", "That folder is on another drive.")
            return
        rel = os.path.relpath(path, d.mountpoint)
        self.roots[d.uuid] = "" if rel == "." else rel
        self._fill_table()

    def _clear(self, d: Drive) -> None:
        self.roots.pop(d.uuid, None)
        self._fill_table()

    def _test_key(self) -> None:
        from dataclasses import replace

        from ..core.media import tmdb as tmdb_mod
        from ..core.media.tmdb import TMDBError

        trial = replace(self.config, tmdb_api_key=self.key.text().strip() or self.config.tmdb_key(),
                        metadata_language=self.lang.text().strip() or "en-AU")
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            t = tmdb_mod.client_for(trial)
            try:
                t.test_key()
            finally:
                t.close()
        except TMDBError as exc:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "TMDB", str(exc))
            return
        QGuiApplication.restoreOverrideCursor()
        QMessageBox.information(self, "TMDB", "The key works.")

    def _save(self) -> None:
        self.config.tmdb_api_key = self.key.text().strip()
        self.config.metadata_language = self.lang.text().strip() or "en-AU"
        self.config.library_roots = self.roots
        self.config.movies_folder = self.movies.text().strip().strip("/") or "Movies"
        self.config.tv_folder = self.tv.text().strip().strip("/") or "TV Shows"
        self.config.save()
        self.accept()
