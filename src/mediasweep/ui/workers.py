"""Background jobs. Core code does the work; these wrappers only move it off the UI thread."""

from __future__ import annotations

import traceback

from PySide6.QtCore import QObject, QRunnable, Signal

from ..core.cache import HashCache
from ..core.drives import Drive
from ..core.dupes.exact import find_exact_duplicates
from ..core.dupes.trash_runner import TrashPlan, run_trash
from ..core.history import History
from ..core.scanner import Cancelled, Progress, ScanControl, scan


class ScanSignals(QObject):
    progress = Signal(str, int, int, str)  # phase, files, bytes, current path
    finished = Signal(object, object)      # ScanResult, DupResult
    cancelled = Signal()
    failed = Signal(str)


class DuplicateScanJob(QRunnable):
    def __init__(self, roots: list[str], drives: list[Drive], excludes: list[str],
                 min_size: int, control: ScanControl):
        super().__init__()
        self.setAutoDelete(True)
        self.roots, self.drives, self.excludes = roots, drives, excludes
        self.min_size, self.control = min_size, control
        self.signals = ScanSignals()

    def _progress(self, p: Progress) -> None:
        self.signals.progress.emit(p.phase, p.files, p.bytes, p.current)

    def run(self) -> None:
        cache = None
        try:
            cache = HashCache()
            for d in self.drives:
                cache.remember_drive(d)
            scan_res = scan(self.roots, self.drives, self.excludes, self.control,
                            self._progress, self.min_size)
            for uuid in scan_res.stale_drives:
                cache.mark_stale(uuid)
            dup_res = find_exact_duplicates(scan_res.entries, self.drives, cache,
                                            self.control, self._progress)
            dup_res.stale_drives |= scan_res.stale_drives
            dup_res.errors = scan_res.errors + dup_res.errors
            self.signals.finished.emit(scan_res, dup_res)
        except Cancelled:
            self.signals.cancelled.emit()
        except Exception:  # never take the window down
            self.signals.failed.emit(traceback.format_exc())
        finally:
            if cache:
                cache.close()


class TrashSignals(QObject):
    progress = Signal(int, int, str)  # done, total, path
    finished = Signal(object)         # TrashReport
    failed = Signal(str)


class TrashJob(QRunnable):
    """Runs the already-confirmed TrashPlan. The core re-checks every file first."""

    def __init__(self, plan: TrashPlan, selected: set[str], drives: list[Drive],
                 stale: set[str], control: ScanControl):
        super().__init__()
        self.setAutoDelete(True)
        self.plan, self.selected, self.drives, self.stale = plan, set(selected), drives, set(stale)
        self.control = control
        self.signals = TrashSignals()

    def run(self) -> None:
        history = None
        try:
            history = History()
            report = run_trash(self.plan, self.selected, self.drives, history, self.stale,
                               control=self.control,
                               progress=lambda d, t, p: self.signals.progress.emit(d, t, p))
            self.signals.finished.emit(report)
        except Exception:
            self.signals.failed.emit(traceback.format_exc())
        finally:
            if history:
                history.close()


class ApplySignals(QObject):
    progress = Signal(int, int, str)  # index, total, path
    finished = Signal(object)         # ApplyReport
    failed = Signal(str)


class ApplyJob(QRunnable):
    """Applies a confirmed Plan through the journaled executor."""

    def __init__(self, plan, control: ScanControl):
        super().__init__()
        self.setAutoDelete(True)
        self.plan, self.control = plan, control
        self.signals = ApplySignals()

    def run(self) -> None:
        from ..core.executor import apply_plan

        history = None
        try:
            history = History()
            report = apply_plan(self.plan, history, control=self.control,
                                progress=lambda i, n, p: self.signals.progress.emit(i, n, p))
            self.signals.finished.emit(report)
        except Exception:
            self.signals.failed.emit(traceback.format_exc())
        finally:
            if history:
                history.close()
