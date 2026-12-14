"""Movies & TV review: Matches (one row per title), Before & after trees, and the shared Apply button."""

import pytest
from conftest import make_drive, write
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox
from test_renamer_ui import Panel

from mediasweep.core.config import Config
from mediasweep.ui.renamer_matches import toggle_rect
from mediasweep.ui.renamer_view import RenamerView

pytestmark = pytest.mark.ui


@pytest.fixture
def view(qtbot, tmp_path):
    d = make_drive(tmp_path / "disk", "DISK-1", label="Media")
    for name in ("The.Matrix.1999.1080p.mkv", "Breaking.Bad.S01E01.mkv", "Some.Obscure.Film.mkv"):
        write(tmp_path / "disk" / "dl" / name, name)
    cfg = Config(tmdb_api_key="goodkey", library_roots={"DISK-1": "Library"})
    panel, root = Panel([d], [str(tmp_path / "disk" / "dl")]), tmp_path
    v = RenamerView(panel, cfg, open_settings=lambda: None)
    qtbot.addWidget(v)
    v.resize(1200, 800)
    v.show()
    v.find()
    qtbot.waitUntil(lambda: v.preview.model is not None, timeout=10000)
    v.root = root
    return v


def titles(v):
    return {t.name: t for t in v.matches.titles.titles}


def test_matches_list_one_row_per_title(view):
    v = view
    assert v.views.currentWidget() is v.matches
    ts = titles(v)
    assert "The Matrix (1999)" in ts and any(n.startswith("Breaking Bad") for n in ts)
    m = v.matches.titles
    matrix = ts["The Matrix (1999)"]
    assert m.state(matrix) == "on" and m.confidence(matrix)[1] == "keep"
    unsure = next(t for t in ts.values() if m.state(t) == "off")
    assert m.confidence(unsure)[1] in ("review", "muted")             # never ticked unless sure
    assert "Movie" in m.kind_text(matrix)
    idx = m.index(m.titles.index(matrix))
    assert "will be renamed" in idx.data()                              # what a screen reader hears


def test_toggle_ticks_every_file_of_a_title(view, qtbot):
    v = view
    m = v.matches.titles
    row = next(i for i, t in enumerate(m.titles) if t.name == "The Matrix (1999)")
    rect = toggle_rect(v.matches.visualRect(m.index(row)))
    qtbot.mouseClick(v.matches.viewport(), Qt.LeftButton, pos=rect.center())
    plan = v.preview.model.plan
    assert all(not plan.moves[i].checked for i in m.titles[row].all_rows())
    assert m.state(m.titles[row]) == "off"
    v.matches.setFocus()
    v.matches.setCurrentIndex(m.index(row))
    qtbot.keyClick(v.matches, Qt.Key_Space)
    assert m.state(m.titles[row]) == "on"
    assert "ticked" in v.summary.text()


def test_enter_asks_to_change_the_match(view, qtbot):
    v = view
    asked = []
    v.matches.change_match.disconnect()
    v.matches.change_match.connect(asked.append)
    v.matches.setFocus()
    v.matches.setCurrentIndex(v.matches.titles.index(0))
    qtbot.keyClick(v.matches, Qt.Key_Return)
    assert asked == [v.matches.titles.titles[0].rows[0]]


def test_before_and_after_trees_follow_each_other(view):
    v = view
    v.show_view("tree")
    ba = v.before_after
    assert v.views.currentWidget() is ba
    plan = v.preview.model.plan
    row = next(i for i, mv in enumerate(plan.moves) if "Matrix" in mv.src)
    after = ba.after.files[row]
    path = []
    it = after
    while it is not None:
        path.insert(0, it.text(0))
        it = it.parent()
    assert path[-3:] == ["Movies", "The Matrix (1999)", "The Matrix (1999).mkv"]
    ba.before.setCurrentItem(ba.before.files[row])
    assert ba.after.currentItem() is after                             # picking one side finds the other
    unticked = [i for i, mv in enumerate(plan.moves) if not mv.checked]
    assert unticked and not any(i in ba.after.files for i in unticked)  # only what will move is shown


def test_apply_button_works_from_the_matches_view(view, qtbot, monkeypatch):
    v = view
    assert v.preview.apply_btn.isVisibleTo(v) and v.views.currentWidget() is v.matches
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    with qtbot.waitSignal(v.applied, timeout=10000):
        v.preview.apply_btn.click()
    assert (v.root / "disk" / "Library" / "Movies" / "The Matrix (1999)" / "The Matrix (1999).mkv").exists()
