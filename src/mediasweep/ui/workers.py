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
    # Python objects, not Qt "int": Qt ints are 32-bit and byte counts pass 2 GiB.
    progress = Signal(str, object, object, str, object, object)  # phase, files, bytes, path, done, total
    finished = Signal(object, object)      # ScanResult, DupResult
    cancelled = Signal()
    failed = Signal(str)


class DuplicateScanJob(QRunnable):
    def __init__(self, roots: list[str], drives: list[Drive], excludes: list[str],
                 min_size: int, control: ScanControl, similar: bool = False, threshold: int = 8,
                 versions: bool = False, similar_videos: bool = False):
        super().__init__()
        self.setAutoDelete(True)
        self.roots, self.drives, self.excludes = roots, drives, excludes
        self.min_size, self.control = min_size, control
        self.similar, self.threshold, self.versions = similar, threshold, versions
        self.similar_videos = similar_videos
        self.signals = ScanSignals()

    def _progress(self, p: Progress) -> None:
        self.signals.progress.emit(p.phase, p.files, p.bytes, p.current, p.done, p.total)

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
            # Extra copies of exact duplicates are left out of the other searches (they're in that tab).
            extra = {f.path for g in dup_res.groups for f in g.files[1:]}
            if self.similar:
                from ..core.dupes.similar import find_similar

                dup_res.similar = find_similar(scan_res.entries, self.drives, cache, self.threshold, extra,
                                               self.control, self._progress)
                dup_res.similar.stale_drives |= dup_res.stale_drives
            if self.versions:
                from ..core.dupes.versions import find_versions

                dup_res.versions = find_versions(scan_res.entries, self.drives, extra, self.control, self._progress)
                dup_res.versions.stale_drives |= dup_res.stale_drives
            if self.similar_videos:
                from ..core.dupes.similar_videos import find_similar_videos

                # Movies already grouped as versions (by name) aren't shown again here.
                versioned = {f.path for g in (dup_res.versions.groups if dup_res.versions else []) for f in g.files}
                vids = find_similar_videos(scan_res.entries, self.drives, cache, self.threshold, extra | versioned,
                                           self.control, self._progress)
                if dup_res.similar is None:
                    dup_res.similar = vids
                else:
                    dup_res.similar.groups = sorted(dup_res.similar.groups + vids.groups, key=lambda g: -g.wasted)
                    dup_res.similar.skipped += vids.skipped
                    dup_res.similar.stale_drives |= vids.stale_drives
                dup_res.similar.stale_drives |= dup_res.stale_drives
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
                 stale: set[str], control: ScanControl, what: str = "duplicate"):
        super().__init__()
        self.setAutoDelete(True)
        self.plan, self.selected, self.drives, self.stale = plan, set(selected), drives, set(stale)
        self.control, self.what = control, what
        self.signals = TrashSignals()

    def run(self) -> None:
        history = None
        try:
            history = History()
            report = run_trash(self.plan, self.selected, self.drives, history, self.stale,
                               control=self.control,
                               progress=lambda d, t, p: self.signals.progress.emit(d, t, p), what=self.what)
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


class RenamerSignals(QObject):
    progress = Signal(str, int, int, str)  # phase, done, total, path
    finished = Signal(object, object, str)  # Plan, FindResult, warning
    cancelled = Signal()
    failed = Signal(str)


