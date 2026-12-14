"""Estimate how long a step has left, from how fast it went over the last little while. No Qt.

    eta = Eta()
    eta.update("Comparing", done, total)   -> seconds left, or None while it can't tell yet
    eta.text("Comparing", done, total)     -> "about 4 min left · done around 14:32", or ""

- The rate is measured over the last WINDOW seconds, so cached files racing past (or a slow
  USB drive) are reflected quickly, without the estimate jumping on every update.
- Nothing is shown in the first MIN_ELAPSED seconds or before 1 % is done.
- A new phase (or a smaller `done` than before) starts a new estimate; pause() / resume()
  keep paused time out of the rate.
"""

from __future__ import annotations

import datetime as dt
import time
from collections import deque
from collections.abc import Callable

WINDOW = 20.0
MIN_ELAPSED = 3.0
MIN_FRACTION = 0.01
SMOOTH = 0.3          # how much a newly measured speed moves the one used (0..1)


class Eta:
    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], dt.datetime] = dt.datetime.now):
        self.clock, self.now = clock, now
        self.reset()

    def reset(self, phase: str | None = None) -> None:
        self.phase = phase
        self.samples: deque[tuple[float, float]] = deque()
        self.started: float | None = None
        self.shown: float | None = None
        self.rate: float | None = None
        self.last_done = -1.0

    def pause(self) -> None:
        self.samples.clear()       # the rate restarts after the pause, from where it was

    def resume(self) -> None:
        self.samples.clear()
        self.started = self.clock() - MIN_ELAPSED   # keep showing an estimate as soon as there's a rate

    def update(self, phase: str, done: float, total: float) -> float | None:
        if not total or total <= 0:
            self.reset(phase)
            return None
        if phase != self.phase or done < self.last_done:
            self.reset(phase)
        t = self.clock()
        if self.started is None:
            self.started = t
        self.last_done = done
        self.samples.append((t, done))
        while len(self.samples) > 2 and t - self.samples[0][0] > WINDOW:
            self.samples.popleft()
        if done >= total:
            return 0.0
        if t - self.started < MIN_ELAPSED or done / total < MIN_FRACTION or len(self.samples) < 2:
            return None
        t0, d0 = self.samples[0]
        if t - t0 <= 0 or done <= d0:
            return self.shown        # no progress in the window (e.g. one huge file): keep the last guess
        rate = (done - d0) / (t - t0)
        self.rate = rate if self.rate is None else self.rate + SMOOTH * (rate - self.rate)
        self.shown = (total - done) / self.rate
        return self.shown

    def text(self, phase: str, done: float, total: float) -> str:
        left = self.update(phase, done, total)
        return describe(left, self.now()) if left else ""


def describe(seconds: float | None, now: dt.datetime) -> str:
    """'about 4 min left · done around 14:32' (a weekday is added when it's not today)."""
    if seconds is None:
        return ""
    if seconds < 60:
        return "less than a minute left"
    mins = round(seconds / 60)
    if mins < 60:
        span = f"about {mins} min"
    else:
        h, m = divmod(round(seconds / 300) * 5, 60)   # 5-minute steps over an hour
        span = f"about {h} h" + (f" {m} min" if m else "")
    end = now + dt.timedelta(seconds=seconds + 30)   # + 30 s: rounds to the nearest minute below
    when = end.strftime("%H:%M") if end.date() == now.date() else end.strftime("%a %H:%M")
    return f"{span} left · done around {when}"
