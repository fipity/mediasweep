"""Every control a keyboard or screen-reader user can reach says what it is, on every page and step."""

import pytest
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QAbstractScrollArea, QCheckBox, QComboBox, QDoubleSpinBox, QHeaderView, QLabel,
    QLineEdit, QScrollArea, QSlider, QSpinBox,
)

from mediasweep.ui.main_window import MainWindow
from mediasweep.ui.wizard import DONE, REVIEW

pytestmark = pytest.mark.ui
KINDS = (QAbstractButton, QLineEdit, QComboBox, QSlider, QSpinBox, QDoubleSpinBox, QAbstractScrollArea)


def unnamed(root) -> list[str]:
    buddies = {lab.buddy() for lab in root.findChildren(QLabel) if lab.buddy() is not None}
    out = []
    for x in root.findChildren(QAbstractScrollArea) + [w for k in KINDS[:-1] for w in root.findChildren(k)]:
        if isinstance(x, (QHeaderView, QScrollArea)) or x.objectName().startswith("qt_"):
            continue                                    # Qt's own parts (headers, corner buttons, spin box edits)
        if type(x.parent()).__name__ in ("QLineEdit", "QFrame") and not isinstance(x, QComboBox):
            continue                                    # clear buttons, combo popups
        if x.accessibleName() or x in buddies:
            continue
        if isinstance(x, QAbstractButton) and x.text().strip() and not isinstance(x, QCheckBox) or \
                isinstance(x, QCheckBox) and x.text():
            continue
        if isinstance(x, QLineEdit) and x.placeholderText():
            continue
        out.append(f"{type(x).__name__} in {type(x.parent()).__name__}")
    return out


def test_every_control_has_a_name(qtbot):
    w = MainWindow()
    qtbot.addWidget(w)
    w.resize(1300, 850)
    w.show()
    missing = set()
    for key in w.pages:
        w.show_page(key, animate=False)
        missing |= {f"{key}: {m}" for m in unnamed(w.pages[key])}
    for wiz in (w.dup_wizard, w.movie_wizard, w.photo_wizard, w.files_wizard):
        wiz.has_results = True
        for step in (REVIEW, DONE):
            wiz.go(step, animate=False)
            missing |= {f"wizard: {m}" for m in unnamed(wiz)}
    missing |= {f"sidebar: {m}" for m in unnamed(w.sidebar)}
    assert not missing, sorted(missing)


def test_lists_are_reachable_with_the_keyboard(qtbot):
    w = MainWindow()
    qtbot.addWidget(w)
    w.show()
    for key in ("duplicates", "movies", "photos", "history"):   # Files starts with folder pickers, not a list
        w.show_page(key, animate=False)
        views = [v for v in w.pages[key].findChildren(QAbstractItemView)
                 if v.isVisibleTo(w.pages[key]) and not isinstance(v, QHeaderView)]
        assert views, key
        assert all(v.focusPolicy() & 0x1 for v in views), key   # Tab reaches every visible list


def test_home_paths_are_shortened(monkeypatch, tmp_path):
    from mediasweep.ui.fmt import short_home
    with monkeypatch.context() as m:
        m.setenv("HOME", str(tmp_path / "me"))
        assert short_home(str(tmp_path / "me" / "Pictures" / "a.jpg")) == "~/Pictures/a.jpg"
        assert short_home(str(tmp_path / "meat" / "a.jpg")) == str(tmp_path / "meat" / "a.jpg")


def test_done_buttons_wrap_and_keep_ampersands(qtbot):
    from PySide6.QtWidgets import QWidget

    from mediasweep.ui.wizard import DonePanel
    panel = DonePanel()
    qtbot.addWidget(panel)
    acts = [(t, "primary" if i == 4 else "", "", lambda: None)
            for i, t in enumerate(["Undo", "Open Trash", "See in History", "Review the rest", "Next: Movies & TV"])]
    panel.show_result("Moved", "", acts)
    rows = [panel.buttons_row.itemAt(i).widget() for i in range(panel.buttons_row.count())]
    assert len(rows) == 2 and all(isinstance(r, QWidget) for r in rows)
    assert panel.buttons["Next: Movies & TV"].text() == "Next: Movies && TV"
    assert panel.buttons["Next: Movies & TV"].isDefault()
