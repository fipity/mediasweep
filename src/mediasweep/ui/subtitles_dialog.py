"""Add subtitles…: find subtitles for movies/episodes (your own .srt first, then OpenSubtitles.com),
preview, then embed them into the video files (originals to the Trash, undo from History)."""

from __future__ import annotations

import os
import traceback

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QMessageBox, QProgressBar, QPushButton, QVBoxLayout,
)

from ..core.config import Config
from ..core.history import History
from ..core.media import embed, opensubs, subfetch
from ..core.plan import FileMove, Plan
from ..core.scanner import Cancelled, ScanControl
from .fmt import human_size
from ..core.eta import Eta
from .progress import show as show_progress
from .preview_table import PreviewTable


def plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def details(m: FileMove) -> str:
    parts = [c.describe() for c in m.info.get("choices", [])]
    if m.info.get("missing") and m.info.get("choices"):
        parts.append("none found in " + ", ".join(embed.lang_name(x) for x in m.info["missing"]))
    if m.info.get("existing"):
        parts.append("already inside: " + ", ".join(embed.lang_name(x) for x in m.info["existing"]))
    if m.dst != m.src:
        parts.append("becomes .mkv")
    return " · ".join(parts)


class _Signals(QObject):
    progress = Signal(str, object, object, str)   # phase, done, total, path (bytes can pass 2 GiB)
    found = Signal(object, object)        # Plan, FindStats
    applied = Signal(object, object)      # ApplyReport, notes
    failed = Signal(str)
    cancelled = Signal()


class FindJob(QRunnable):
    def __init__(self, roots, drives, config: Config, control: ScanControl):
        super().__init__()
        self.setAutoDelete(True)
        self.roots, self.drives, self.config, self.control = roots, drives, config, control
        self.signals = _Signals()

    def run(self) -> None:
        from ..core.media import renamer
        from ..core.media import tmdb as tmdb_mod

        try:
            found = renamer.find_videos(self.roots, self.drives, self.config.excluded, self.control,
                                        lambda p: self.signals.progress.emit("Looking for videos", p.files, 0,
                                                                             p.current))
            items = [i for i in found.items if not i.guess.is_sample]
            if self.config.tmdb_key() and items:  # TMDB ids make OpenSubtitles matches much better
                try:
                    t = tmdb_mod.client_for(self.config)
                    try:
                        renamer.lookup(items, t, self.control,
                                       lambda d, n, p: self.signals.progress.emit("Matching on TMDB", d, n, p))
                    finally:
                        t.close()
                except tmdb_mod.TMDBError:
                    pass
            client = opensubs.client_for(self.config) if self.config.opensubs_key() else None
            try:
                plan, stats = subfetch.build_plan(
                    items, self.drives, self.config.subtitle_languages or ["en"], client,
                    self.config.subtitle_hearing_impaired, self.control,
                    lambda d, n, p: self.signals.progress.emit("Searching subtitles", d, n, p))
            finally:
                if client:
                    client.close()
            self.signals.found.emit(plan, stats)
        except Cancelled:
            self.signals.cancelled.emit()
        except (opensubs.OpenSubsError, embed.EmbedError) as exc:
            self.signals.failed.emit(str(exc) if not isinstance(exc, OSError) else (exc.strerror or str(exc)))
        except Exception:
            self.signals.failed.emit(traceback.format_exc())


class SizeProgress:
    """Progress through a list of FileMoves counted in bytes (each video is rewritten, so time ~ size)."""

    def __init__(self, moves):
        self.cum = [0]
        for m in moves:
            self.cum.append(self.cum[-1] + max(m.size, 1))
        self.total = self.cum[-1]

    def done(self, i: int) -> int:
        return self.cum[min(max(i, 0), len(self.cum) - 1)]


