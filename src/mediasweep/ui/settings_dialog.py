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
from . import theme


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
        theme.set_role(how, "muted")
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
        self.table.setAccessibleName("Library folder per drive")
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
        tabs.addTab(self._photos_tab(), "Photos (home area)")
        from .area_names import AreaNamesEditor

        self.area_editor = AreaNamesEditor(self.config.area_names, self._places)
        tabs.addTab(self.area_editor, "Area names")
        tabs.addTab(self._subs_tab(), "Subtitles")
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        main = QVBoxLayout(self)
        main.addWidget(tabs)
        main.addWidget(buttons)

    def _photos_tab(self) -> QWidget:
        from PySide6.QtWidgets import QDoubleSpinBox, QListWidget, QListWidgetItem

        from ..core.photos.places import Places

        self.home = dict(self.config.home_area)
        w = QWidget()
        intro = QLabel("Your home area decides how trips are grouped. Away from home, photos taken at the same "
                       "place on consecutive days become one event (e.g. a weekend away). At home every day "
                       "stays separate. Without a home area, nothing is joined across days.<br>"
                       "This stays on this computer.")
        intro.setWordWrap(True)
        self.home_now = QLabel()
        self.home_search = QLineEdit()
        self.home_search.setPlaceholderText("Type your suburb or town, e.g. Lisbon")
        self.home_results = QListWidget()
        self.home_results.setAccessibleName("Places found")
        self.home_results.setMaximumHeight(140)
        self.home_coords = QLineEdit()
        self.home_coords.setPlaceholderText("or latitude, longitude, e.g. 38.72, -9.14")
        self.home_radius = QDoubleSpinBox()
        self.home_radius.setRange(1, 200)
        self.home_radius.setSuffix(" km")
        self.home_radius.setValue(float(self.home.get("radius_km", 10)))
        clear = QPushButton("Clear home area")
        places = Places()
        ready = places.ready

        def search() -> None:
            self.home_results.clear()
            for label, la, lo in places.search(self.home_search.text()) if self.home_search.text().strip() else []:
                it = QListWidgetItem(label)
                it.setData(Qt.UserRole, (label.split(",")[0], la, lo))
                self.home_results.addItem(it)

        def picked(it) -> None:
            name, la, lo = it.data(Qt.UserRole)
            self.home.update(name=name, lat=la, lon=lo)
            show()

        def coords() -> None:
            try:
                la, lo = (float(x) for x in self.home_coords.text().replace(" ", "").split(","))
            except ValueError:
                return
            if -90 <= la <= 90 and -180 <= lo <= 180:
                self.home.update(name=f"{la:.3f}, {lo:.3f}", lat=la, lon=lo)
                show()

        def show() -> None:
            self.home_now.setText(f"Home area: <b>{self.home['name']}</b>" if self.home.get("lat") is not None
                                  else "Home area: <b>not set</b>")

        def do_clear() -> None:
            self.home = {}
            show()

        self.home_search.textChanged.connect(search)
        self.home_search.setEnabled(ready)
        if not ready:
            self.home_search.setPlaceholderText("Download place names first (Photos & Videos tab), or enter coordinates")
        self.home_results.itemClicked.connect(picked)
        self.home_coords.editingFinished.connect(coords)
        clear.clicked.connect(do_clear)
        show()
        f = QFormLayout()
        f.addRow("Find:", self.home_search)
        f.addRow("", self.home_results)
        f.addRow("Coordinates:", self.home_coords)
        f.addRow("Radius:", self.home_radius)
        lay = QVBoxLayout(w)
        lay.addWidget(intro)
        lay.addWidget(self.home_now)
        lay.addLayout(f)
        lay.addWidget(clear)
        lay.addStretch(1)
        self._places = places
        return w

    def done(self, r) -> None:
        if getattr(self, "_places", None):
            self._places.close()
            self._places = None
        super().done(r)

    def _fill_table(self) -> None:
        self.table.setRowCount(len(self.drives))
        for row, d in enumerate(self.drives):
            rel = self.roots.get(d.uuid)
            shown = "— not set —" if rel is None else (os.path.join(d.mountpoint, rel) if rel else d.mountpoint)
            self.table.setItem(row, 0, QTableWidgetItem(d.display_name))
            self.table.setItem(row, 1, QTableWidgetItem(fs_label(d.fstype)))
            item = QTableWidgetItem(shown)
            if rel is None:
                item.setForeground(theme.brush("faint"))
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

    def _subs_tab(self) -> QWidget:
        c = self.config
        self.os_key = QLineEdit(c.opensubtitles_api_key)
        self.os_key.setEchoMode(QLineEdit.Password)
        self.os_key.setPlaceholderText("API key from opensubtitles.com/consumers")
        self.os_user = QLineEdit(c.opensubtitles_username)
        self.os_pass = QLineEdit(c.opensubtitles_password)
        self.os_pass.setEchoMode(QLineEdit.Password)
        self.os_pass.setPlaceholderText("stored in config.toml (readable only by you)")
        show = QCheckBox("Show")
        show.toggled.connect(lambda on: [w.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password)
                                         for w in (self.os_key, self.os_pass)])
        test = QPushButton("Test login")
        test.clicked.connect(self._test_opensubs)
        key_row = QHBoxLayout()
        key_row.addWidget(self.os_key, 1)
        key_row.addWidget(show)
        pass_row = QHBoxLayout()
        pass_row.addWidget(self.os_pass, 1)
        pass_row.addWidget(test)
        self.sub_langs = QLineEdit(", ".join(c.subtitle_languages))
        self.sub_langs.setToolTip("Two-letter codes, most wanted first, e.g. en, fr, pt-BR")
        self.sub_hi = QCheckBox("Prefer subtitles for the deaf and hard of hearing (SDH: [door slams])")
        self.sub_hi.setChecked(c.subtitle_hearing_impaired)
        how = QLabel("Add subtitles… (Movies & TV tab or Tools menu) downloads subtitles from OpenSubtitles.com "
                     "and embeds them into your videos. Create a free account at opensubtitles.com, then "
                     "add an API consumer at opensubtitles.com/consumers to get a key. Free accounts can "
                     "download about 20 subtitles a day. Subtitle files you already have are used without "
                     "downloading.")
        how.setWordWrap(True)
        theme.set_role(how, "muted")
        w = QWidget()
        f = QFormLayout(w)
        f.addRow("OpenSubtitles API key:", key_row)
        f.addRow("Username:", self.os_user)
        f.addRow("Password:", pass_row)
        f.addRow("", how)
        if not c.opensubtitles_api_key and c.opensubs_key():
            f.addRow("", QLabel("A key from OPENSUBTITLES_API_KEY / .env is being used for now."))
        f.addRow("Languages:", self.sub_langs)
        f.addRow("", self.sub_hi)
        return w

    def _sub_lang_list(self) -> list[str]:
        out = []
        for part in self.sub_langs.text().replace(";", ",").split(","):
            code = part.strip()
            if not code:
                continue
            code = code[:2].lower() + (("-" + code[3:].upper()) if len(code) > 3 and code[2] in "-_" else "")
            if code not in out:
                out.append(code)
        return out or ["en"]

    def _test_opensubs(self) -> None:
        from dataclasses import replace

        from ..core.media import opensubs

        trial = replace(self.config, opensubtitles_api_key=self.os_key.text().strip() or self.config.opensubs_key(),
                        opensubtitles_username=self.os_user.text().strip() or self.config.opensubs_user(),
                        opensubtitles_password=self.os_pass.text() or self.config.opensubs_password())
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            client = opensubs.client_for(trial)
            try:
                client._drop_token()
                client.login()
                info = client.user_info()
            finally:
                client.close()
        except opensubs.OpenSubsError as exc:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "OpenSubtitles", str(exc))
            return
        QGuiApplication.restoreOverrideCursor()
        QMessageBox.information(self, "OpenSubtitles", "Logged in. Downloads left today: "
                                f"{info.get('remaining_downloads', '?')} of {info.get('allowed_downloads', '?')}.")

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
        if self.home.get("lat") is not None:
            self.home["radius_km"] = self.home_radius.value()
        self.config.home_area = self.home
        self.config.area_names = self.area_editor.areas
        self.config.opensubtitles_api_key = self.os_key.text().strip()
        self.config.opensubtitles_username = self.os_user.text().strip()
        self.config.opensubtitles_password = self.os_pass.text()
        self.config.subtitle_languages = self._sub_lang_list()
        self.config.subtitle_hearing_impaired = self.sub_hi.isChecked()
        self.config.save()
        self.accept()