class RenamerJob(QRunnable):
    """Find videos, look them up on TMDB, fetch posters, build the rename Plan."""

    def __init__(self, roots, drives, config, control: ScanControl):
        super().__init__()
        self.setAutoDelete(True)
        self.roots, self.drives, self.config, self.control = roots, drives, config, control
        self.signals = RenamerSignals()

    def run(self) -> None:
        from ..core.media import renamer
        from ..core.media import tmdb as tmdb_mod
        from ..core.media.tmdb import TMDBError

        tmdb = None
        try:
            found = renamer.find_videos(
                self.roots, self.drives, self.config.excluded, self.control,
                lambda p: self.signals.progress.emit("Looking for videos", p.files, 0, p.current))
            warning = ""
            try:
                tmdb = tmdb_mod.client_for(self.config)
                renamer.lookup(found.items, tmdb, self.control,
                               lambda i, n, p: self.signals.progress.emit("Looking up on TMDB", i, n, p))
                posters = {i.match.poster_path for i in found.items if i.match and i.match.poster_path}
                for n, pp in enumerate(sorted(posters)):
                    self.control.checkpoint()
                    self.signals.progress.emit("Fetching posters", n, len(posters), pp)
                    tmdb.poster(pp)
            except TMDBError as exc:
                warning = str(exc)
                for i in found.items:
                    if i.match is None and not i.error:
                        i.error = warning
            if tmdb:
                for i in found.items:
                    if i.match and i.match.poster_path:
                        i.match.poster_file = tmdb.poster(i.match.poster_path)
                    for c in i.candidates:
                        if c.poster_path and c.poster_path == (i.match.poster_path if i.match else None):
                            c.poster_file = i.match.poster_file
            plan = renamer.build_plan(found.items, self.drives, self.config, found)
            self.signals.finished.emit(plan, found, warning)
        except Cancelled:
            self.signals.cancelled.emit()
        except Exception:
            self.signals.failed.emit(traceback.format_exc())
        finally:
            if tmdb:
                tmdb.close()


class PhotoScanSignals(QObject):
    progress = Signal(str, object, object, str)  # phase, done, total, path
    finished = Signal(object)                    # PhotoScan
    cancelled = Signal()
    failed = Signal(str)


class PhotoScanJob(QRunnable):
    """Find photos/videos and read their dates and GPS (read-only)."""

    def __init__(self, roots, drives, config, library: str | None, control: ScanControl, phone=None):
        super().__init__()
        self.setAutoDelete(True)
        self.roots, self.drives, self.config, self.library, self.control = roots, drives, config, library, control
        self.phone = phone  # a phones.Phone: import (copy) from it; drives must include phone.drive
        self.signals = PhotoScanSignals()

    def run(self) -> None:
        from ..core.photos.metadata import MetaReader
        from ..core.photos.sorter import find_media, mark_duplicates, mark_imported

        reader = MetaReader()
        cache = None
        try:
            res = find_media(
                self.roots, self.drives, reader, self.config.excluded, self.library, self.control,
                lambda p: self.signals.progress.emit("Looking for photos & videos", p.files, 0, p.current),
                lambda i, n: self.signals.progress.emit("Reading dates and GPS", i, n, ""))
            if (self.config.photo_skip_duplicates or self.phone) and res.items:
                cache = HashCache()
                mark_duplicates(res, self.library, self.drives, cache, self.control,
                                lambda p: self.signals.progress.emit("Checking for duplicates", p.files, 0, p.current))
            if self.phone and res.items:
                history = History()
                try:
                    mark_imported(res, self.phone.drive, history.copied_from(self.phone.drive.uuid))
                finally:
                    history.close()
            self.signals.finished.emit(res)
        except Cancelled:
            self.signals.cancelled.emit()
        except Exception:
            self.signals.failed.emit(traceback.format_exc())
        finally:
            reader.close()
            if cache is not None:
                cache.close()


class PlacesDownloadSignals(QObject):
    progress = Signal(str, object, object)  # phase, done, total
    finished = Signal(object)               # dict of imported rows
    cancelled = Signal()
    failed = Signal(str)


