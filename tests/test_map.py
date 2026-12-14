import re

import pytest
from PySide6.QtWidgets import QMessageBox

from mediasweep.core.config import Config
from mediasweep.ui import map_view
from mediasweep.ui.map_view import MapView, project

pytestmark = pytest.mark.ui


def test_projection():
    assert project(0, 0).x() == pytest.approx(128) and project(0, 0).y() == pytest.approx(128)
    assert project(85.0511, -180).y() == pytest.approx(0, abs=1e-3)
    assert map_view._lat_of(project(-41.0, 151.5).y()) == pytest.approx(-41.0)  # made-up spot


def test_offline_by_default_and_opt_in_needs_a_yes(qtbot, monkeypatch):
    cfg = Config()
    m = MapView(cfg)
    qtbot.addWidget(m)
    m.resize(600, 400)
    m.show()
    sent = []
    monkeypatch.setattr(m.net, "get", lambda req: sent.append(req.url().toString()) or pytest.fail("no network"))
    m.set_events([(0, "Fakeham", -41.0, 151.5, 12), (1, "Testville", -40.0, 150.0, 3)])
    assert not m.online.isChecked() and sent == [] and m._grid   # grid lines, no tiles
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.No)
    m.online.setChecked(True)
    assert not m.online.isChecked() and not cfg.map_tiles_online and sent == []


def test_tile_requests_carry_only_tile_numbers(qtbot, monkeypatch, tmp_path):
    cfg = Config()
    m = MapView(cfg)
    qtbot.addWidget(m)
    m.resize(600, 400)
    m.show()
    m.set_events([(0, "Fakeham", -41.0, 151.5, 12)])

    class Reply:
        def __init__(self):
            from PySide6.QtCore import QObject, Signal

            class S(QObject):
                finished = Signal()
            self._s = S()
            self.finished = self._s.finished

        def abort(self):
            pass

    sent = []
    monkeypatch.setattr(m.net, "get", lambda req: sent.append((req.url().toString(), bytes(req.headers().value("User-Agent"))))
                        or Reply())
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    m.online.setChecked(True)
    assert Config.load().map_tiles_online
    assert sent and len(sent) <= map_view.MAX_PARALLEL      # polite: two at a time
    for url, agent in sent:
        assert re.fullmatch(r"https://tile\.openstreetmap\.org/\d+/\d+/\d+\.png", url)  # z/x/y only
        assert b"mediasweep" in agent
    m.online.setChecked(False)
    assert not Config.load().map_tiles_online and m._pending == {}


def test_cluster_points_biggest_first():
    pts = [("a", 0, 0, 1), ("b", 3, 0, 10), ("c", 100, 0, 2), ("d", 104, 0, 1)]
    assert map_view.cluster_points(pts, 5) == [["b", "a"], ["c", "d"]]
    assert map_view.cluster_points(pts, 2) == [["b"], ["c"], ["a"], ["d"]]


# Three made-up events a few km apart and one far away (open sea, not a real place of anyone's).
CLOSE = [(0, "Fakeham", -41.000, 151.500, 6), (1, "Testville", -41.010, 151.540, 1),
         (2, "Mockford", -41.030, 151.470, 2), (3, "Faraway", -39.000, 155.000, 4)]


def make_map(qtbot, monkeypatch, events=CLOSE):
    monkeypatch.setattr(map_view, "ANIM_MS", 0)
    monkeypatch.setattr(map_view, "FIT_MS", 0)
    m = MapView(Config())
    qtbot.addWidget(m)
    m.resize(700, 450)
    m.show()
    qtbot.waitExposed(m)
    m.set_events(events)
    return m


def labels(m):
    return sorted((mk.label, mk.count, mk.show_label) for mk in m._markers)


def test_close_dots_merge_until_zoomed_in(qtbot, monkeypatch):
    m = make_map(qtbot, monkeypatch)
    assert labels(m) == [("Fakeham + 2 more", 3, True), ("Faraway", 1, True)]
    merged = next(mk for mk in m._markers if mk.count == 3)
    assert merged.data(0) == [0, 2, 1] and "Testville · 1 file" in merged.toolTip()
    m.view.glide(m._separating_scale([0, 1, 2]) * 1.05, m._events[0][1], ms=0)
    assert sorted(mk.count for mk in m._markers if mk.label in ("Fakeham", "Testville", "Mockford")) == [1, 1, 1]
    for a in m._markers:                                            # no two visible labels overlap
        for b in m._markers:
            if a is not b and a.show_label and b.show_label:
                ra = a.label_rect().translated(m.view.mapFromScene(a.pos()).toPointF())
                rb = b.label_rect().translated(m.view.mapFromScene(b.pos()).toPointF())
                assert not ra.intersects(rb)


