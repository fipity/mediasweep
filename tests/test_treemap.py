"""Space: the block map (squarified treemap) widget."""

import pytest
from PySide6.QtCore import Qt

from mediasweep.ui.fmt import human_size
from mediasweep.ui.treemap import MapItem, TreeMap, dominant_kind, squarify


def overlap(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return max(0, min(ax + aw, bx + bw) - max(ax, bx)) * max(0, min(ay + ah, by + bh) - max(ay, by))


def test_squarify_fills_and_keeps_proportions():
    sizes = [6, 6, 4, 3, 2, 2, 1]
    rects = squarify(sizes, 0, 0, 600, 400)
    assert len(rects) == len(sizes)
    for x, y, w, h in rects:
        assert x >= -1e-6 and y >= -1e-6 and x + w <= 600 + 1e-6 and y + h <= 400 + 1e-6
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            assert overlap(rects[i], rects[j]) < 1e-6
    areas = [w * h for _x, _y, w, h in rects]
    assert abs(sum(areas) - 240000) <= 1
    for s, a in zip(sizes, areas):
        assert a == pytest.approx(240000 * s / sum(sizes), rel=0.01)
    ratios = [max(w / h, h / w) for _x, _y, w, h in rects]
    assert max(ratios) < 3            # squarified: no long slivers for sizes like these


def test_squarify_zero_and_single():
    assert squarify([], 0, 0, 10, 10) == []
    assert squarify([5], 2, 3, 10, 20) == [(2, 3, 10, 20)]
    rects = squarify([5, 0, 5], 0, 0, 10, 10)
    assert rects[1][2] * rects[1][3] == 0
    assert sum(w * h for _x, _y, w, h in rects) == pytest.approx(100)


def items(n, kind="Videos"):
    return [MapItem(f"k{i}", f"Item {i}", 1000 * (n - i), kind) for i in range(n)]


def test_merges_small_into_smaller_block(qtbot):
    tm = TreeMap()
    qtbot.addWidget(tm)
    tm.set_items(items(30))
    assert len(tm.blocks) == 25
    last = tm.blocks[-1]
    assert (last.kind, last.label, last.key, last.size) == ("smaller", "6 smaller", "", sum(1000 * k for k in range(1, 7)))
    tm.set_items(items(24))
    assert len(tm.blocks) == 24 and all(b.kind == "Videos" for b in tm.blocks)


def test_keyboard_and_signals(qtbot):
    tm = TreeMap()
    qtbot.addWidget(tm)
    tm.resize(600, 400)
    tm.set_items(items(30))
    tm.show()
    tm.setFocus()
    changed, opened, toggled = [], [], []
    tm.current_changed.connect(changed.append)
    tm.opened.connect(opened.append)
    tm.toggled.connect(toggled.append)
    assert tm.current == 0
    qtbot.keyClick(tm, Qt.Key_Right)
    assert tm.current == 1 and changed == ["k1"]
    qtbot.keyClick(tm, Qt.Key_Return)
    qtbot.keyClick(tm, Qt.Key_Space)
    assert opened == ["k1"] and toggled == ["k1"]
    qtbot.keyClick(tm, Qt.Key_End)
    qtbot.keyClick(tm, Qt.Key_Return)
    qtbot.keyClick(tm, Qt.Key_Space)
    assert opened == ["k1"] and toggled == ["k1"]            # the "N smaller" block does neither
    tm.set_items([MapItem("f", "file.iso", 10, "Other", can_open=False)])
    qtbot.keyClick(tm, Qt.Key_Return)
    assert opened == ["k1"]


def test_ticked_and_accessible_names(qtbot):
    tm = TreeMap()
    qtbot.addWidget(tm)
    tm.set_items([MapItem("v", "Videos", 402 * 10**9, "Videos"), MapItem("o", "Old", 4 * 10**9, "mixed")])
    assert tm.accessible_text(0) == f"Videos, {human_size(402 * 10**9)}, mostly videos"
    tm.set_ticked("o", True)
    assert tm.accessible_text(1) == f"Old, {human_size(4 * 10**9)}, mixed, ticked for the Trash"
    assert tm.accessibleDescription() == tm.accessible_text(0)
    tm.resize(300, 200)
    tm.grab()                                                  # paints without errors


def test_dominant_kind():
    assert dominant_kind({"Videos": 6, "Photos": 4}) == "Videos"
    assert dominant_kind({"Videos": 5, "Photos": 5}) == "mixed"
    assert dominant_kind({}) == "mixed"
