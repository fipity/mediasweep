"""Photos & Videos review: event cards, the photo grid and Before & after are views over the same plan."""

import pytest
from conftest import make_drive
from PySide6.QtCore import Qt
from test_photos_ui import Panel, _jpeg

from mediasweep.core.config import Config
from mediasweep.core.photos import metadata
from mediasweep.ui.photo_cards import ROLE_CARD, pill_rect
from mediasweep.ui.photo_common import when
from mediasweep.ui.photos_view import PhotosView

pytestmark = pytest.mark.ui


@pytest.fixture
def view(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(metadata, "exiftool_path", lambda: None)  # dates from file names only
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1", label="Photos")
    for n, c in (("IMG_20240105_101112.jpg", "red"), ("IMG_20240105_121112.jpg", "green"),
                 ("IMG_20240210_080000.jpg", "blue")):
        _jpeg(root / "Camera" / n, c)
    cfg = Config(photo_library_drive="DISK-1", photo_library_rel="Library", event_gap_hours=6)
    v = PhotosView(Panel([d], [str(root)]), cfg, open_settings=lambda: None)
    qtbot.addWidget(v)
    v.resize(1300, 800)
    v.show()
    v.find()
    qtbot.waitUntil(lambda: v.preview.model is not None, timeout=10000)
    v.root = root
    return v


def test_cards_show_the_events(view):
    v = view
    cards = v.event_cards
    assert cards.model().rowCount() == 1 + 2
    first = cards.model().index(1, 0)
    card = first.data(ROLE_CARD)
    assert card["when"] == "Fri 5 Jan 2024" and card["counts"] == "2 photos"
    assert ("2 guessed dates", "review") in card["flags"]
    assert cards.state(first) == "on"
    assert cards.model().index(0, 0).data(ROLE_CARD)["counts"] == "3 photos"


def test_pill_ticks_a_whole_event(view, qtbot):
    v = view
    cards = v.event_cards
    idx = cards.model().index(1, 0)
    qtbot.mouseClick(cards.viewport(), Qt.LeftButton, pos=pill_rect(cards.visualRect(idx)).center())
    plan = v.preview.model.plan
    g = idx.data(Qt.UserRole)
    assert all(not m.checked for m in plan.moves if m.group == g)
    assert all(m.checked for m in plan.moves if m.group != g)
    assert cards.state(idx) == "off" and "1</b> of 3" in v.summary.text().replace(" ticked", "")
    cards.setFocus()
    cards.setCurrentIndex(idx)
    qtbot.keyClick(cards, Qt.Key_Space)
    assert cards.state(idx) == "on"


def test_selecting_a_card_filters_the_grid(view):
    v = view
    v.event_cards.setCurrentIndex(v.event_cards.model().index(2, 0))   # the February event
    assert v.events.currentItem() is v.events.topLevelItem(2)          # same selection as the tree
    shown = [r for r in range(v.grid.model().rowCount()) if not v.grid.isRowHidden(r)]
    assert len(shown) == 1
    assert "20240210" in v.grid.move(v.grid.model().index(shown[0], 0)).src


def test_grid_badge_and_space_tick_one_photo(view, qtbot):
    v = view
    v.tabs.setCurrentWidget(v.grid)
    idx = v.grid.model().index(0, 0)
    m = v.grid.move(idx)
    assert m.checked
    qtbot.mouseClick(v.grid.viewport(), Qt.LeftButton, pos=v.grid._badge(idx).center())
    assert not m.checked
    v.grid.setFocus()
    v.grid.setCurrentIndex(idx)
    qtbot.keyClick(v.grid, Qt.Key_Return)
    assert m.checked


def test_before_and_after_follows_ticks(view):
    v = view
    v.tabs.setCurrentWidget(v.before_after)
    assert len(v.before_after.after.files) == 3
    v.event_cards.toggle(v.event_cards.model().index(2, 0))
    assert len(v.before_after.after.files) == 2
    assert v.preview.apply_btn.isVisibleTo(v)


def test_when_text():
    from datetime import datetime as dt
    assert when(dt(2025, 4, 12, 9), dt(2025, 4, 13, 18)) == "12–13 Apr 2025 · 2 days"
    assert when(dt(2025, 4, 30, 9), dt(2025, 5, 2, 18)) == "30 Apr – 2 May 2025 · 3 days"
    assert when(dt(2024, 12, 31), dt(2025, 1, 1)) == "31 Dec 2024 – 1 Jan 2025 · 2 days"
