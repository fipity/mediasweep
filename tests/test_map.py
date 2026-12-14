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