class PlacesDownloadJob(QRunnable):
    """Download the place-name files once and import them. Nothing about the user is sent."""

    def __init__(self, australia: bool, world: bool, control: ScanControl):
        super().__init__()
        self.setAutoDelete(True)
        self.australia, self.world, self.control = australia, world, control
        self.signals = PlacesDownloadSignals()

    def run(self) -> None:
        import os

        from ..core import paths
        from ..core.photos import places as pl

        cache = paths.ensure(paths.cache_dir())
        db = None
        try:
            db = pl.Places()
            done = {}
            for want, url, name, importer in ((self.world, pl.GEONAMES_URL, "world towns (GeoNames)",
                                               db.import_geonames),
                                              (self.australia, pl.ABS_SAL_URL, "Australian suburbs (ABS)",
                                               db.import_abs_sal)):
                if not want:
                    continue
                dest = os.path.join(cache, os.path.basename(url))
                pl.download(url, dest, lambda d, t, n=name: self.signals.progress.emit(f"Downloading {n}", d, t),
                            self.control.checkpoint)
                done[name] = importer(dest, lambda k, n=name: self.signals.progress.emit(f"Importing {n}", k, 0),
                                      self.control.checkpoint)
                os.unlink(dest)  # our own downloaded copy, no longer needed
            self.signals.finished.emit(done)
        except Cancelled:
            self.signals.cancelled.emit()
        except Exception:
            self.signals.failed.emit(traceback.format_exc())
        finally:
            if db:
                db.close()


class EmptyScanSignals(QObject):
    progress = Signal(str, int, int, str)   # phase, done, total (0 = unknown), path
    finished = Signal(object, object)       # validated Plan, names of drives unplugged while looking
    cancelled = Signal()
    failed = Signal(str)


class EmptyScanJob(QRunnable):
    """Look for empty folders (read-only) and build the validated removal Plan."""

    def __init__(self, roots: list[str], drives, config, leftovers: bool, control: ScanControl):
        super().__init__()
        self.setAutoDelete(True)
        self.roots, self.drives, self.config, self.leftovers, self.control = roots, drives, config, leftovers, control
        self.signals = EmptyScanSignals()

    def run(self) -> None:
        from ..core import emptydirs
        from ..core.plan import validate

        history = None
        try:
            history = History()
            ours = emptydirs.emptied_recently(history, self.drives)
            res = emptydirs.find_empty_dirs(
                self.roots, self.drives, self.config, leftovers=self.leftovers, recently_emptied=ours,
                control=self.control,
                progress=lambda p: self.signals.progress.emit(p.phase, p.done, 0, p.current))
            gone = [d.display_name for d in self.drives if d.uuid in res.stale_drives]
            self.signals.finished.emit(validate(emptydirs.build_plan(res)), gone)
        except Cancelled:
            self.signals.cancelled.emit()
        except Exception:
            self.signals.failed.emit(traceback.format_exc())
        finally:
            if history:
                history.close()


class SpaceSignals(QObject):
    progress = Signal(str, int, int, str)   # phase, done, total (0 = unknown), path
    finished = Signal(object)               # space.SpaceResult (with .copies)
    cancelled = Signal()
    failed = Signal(str)


class SpaceJob(QRunnable):
    """Look at what takes space (read-only), with what the last duplicate scan knows about copies."""

    def __init__(self, roots: list[str], drives, config, control: ScanControl):
        super().__init__()
        self.setAutoDelete(True)
        self.roots, self.drives, self.config, self.control = roots, drives, config, control
        self.signals = SpaceSignals()

    def run(self) -> None:
        from ..core import space
        from ..core.scanstats import StatsStore

        cache = None
        try:
            cache = HashCache()
            copies = space.CopyIndex.build(cache, StatsStore(), self.drives, self.roots)
            res = space.look_space(self.roots, self.drives, self.config, control=self.control, copies=copies,
                                   progress=lambda p: self.signals.progress.emit(p.phase, p.done, 0, p.current))
            from .space_dialog import drive_space
            looked = {res.folders[r].drive.uuid: res.folders[r].drive for r in res.roots}
            res.space = {u: drive_space(d) for u, d in looked.items()}   # walks each Trash: not on the UI thread
            self.signals.finished.emit(res)
        except Cancelled:
            self.signals.cancelled.emit()
        except Exception:
            self.signals.failed.emit(traceback.format_exc())
        finally:
            if cache:
                cache.close()
