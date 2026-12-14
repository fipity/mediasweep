"""Settings > Area names: your own names for groups of places (e.g. Sintra + Colares + Azoia -> one park).

Works offline from the downloaded place names: you pick the places with the same search as the home area.
"""

from __future__ import annotations

import copy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QVBoxLayout, QWidget,
)
from . import theme


def describe(area: dict) -> str:
    names = [p["name"] for p in area.get("places", [])]
    return f"{area.get('name', '')}  ←  {', '.join(names) if names else 'no places yet'}"


class AreaDialog(QDialog):
    """Name an area and choose the places in it."""

    def __init__(self, places, area: dict | None = None, taken: set[str] = frozenset(), parent=None):
        super().__init__(parent)
        self.setWindowTitle("Area name")
        self.resize(520, 520)
        self.places, self.taken = places, {t.casefold() for t in taken}
        self.area = copy.deepcopy(area) if area else {"name": "", "places": []}
        self.name = QLineEdit(self.area["name"])
        self.name.setPlaceholderText("e.g. Lake District, or the island or park you visited")
        self.search = QLineEdit()
        self.search.setPlaceholderText("Type a suburb or town in this area" if places and places.ready
                                       else "Download place names first (Photos & Videos tab)")
        self.search.setEnabled(bool(places and places.ready))
        self.results = QListWidget()
        self.results.setAccessibleName("Places found")
        self.results.setMaximumHeight(140)
        self.members = QListWidget()
        self.members.setAccessibleName("Places in this area")
        remove = QPushButton("Remove place")
        self.problem = QLabel()
        theme.set_role(self.problem, "trash")
        hint = QLabel("Photos taken in any of these places get the area's name instead "
                      "(a renamed event keeps your own name).")
        hint.setWordWrap(True)
        theme.set_role(hint, "muted")

        self.search.textChanged.connect(self._search)
        self.results.itemClicked.connect(self._add)
        remove.clicked.connect(self._remove)
        self.name.textChanged.connect(self._check)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        f = QFormLayout()
        f.addRow("Name:", self.name)
        f.addRow("Add a place:", self.search)
        f.addRow("", self.results)
        f.addRow("Places in it:", self.members)
        lay = QVBoxLayout(self)
        lay.addLayout(f)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(remove)
        lay.addLayout(row)
        lay.addWidget(hint)
        lay.addWidget(self.problem)
        lay.addWidget(self.buttons)
        self._fill()

    def _search(self, text: str) -> None:
        self.results.clear()
        if not text.strip() or not self.places:
            return
        for label, la, lo in self.places.search(text):
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, {"name": label.split(",")[0], "label": label, "lat": la, "lon": lo})
            self.results.addItem(it)

    def _add(self, it: QListWidgetItem) -> None:
        p = it.data(Qt.UserRole)
        if not any(q["name"] == p["name"] and abs(q["lat"] - p["lat"]) < 1e-6 and abs(q["lon"] - p["lon"]) < 1e-6
                   for q in self.area["places"]):
            self.area["places"].append(p)
        self._fill()

    def _remove(self) -> None:
        row = self.members.currentRow()
        if row >= 0:
            del self.area["places"][row]
            self._fill()

    def _fill(self) -> None:
        self.members.clear()
        for p in self.area["places"]:
            self.members.addItem(p.get("label") or p["name"])
        self._check()

    def _check(self) -> None:
        name = self.name.text().strip()
        why = ""
        if not name:
            why = "Give the area a name."
        elif name.casefold() in self.taken:
            why = "There is already an area with this name."
        elif not self.area["places"]:
            why = "Add at least one place."
        self.problem.setText(why)
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(not why)

    def result_area(self) -> dict:
        return {"name": self.name.text().strip(), "places": self.area["places"]}


class AreaNamesEditor(QWidget):
    """The list of areas with Add / Edit / Remove. `areas` is the edited list (saved by the Settings dialog)."""

    def __init__(self, areas: list[dict], places, parent=None):
        super().__init__(parent)
        self.areas = copy.deepcopy(areas)
        self.places = places
        intro = QLabel("Events are named after the suburb or town where the photos were taken, e.g. <i>Sintra</i>. "
                       "To get the name of an island, park or region instead, make an area here and add the "
                       "places that belong to it.<br>This stays on this computer.")
        intro.setWordWrap(True)
        self.list = QListWidget()
        self.list.setAccessibleName("Area names")
        self.list.itemDoubleClicked.connect(lambda _: self.edit())
        add, edit, remove = QPushButton("Add…"), QPushButton("Edit…"), QPushButton("Remove")
        add.clicked.connect(self.add)
        edit.clicked.connect(self.edit)
        remove.clicked.connect(self.remove)
        row = QHBoxLayout()
        for b in (add, edit, remove):
            row.addWidget(b)
        row.addStretch(1)
        lay = QVBoxLayout(self)
        lay.addWidget(intro)
        lay.addWidget(self.list, 1)
        lay.addLayout(row)
        self._fill()

    def _fill(self) -> None:
        self.list.clear()
        for a in self.areas:
            self.list.addItem(describe(a))

    def _dialog(self, area: dict | None, skip: int | None) -> dict | None:
        taken = {a["name"] for i, a in enumerate(self.areas) if i != skip}
        dlg = AreaDialog(self.places, area, taken, self)
        return dlg.result_area() if dlg.exec() == QDialog.Accepted else None

    def add(self) -> None:
        area = self._dialog(None, None)
        if area:
            self.areas.append(area)
            self._fill()

    def edit(self) -> None:
        row = self.list.currentRow()
        if row < 0:
            return
        area = self._dialog(self.areas[row], row)
        if area:
            self.areas[row] = area
            self._fill()

    def remove(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            del self.areas[row]
            self._fill()
