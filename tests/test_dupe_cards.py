"""Duplicate groups as cards: Keep/Trash badges, keyboard, filter, and the same guard as the list."""

import pytest
from PySide6.QtCore import QPoint, Qt
from test_ui import dup_result, file_items

from mediasweep.ui.dupes_view import ExactDupesView

pytestmark = pytest.mark.ui


@pytest.fixture
def view(qtbot, tmp_path):
    drives, result = dup_result(tmp_path)
    v = ExactDupesView()
    qtbot.addWidget(v)
    v.resize(1100, 700)
    v.show()
    v.set_drives(drives)
    v.set_result(result)
    return v


def badge_point(v, i, j):
    return v.cards._badge_rect(v.cards._row_rect(i, j)).center().toPoint()


def test_cards_are_the_default_view_and_badges_toggle(view, qtbot):
    v = view
    assert v.mode() == "cards" and len(v.cards.groups) == 1
    f0 = v.cards.file(0, 0).path
    qtbot.mouseClick(v.cards.viewport(), Qt.LeftButton, pos=badge_point(v, 0, 0))
    assert v.selected == {f0}                              # Keep -> Trash
    assert file_items(v)[0].checkState(0) == Qt.Checked     # the list shows the same tick
    assert "1</b> file marked Trash" in v.ticked.text() and v.trash_btn.isEnabled()
    qtbot.mouseClick(v.cards.viewport(), Qt.LeftButton, pos=badge_point(v, 0, 0))
    assert v.selected == set()                              # and back to Keep


def test_last_copy_guard_holds_in_cards(view, qtbot):
    v = view
    for j in range(3):
        qtbot.mouseClick(v.cards.viewport(), Qt.LeftButton, pos=badge_point(v, 0, j))
    assert len(v.selected) == 2                             # the third copy stays
    assert "must stay" in v.notice.text()
    assert v.cards._state(v.cards.file(0, 2)) == "keep"


def test_keyboard_moves_and_marks(view, qtbot):
    v = view
    v.cards.setFocus()
    assert v.cards.current == (0, 0)
    qtbot.keyClick(v.cards, Qt.Key_Down)
    assert v.cards.current == (0, 1)
    qtbot.keyClick(v.cards, Qt.Key_Delete)
    assert v.selected == {v.cards.file(0, 1).path}
    assert ": trash." in v.cards.accessibleDescription()        # screen readers hear the new state
    qtbot.keyClick(v.cards, Qt.Key_K)
    assert v.selected == set()
    assert v.preview.path == v.cards.file(0, 1).path        # the preview follows the current file


def test_rule_filter_and_list_mode_share_state(view, qtbot):
    v = view
    v.apply_rule()
    assert len(v.selected) == 2
    v.set_mode("list")
    assert v.mode() == "list" and sum(it.checkState(0) == Qt.Checked for it in file_items(v)) == 2
    v.set_mode("cards")
    v.filter.setText("nothing-like-this")
    assert v.cards.groups == [] and v.tree.topLevelItem(0).isHidden()
    v.filter.setText("sub")
    assert len(v.cards.groups) == 1 and not v.tree.topLevelItem(0).isHidden()
    assert len(v.selected) == 2                              # filtering never changes what's marked


def test_click_outside_rows_does_nothing(view, qtbot):
    v = view
    qtbot.mouseClick(v.cards.viewport(), Qt.LeftButton, pos=QPoint(5, v.cards.viewport().height() - 5))
    assert v.selected == set()


def test_a_scan_with_nothing_found_clears_the_old_marks(view, qtbot):
    from dataclasses import replace

    v = view
    qtbot.mouseClick(v.cards.viewport(), Qt.LeftButton, pos=badge_point(v, 0, 0))
    v.cards.set_current(0, 0)
    assert "1</b> file marked" in v.ticked.text()
    seen = []
    v.selection_changed.connect(lambda n, b: seen.append((n, b)))
    old = v.result.groups
    v.set_result(replace(v.result, groups=[]))
    assert v.ticked.text() == "Nothing marked Trash yet" and seen[-1] == (0, 0)
    assert v.preview.path is None and not v.trash_btn.isEnabled()
    v.set_result(replace(v.result, groups=list(old)))
    assert v.preview.path == v.cards.current_file().path          # the new results' file, not a leftover
