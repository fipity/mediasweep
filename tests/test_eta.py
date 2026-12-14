"""Time-left estimates: the estimator itself, the totals the duplicate search reports, and the scan bar."""

import datetime as dt

from conftest import make_drive, write

from mediasweep.core.dupes.exact import find_exact_duplicates
from mediasweep.core.eta import Eta, describe
from mediasweep.core.scanner import scan

NOON = dt.datetime(2026, 12, 14, 12, 0, 0)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make():
    c = Clock()
    return c, Eta(clock=c, now=lambda: NOON)


def test_steady_rate_gives_the_right_time_and_clock_time():
    c, eta = make()
    assert eta.update("Copying", 0, 1000) is None
    for step in range(1, 6):        # 10 units a second
        c.t += 1
        left = eta.update("Copying", step * 10, 1000)
    assert left == 95.0
    assert eta.text("Copying", 50, 1000) == "about 2 min left · done around 12:02"


def test_nothing_shown_too_early():
    c, eta = make()
    eta.update("x", 0, 100)
    c.t += 1
    assert eta.update("x", 50, 100) is None          # only 1 s in
    c, eta = make()
    eta.update("x", 0, 100_000)
    c.t += 10
    assert eta.update("x", 500, 100_000) is None     # under 1 %


def test_speed_change_is_followed_but_smoothed():
    c, eta = make()
    eta.update("x", 0, 10_000)
    for i in range(1, 31):         # 10/s for 30 s
        c.t += 1
        eta.update("x", i * 10, 10_000)
    slow = eta.update("x", 300, 10_000)
    done = 300
    for _ in range(30):            # then 100/s (e.g. cached files)
        c.t += 1
        done += 100
        fast = eta.update("x", done, 10_000)
    assert slow > 900 and fast < 120                  # caught up with the new speed within the window


def test_new_phase_or_going_backwards_restarts():
    c, eta = make()
    for i in range(6):
        c.t += 1
        eta.update("Quick check", i * 10, 100)
    assert eta.update("Comparing contents", 0, 10**9) is None
    assert eta.phase == "Comparing contents"
    for i in range(6):
        c.t += 1
        eta.update("Comparing contents", i * 10**7, 10**9)
    eta.update("Comparing contents", 0, 10**9)
    assert eta.started == c.t


def test_pause_keeps_paused_time_out():
    c, eta = make()
    for i in range(6):
        c.t += 1
        eta.update("x", i * 10, 1000)
    eta.pause()
    c.t += 600                                       # ten minutes paused
    eta.resume()
    eta.update("x", 50, 1000)
    c.t += 1
    assert eta.update("x", 60, 1000) < 120           # still ~10/s, not "it took 10 minutes"


def test_describe():
    assert describe(None, NOON) == ""
    assert describe(30, NOON) == "less than a minute left"
    assert describe(3600 + 23 * 60, NOON) == "about 1 h 25 min left · done around 13:23"
    assert describe(13 * 3600, NOON) == "about 13 h left · done around Tue 01:00"


def test_duplicate_search_reports_quick_then_bytes(tmp_path):
    root = tmp_path / "d"
    d = make_drive(root, "D-1")
    big = b"x" * 300_000
    for name in ("a", "b", "c"):
        write(root / f"{name}.bin", big)
    write(root / "other.bin", b"y" * 300_000)      # same size, different content: quick check only
    seen = []
    find_exact_duplicates(scan([str(root)], [d], []).entries, [d],
                          progress=lambda p: seen.append((p.phase, p.done, p.total)))
    quick = [s for s in seen if s[0] == "Quick check"]
    full = [s for s in seen if s[0] == "Comparing contents"]
    assert quick and all(t == 4 for _, _, t in quick)
    assert full and all(t == 3 * 300_000 for _, _, t in full)
    assert max(dn for _, dn, _ in full) <= 3 * 300_000
    assert [dn for _, dn, _ in full] == sorted(dn for _, dn, _ in full)   # only goes forward


def test_scan_bar_shows_time_left(qtbot, monkeypatch):
    from mediasweep.ui import main_window as mw

    c = Clock()
    monkeypatch.setattr(mw, "Eta", lambda: Eta(clock=c, now=lambda: NOON))
    w = mw.MainWindow()
    qtbot.addWidget(w)
    w._set_scanning(True)
    w._on_progress("Scanning", 5000, 10**9, "/x/y.jpg", 0, 0)
    assert w.bar.maximum() == 0 and "left" not in w.status.text()
    gb = 10**9
    for i in range(6):                                   # 1 GB a second, 300 GB to read
        c.t += 1
        w._on_progress("Comparing contents", 10, 0, "/x/movie.mkv", i * gb, 300 * gb)
    text = w.status.text()
    assert text.startswith("Comparing contents: 5.0 GB of 300.0 GB read · about 5 min left · done around 12:05")
    assert w.bar.maximum() == 1000 and w.bar.value() == 16
    from mediasweep.core.scanner import ScanControl

    w.control = ScanControl()
    w.toggle_pause()
    assert text.split(" · about")[0] in w.status.text() and "paused" in w.status.text()
    assert "left" not in w.status.text()