def test_overlapping_labels_smaller_one_hidden(qtbot, monkeypatch):
    m = make_map(qtbot, monkeypatch, [(0, "Big place name", -41.0, 151.5, 9), (1, "Small", -41.0, 151.5, 1)])
    s = m.view.scale_now()
    # put the two 40 px apart on screen (not merged: > 30 px) with the big label running over the small one
    gap = 40 / s
    m._events[1] = ("Small", map_view.QPointF(m._events[0][1].x() + gap, m._events[0][1].y()), 1)
    m._layout(force=True)
    assert [mk.count for mk in m._markers] == [1, 1]
    assert {mk.label: mk.show_label for mk in m._markers} == {"Big place name": True, "Small": False}
    assert "Small · 1 file" in next(mk for mk in m._markers if mk.label == "Small").toolTip()


def test_clicking_a_merged_dot_zooms_in_or_lists_same_spot(qtbot, monkeypatch):
    m = make_map(qtbot, monkeypatch)
    before = m.view.scale_now()
    m._clicked([0, 2, 1])
    assert m.view.scale_now() >= m._separating_scale([0, 1, 2]) > before
    assert all(mk.count == 1 for mk in m._markers if mk.label != "Faraway")

    same = make_map(qtbot, monkeypatch, [(5, "Here", -41.0, 151.5, 2), (6, "Also here", -41.0, 151.5, 1)])
    shown, picked = [], []
    monkeypatch.setattr(map_view.QMenu, "popup", lambda self, pos: shown.append([a.text() for a in self.actions()]))
    same.event_clicked.connect(picked.append)
    same._clicked([5, 6])
    assert shown == [["Here · 2 files", "Also here · 1 file"]]


def test_smooth_zoom_keeps_the_point_under_the_mouse(qtbot, monkeypatch):
    m = make_map(qtbot, monkeypatch)
    monkeypatch.setattr(map_view, "ANIM_MS", 200)
    v = m.view
    s0 = v.scale_now()
    from PySide6.QtCore import QPoint

    at = QPoint(150, 120)
    spot = v.mapToScene(at)
    v.glide(s0 * 4, anchor=(spot, at), ms=200)
    assert v.anim.state() == map_view.QAbstractAnimation.Running
    v._step(0.5)                                                       # halfway: in between, point still there
    assert s0 < v.scale_now() < s0 * 4
    assert (v.mapFromScene(spot) - at).manhattanLength() <= 2
    qtbot.waitUntil(lambda: v.anim.state() != map_view.QAbstractAnimation.Running, timeout=2000)
    assert v.scale_now() == pytest.approx(s0 * 4)
    assert (v.mapFromScene(spot) - at).manhattanLength() <= 2


def test_wheel_notches_add_up(qtbot, monkeypatch):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent

    m = make_map(qtbot, monkeypatch)
    monkeypatch.setattr(map_view, "ANIM_MS", 300)
    v = m.view
    s0 = v.scale_now()

    def wheel(dy):
        e = QWheelEvent(QPointF(200, 150), QPointF(200, 150), QPoint(0, 0), QPoint(0, dy), Qt.NoButton,
                        Qt.NoModifier, Qt.ScrollUpdate, False)
        v.wheelEvent(e)

    wheel(120)
    wheel(120)                                         # second notch while the first is still gliding
    assert v.target_scale() == pytest.approx(s0 * map_view.WHEEL_STEP ** 2)
    wheel(-30)                                         # a touchpad's quarter notch
    assert v.target_scale() == pytest.approx(s0 * map_view.WHEEL_STEP ** 1.75)
    qtbot.waitUntil(lambda: v.anim.state() != map_view.QAbstractAnimation.Running, timeout=2000)
    assert v.scale_now() == pytest.approx(s0 * map_view.WHEEL_STEP ** 1.75)


def test_old_tiles_stay_until_new_level_is_in(qtbot, monkeypatch):
    from PySide6.QtGui import QPixmap

    m = make_map(qtbot, monkeypatch)
    pix = QPixmap(256, 256)
    m._wanted = {(3, 1, 1)}
    m._place((3, 1, 1), pix)
    m._wanted = {(4, 2, 2), (4, 3, 2)}
    m._place((4, 2, 2), pix)
    assert (3, 1, 1) in m._tiles                       # the new level isn't complete: keep the old one showing
    m._place((4, 3, 2), pix)
    assert set(m._tiles) == {(4, 2, 2), (4, 3, 2)}
