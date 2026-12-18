"""The Duplicates page's work, for MainWindow: scan (DuplicateScanJob), review, confirm and trash (TrashJob),
and the Done step. Uses the window's widgets (scan bar, dup_wizard, views, history)."""

from __future__ import annotations

from collections import Counter


from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QGridLayout, QMessageBox, QWidget

from ..core import applog
from ..core.dupes import similar_videos
from ..core.dupes.rules import LastCopyError
from ..core.dupes.trash_runner import plan_trash
from ..core.scanner import ScanControl
from ..core.scanstats import summarise
from . import errors, theme, widgets
from .dupes_view import ExactDupesView
from .fmt import human_size, short_home
from .progress import show as show_progress
from .trash_dialog import ConfirmTrashDialog, TrashDoneDialog, locked_hint, plural, size_or_dash
from .wizard import APPLY, CHOOSE, DONE, REVIEW, SCAN
from .workers import DuplicateScanJob, TrashJob


class DuplicatesMixin:
    """MainWindow's duplicate scan and trash flow."""

    def scan_folders(self, folders: list[str]) -> None:
        self.show_page("duplicates")
        self.start_scan(folders)

    def _set_scanning(self, on: bool) -> None:
        self.scan_btn.setEnabled(not on)
        self.pause_btn.setEnabled(on)
        self.cancel_btn.setEnabled(on)
        self.pause_btn.setText("Pause")
        self.bar.setRange(0, 0 if on else 1)
        self.eta.reset()

    def start_scan(self, roots: list[str] | None = None) -> None:
        if self.control and not self.scan_btn.isEnabled():
            return  # already busy
        roots = roots or self.drives_panel.selected_roots()
        if not roots:
            self.status.setText("Tick at least one drive or folder to scan.")
            self.dup_wizard.go(CHOOSE)
            self.dup_wizard.choose.say("Tick at least one drive or folder to scan.")
            return
        drives = self.drives_panel.drives
        self.scanned_drives = {d.uuid for d in drives if any(
            r == d.mountpoint or r.startswith(d.mountpoint.rstrip("/") + "/") for r in roots)}
        self._scan_roots = list(roots)
        self.control = ScanControl()
        self.job = DuplicateScanJob(roots, drives, self.config.excluded, self.config.min_file_size, self.control,
                                    similar=self.config.find_similar_photos,
                                    threshold=self.config.similarity_threshold,
                                    versions=self.config.find_movie_versions,
                                    similar_videos=self.config.find_similar_videos and similar_videos.available())
        self.job.signals.progress.connect(self._on_progress)
        self.job.signals.finished.connect(self._on_finished)
        self.job.signals.cancelled.connect(self._on_cancelled)
        self.job.signals.failed.connect(self._on_failed)
        self._set_scanning(True)
        self.status.setText("Starting…")
        self.dup_wizard.progress.start("Looking for duplicates", "scan-search", can_pause=True,
                                       safe="Scanning only reads your files.")
        self.dup_wizard.go(SCAN)
        self.pool.start(self.job)

    def toggle_pause(self) -> None:
        if not self.control:
            return
        if self.control.paused:
            self.control.resume()
            self.eta.resume()
            self.dup_wizard.progress.paused(False)
        else:
            self.control.pause()
            self.eta.pause()
            self.dup_wizard.progress.paused(True)
            self.status.setText(getattr(self, "_plain_status", self.status.text()) + "  — paused")

    def cancel_scan(self) -> None:
        if self.control:
            self.control.cancel()
            self.status.setText("Cancelling…")

    def _on_progress(self, phase: str, files: int, nbytes: int, current: str, done=0, total=0) -> None:
        if self.control and self.control.paused:
            return
        left = show_progress(self.bar, self.eta, phase, done, total)
        if phase == "Scanning":
            what = f"{files:,} files found · {human_size(nbytes)}"
        elif phase == "Comparing contents":
            what = f"{human_size(done)} of {human_size(total)} read"
        elif total:
            what = f"{done:,} of {total:,}"
        else:
            what = f"{files:,}"
        self._plain_status = f"{phase}: {what} · {current}"
        self.status.setText(f"{phase}: {what}{left} · {current}")
        self.dup_wizard.progress.show_text(phase, what, left, current)

    def _on_finished(self, scan_res, dup_res) -> None:
        self._set_scanning(False)
        for v in self.dup_views:
            v.set_drives(self.drives_panel.drives)
        self.exact.set_result(dup_res)
        try:
            self.stats.update(summarise(scan_res.entries, dup_res.groups, self._scan_roots, self.drives_panel.drives,
                                        skip=set(dup_res.stale_drives)))
        except OSError:  # the dashboard numbers are a nicety; never let them break a scan
            applog.warn("Couldn't save the drive numbers for Home", once="stats-save")
        msg = (f"Done: {len(scan_res.entries):,} files, {len(dup_res.groups):,} duplicate groups, "
               f"{human_size(dup_res.total_wasted)} wasted.")
        if dup_res.similar is not None:
            self.similar.set_result(dup_res.similar)
            nouns = Counter(similar_videos.noun(g) for g in dup_res.similar.groups) or Counter({"photos": 0})
            for noun, n in sorted(nouns.items()):
                msg += f" {n:,} group{'s' if n != 1 else ''} of similar {noun}."
        if dup_res.versions is not None:
            self.versions.set_result(dup_res.versions)
            n = len(dup_res.versions.groups)
            msg += f" {n:,} {'movie/episode' if n == 1 else 'movies/episodes'} in more than one quality."
        if scan_res.skipped_symlinks:
            msg += f" {scan_res.skipped_symlinks:,} symlinks skipped."
        if dup_res.errors:
            msg += f" {len(dup_res.errors):,} files couldn't be read."
        if dup_res.stale_drives:
            names = ", ".join(self.exact.drive_names.get(u, u) for u in dup_res.stale_drives)
            msg += f" Unplugged during scan: {names} (results marked out of date)."
        self.status.setText(msg)
        self.status.setToolTip("\n".join(f"{p}: {e}" for p, e in dup_res.errors[:50]))
        self.dup_wizard.has_results = True
        self.dup_wizard.go(REVIEW)

    def _on_cancelled(self) -> None:
        self._set_scanning(False)
        self.status.setText("Scan cancelled. Nothing was changed.")
        self.dup_wizard.go(CHOOSE)
        self.dup_wizard.choose.say("Scan cancelled. Nothing was changed.")

    def _on_failed(self, tb: str) -> None:
        w = self.dup_wizard
        scanning = w.step == SCAN
        self._set_scanning(False)
        if w.step in (SCAN, APPLY):
            w.go(REVIEW if w.step == APPLY else CHOOSE)
        self.status.setText("Something went wrong. Anything that was changed is listed in History.")
        self.history_view.reload()
        errors.show_failure(tb, "scanning for duplicates" if scanning else "moving duplicates to the Trash", self)

    def _save_dup_options(self) -> None:
        self.config.find_similar_photos = self.opt_similar.isChecked()
        self.config.find_movie_versions = self.opt_versions.isChecked()
        if self.opt_videos.isEnabled():
            self.config.find_similar_videos = self.opt_videos.isChecked()
        self.config.save()

    def trash_selected(self, view: ExactDupesView | None = None) -> None:
        view = view or self.exact
        r = view.result
        if not r or not view.selected or (self.control and not self.scan_btn.isEnabled()):
            return
        drives = self.drives_panel.drives
        try:
            plan = plan_trash(r.groups, view.selected, drives, r.stale_drives)
        except LastCopyError as exc:
            QMessageBox.warning(self, "Can't move to Trash", str(exc))
            return
        if not plan.items:
            reasons = "\n".join(f"• {s.name}: {s.problem}" for s in plan.drives.values() if s.problem)
            if plan.locked:
                dirs = plan.locked_dirs
                reasons += ("\n" if reasons else "") + (
                    f"• {plan.locked_files} in read-only folders ({', '.join(short_home(d) for d in dirs[:3])}"
                    + (f" and {len(dirs) - 3} more" if len(dirs) > 3 else "") + "). "
                    + locked_hint(plan))
            QMessageBox.warning(self, "Can't move to Trash", "None of the ticked files can be trashed.\n\n" + reasons)
            return
        similar_kind = " and ".join(sorted({similar_videos.noun(g) for g in r.groups
                                            if any(f.path in view.selected for f in g.files)})) or "photos"
        warn = "" if view.kind == "exact" else (
            "These files are <b>not identical copies</b> of the ones you keep"
            + (f": they are similar {similar_kind}." if view.kind == "similar" else ": they are other versions of the same "
               "movie or episode. Subtitles that belong to them go to the Trash with them.")
            + " Make sure you looked at them.")
        if ConfirmTrashDialog(plan, self, warn).exec() != ConfirmTrashDialog.Accepted:
            self.status.setText("Nothing was moved.")
            return
        self.control = ScanControl()
        what = {"exact": "duplicate", "similar": "similar " + similar_kind.replace("photos", "photo").replace(
            "videos", "video"), "versions": "lower-quality video"}[view.kind]
        job = TrashJob(plan, view.selected, drives, r.stale_drives, self.control, what)
        job.signals.progress.connect(self._trash_progress)
        job.signals.finished.connect(self._on_trash_finished)
        job.signals.failed.connect(self._on_failed)
        self._trash_job = job
        self._set_scanning(True)
        view.trash_btn.setEnabled(False)
        self.dup_wizard.progress.start("Moving to the Trash", "trash-2", safe=(
            "Each file and the copy you keep are checked again just before it moves. Nothing is deleted."))
        self.dup_wizard.go(APPLY)
        self.pool.start(job)

    def _trash_progress(self, done: int, total: int, path: str) -> None:
        left = show_progress(self.bar, self.eta, "trash", done, total)
        self.status.setText(f"Moving to Trash: {done:,} of {total:,}{left} · {path}")
        self.dup_wizard.progress.show_text("Moving to the Trash", f"{done:,} of {total:,} files", left, path)

    def _on_trash_finished(self, report) -> None:
        self._set_scanning(False)
        for v in self.dup_views:  # a file can show up in more than one tab
            v.remove_paths(report.trashed_paths)
        self.history_view.reload()
        self.home.refresh()
        msg = f"Moved {plural(report.trashed, 'file')} to the Trash ({human_size(report.freed)} freed once emptied)."
        if report.cancelled:
            msg = "Stopped. " + msg
        if report.skipped:
            msg += f" {len(report.skipped)} left alone; see History."
        self.status.setText(msg + " Undo any time from History.")
        self._trash_done(report)

    def _trash_done(self, report) -> None:
        """Step 5 of Duplicates: what moved, the space each drive gets back once its Trash is emptied, Undo."""
        w = self.dup_wizard
        left = sum(len(v.result.groups) for v in self.dup_views if v.result is not None)
        n = report.trashed
        title = ("Stopped part-way. " if report.cancelled else "") + f"Moved {plural(n, 'file')} to the Trash"
        body = (f"<b>{human_size(report.freed)}</b> comes back once you empty the Trash. Until then everything can "
                "be put back; mediasweep never empties the Trash for you.")
        extra: list[QWidget] = []
        rows = sorted(report.space.values(), key=lambda s: s.name.lower())
        if rows:
            grid_host = QWidget()
            grid = QGridLayout(grid_host)
            grid.setContentsMargins(0, theme.SPACE["s"], 0, 0)
            grid.setHorizontalSpacing(theme.SPACE["l"])
            for col, head in enumerate(("Drive", "Moved", "Free now", "Free once emptied")):
                grid.addWidget(widgets.label(head, "small"), 0, col)
            for r, sp in enumerate(rows, 1):
                grid.addWidget(widgets.label(sp.name, ""), r, 0)
                grid.addWidget(widgets.label(f"{plural(sp.files, 'file')}, {human_size(sp.freed)}", ""), r, 1)
                grid.addWidget(widgets.label(size_or_dash(sp.free_now), "muted"), r, 2)
                grid.addWidget(widgets.label(size_or_dash(sp.free_after_empty), "keep"), r, 3)
            grid.setColumnStretch(4, 1)
            extra.append(grid_host)
        if report.skipped:
            extra.append(widgets.label(f"{plural(len(report.skipped), 'file')} left alone, for safety. "
                                       "Details lists them and why.", "review", wrap=True))
        actions = [("Undo", "", "undo-2", lambda: self._undo_from(w, report.batch_id)),
                   ("Open Trash", "", "trash-2", lambda: QDesktopServices.openUrl(QUrl("trash:///")))]
        if report.skipped:
            actions.append(("Details…", "flat", "", lambda: self._trash_details(report)))
        actions.append(("See in History", "flat", "history", lambda: self.show_page("history")))
        if left:
            actions.append((f"Review the rest ({left})", "primary", "", lambda: w.go(REVIEW)))
        else:
            actions.append(("Scan again", "primary", "scan-search", lambda: w.go(CHOOSE)))
        w.has_results = bool(left)
        self.update_badges()
        if self.tidy is not None:
            actions = [(t, "" if k == "primary" else k, i, f) for t, k, i, f in actions] + self._tidy_action()
        w.done.show_result(title, body, actions, ok=not report.skipped, extra=extra)
        w.go(DONE)

    def _trash_details(self, report) -> None:
        self._done_dialog = TrashDoneDialog(report, self)
        self._done_dialog.open()
