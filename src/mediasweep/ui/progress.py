"""Progress bar + time-left text, shared by every tool's progress display."""

from __future__ import annotations

from PySide6.QtWidgets import QProgressBar

from ..core.eta import Eta


def show(bar: QProgressBar, eta: Eta, phase: str, done, total) -> str:
    """Set the bar for this step and return ' · about 4 min left · done around 14:32' (or '')."""
    if total and total > 0:
        bar.setRange(0, 1000)  # works for byte counts beyond Qt's 32-bit ints
        bar.setValue(int(1000 * min(done, total) / total))
        text = eta.text(phase, done, total)
        return f" · {text}" if text else ""
    eta.reset(phase)
    bar.setRange(0, 0)         # busy: no total known for this step
    return ""