class EmbedJob(QRunnable):
    def __init__(self, plan: Plan, config: Config, control: ScanControl):
        super().__init__()
        self.setAutoDelete(True)
        self.plan, self.config, self.control = plan, config, control
        self.signals = _Signals()

    def run(self) -> None:
        from ..core.executor import apply_plan

        history = client = None
        try:
            if subfetch.downloads_needed(self.plan):
                client = opensubs.client_for(self.config)
            notes = subfetch.download_for_apply(
                self.plan, client, self.control,
                lambda d, n, p: self.signals.progress.emit("Downloading subtitles", d, n, p))
            history = History()
            weights = SizeProgress(self.plan.active())
            report = apply_plan(self.plan, history, control=self.control,
                                progress=lambda i, n, p: self.signals.progress.emit(
                                    "Embedding", weights.done(i), weights.total, p))
            self.signals.applied.emit(report, notes)
        except Cancelled:
            self.signals.cancelled.emit()
        except opensubs.OpenSubsError as exc:
            self.signals.failed.emit(str(exc))
        except Exception:
            self.signals.failed.emit(traceback.format_exc())
        finally:
            if client:
                client.close()
            if history:
                history.close()


class SubtitlesDialog(QDialog):
    def __init__(self, drives_panel, config: Config, open_settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add subtitles")
        self.resize(1250, 720)
        self.drives_panel, self.config, self.open_settings = drives_panel, config, open_settings
        self.control: ScanControl | None = None
        self.applied_batch: int | None = None

        intro = QLabel(
            "Finds movies and episodes in the ticked drives and folders that don't have subtitles in your "
            "languages <i>inside</i> the file, and embeds them: a subtitle file you already have next to the "
            "video is used first, otherwise the best match on OpenSubtitles.com (the one made for this exact "
            "file when there is one). Each video is rewritten into a new file with the extra track, checked, "
            "and only then does the original go to its drive's Trash, so Undo in History puts it back.<br>"
            "<small>Sent to OpenSubtitles: the languages, the movie's title/year or TMDB id, and a "
            "fingerprint of the file (its size and first/last 64 KB). Never paths or folder names.</small>")
        intro.setWordWrap(True)
        self.langs = QLabel()
        self.find_btn = QPushButton("Find subtitles")
        self.find_btn.clicked.connect(self.find)
        settings = QPushButton("Settings…")
        settings.clicked.connect(self._settings)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.clicked.connect(lambda: self.control and self.control.cancel())
        self.stop_btn.setVisible(False)
        self.eta = Eta()
        self.bar = QProgressBar()
        self.bar.setMaximumWidth(220)
        self.bar.setVisible(False)
        top = QHBoxLayout()
        for w in (self.find_btn, settings, self.langs, self.stop_btn, self.bar):
            top.addWidget(w)
        top.addStretch(1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.preview = PreviewTable(details=details, apply_label="Embed subtitles")
        self.preview.apply_requested.connect(self.apply)
        lay = QVBoxLayout(self)
        lay.addWidget(intro)
        lay.addLayout(top)
        lay.addWidget(self.status)
        lay.addWidget(self.preview, 1)
        self._show_langs()
        if not self.config.opensubs_key():
            self.status.setText("Add your OpenSubtitles API key and login in Settings › Subtitles to download "
                                "subtitles. Without them only subtitle files you already have are embedded.")

    def _show_langs(self) -> None:
        langs = ", ".join(embed.lang_name(x) for x in self.config.subtitle_languages or ["en"])
        self.langs.setText(f"Languages: <b>{langs}</b>" + (" · prefer SDH" if self.config.subtitle_hearing_impaired
                                                           else ""))

    def _settings(self) -> None:
        self.open_settings()
        self._show_langs()

    def _busy(self, on: bool) -> None:
        self.find_btn.setEnabled(not on)
        self.stop_btn.setVisible(on)
        self.bar.setVisible(on)
        self.preview.apply_btn.setEnabled(not on and bool(self.preview.model and self.preview.model.plan.active()))

    def _progress(self, phase: str, done, total, path: str) -> None:
        left = show_progress(self.bar, self.eta, phase, done, total)
        count = (f"{human_size(done)} of {human_size(total)}" if phase == "Embedding"
                 else f"{done:,}{f' of {total:,}' if total else ''}")
        self.status.setText(f"{phase}: {count}{left} · {os.path.basename(path)}")

    def _run(self, job) -> None:
        job.signals.progress.connect(self._progress)
        job.signals.cancelled.connect(lambda: (self._busy(False), self.status.setText("Stopped.")))
        job.signals.failed.connect(self._failed)
        self._job = job
        self._busy(True)
        QThreadPool.globalInstance().start(job)

    def _failed(self, text: str) -> None:
        self._busy(False)
        if "Traceback" in text:
            QMessageBox.warning(self, "Error", text[-3000:])
        else:
            self.status.setText(f"<span style='color:#c0392b'>{text}</span>")

    def find(self) -> None:
        roots = self.drives_panel.selected_roots()
        if not roots:
            self.status.setText("Tick at least one drive or folder on the left of the main window first.")
            return
        self.control = ScanControl()
        job = FindJob(roots, self.drives_panel.drives, self.config, self.control)
        job.signals.found.connect(self._found)
        self._run(job)

    def _found(self, plan: Plan, stats) -> None:
        self._busy(False)
        self.preview.set_plan(plan)
        ready = len(plan.active())
        unsure = sum(1 for m in plan.moves if m.ok and not m.checked)
        none = sum(1 for m in plan.moves if m.blockers)
        msg = f"Checked {plural(stats.videos, 'video')}: {ready} ready"
        if unsure:
            msg += f", {unsure} unsure (title-only match: tick them if you like)"
        if none:
            msg += f", {none} with nothing found"
        if stats.already:
            msg += f". {stats.already} already {'has' if stats.already == 1 else 'have'} your languages inside"
        msg += "."
        dl = subfetch.downloads_needed(plan)
        if dl:
            msg += f" Embedding the ticked ones downloads {plural(dl, 'subtitle')}."
        if stats.unreadable:
            msg += f" {len(stats.unreadable)} couldn't be read: " + "; ".join(stats.unreadable[:3])
        if stats.errors:
            msg += f" <span style='color:#c0392b'>{stats.errors[0]}</span>"
        self.status.setText(msg)
        self.preview.apply_btn.setEnabled(bool(plan.active()))

    def apply(self, plan: Plan) -> None:
        active = plan.active()
        if not active:
            return
        space = sum(m.size for m in active)
        dl = subfetch.downloads_needed(plan)
        to_mkv = sum(1 for m in active if m.dst != m.src)
        text = (f"Embed subtitles into {plural(len(active), 'video')} now?\n\n"
                f"Each one is rewritten into a new file with the subtitle track added (picture and sound are "
                f"copied, not re-encoded), checked, and then the original goes to its drive's Trash. "
                f"That uses about {human_size(space)} more space until you empty the Trash.\n")
        if dl:
            text += f"\nThis downloads {plural(dl, 'subtitle')} from OpenSubtitles (counts against your daily limit).\n"
        if to_mkv:
            text += f"\n{plural(to_mkv, 'video')} in other formats (.avi, …) become .mkv.\n"
        text += "\nYou can undo the whole batch from History."
        if QMessageBox.question(self, "Embed subtitles", text, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        self.control = ScanControl()
        job = EmbedJob(plan, self.config, self.control)
        job.signals.applied.connect(self._applied)
        self._run(job)

    def _applied(self, report, notes) -> None:
        self._busy(False)
        self.applied_batch = report.batch_id
        msg = f"Added subtitles to {plural(report.done, 'video')}. Undo any time from History."
        problems = list(report.failed) + list(notes)
        if report.cancelled:
            msg = "Stopped. " + msg
        if problems:
            msg += f" {len(problems)} problem{'s' if len(problems) != 1 else ''}: " + "; ".join(
                f"{os.path.basename(p)}: {why}" for p, why in problems[:5])
        self.preview.set_plan(None)
        self.status.setText(msg)
