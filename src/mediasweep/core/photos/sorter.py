"""Photo & video sorter: <library>/<Year>/<YYYY-MM-DD Place>/<YYYY-MM-DD_HH-MM-SS>.<ext>

Only personal media is picked up: photos, RAW files, and videos that come from a
camera or phone (camera-style names, camera make/model or GPS in the file). Movie
and TV files are left for the renamer. Code projects, app data, hidden folders and
the library itself are skipped.
"""

from __future__ import annotations

import os
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

from ..drives import Drive
from ..fsnames import family, safe_name
from ..phones import is_phone
from ..media.parse import is_personal_video
from ..media.renamer import skip_for_renamer
from ..plan import Plan, make_move, validate
from ..scanner import Progress, ScanControl, scan
from .events import Event, Item, make_item, pair_files
from .metadata import MTIME, SOURCE_TEXT, MetaReader, choose_date, kind_of

PROJECT_MARKERS = {"package.json", "pyproject.toml", "setup.py", "Cargo.toml", "go.mod", "pom.xml",
                   "build.gradle", "CMakeLists.txt", "composer.json", "Gemfile", "meson.build", ".git"}


@dataclass
class PhotoScan:
    items: list[Item] = field(default_factory=list)
    skipped_videos: list[str] = field(default_factory=list)   # look like movies/TV: left for the renamer
    skipped_projects: int = 0                                   # files inside code projects
    exiftool: bool = True
    stale_drives: set[str] = field(default_factory=set)
    entries: dict = field(default_factory=dict)  # path -> FileEntry, for the duplicate check
    duplicates_checked: bool = False


class ProjectCheck:
    """Is a path inside a code project? (read-only: looks for marker files in parent folders)"""

    def __init__(self, stop_at: list[str]):
        self.stop = {os.path.normpath(s) for s in stop_at}
        self.never = {"/", os.path.expanduser("~")}  # a dotfiles repo in ~ must not hide every photo
        self.cache: dict[str, bool] = {}

    def __call__(self, path: str) -> bool:
        d = os.path.dirname(path)
        seen = []
        result = False
        while True:
            if d in self.cache:
                result = self.cache[d]
                break
            seen.append(d)
            if d in self.never:
                break
            if any(os.path.lexists(os.path.join(d, m)) for m in PROJECT_MARKERS):
                result = True
                break
            if d in self.stop or os.path.dirname(d) == d:
                break
            d = os.path.dirname(d)
        for s in seen:
            self.cache[s] = result
        return result


_ProjectCheck = ProjectCheck   # older name


def find_media(roots: list[str], drives: list[Drive], reader: MetaReader, excludes: list[str] = (),
               library: str | None = None, control: ScanControl | None = None,
               progress: Callable[[Progress], None] | None = None,
               meta_progress: Callable[[int, int], None] | None = None) -> PhotoScan:
    control = control or ScanControl()
    res = scan(roots, drives, excludes, control, progress, min_size=1)
    out = PhotoScan(exiftool=reader.available, stale_drives=set(res.stale_drives))
    in_project = _ProjectCheck(roots)
    lib = os.path.normpath(library) if library else None
    entries = []
    for e in res.entries:
        k = kind_of(e.path)
        if k is None or skip_for_renamer(e.path):
            continue
        if lib and (e.path == lib or e.path.startswith(lib + "/")):
            continue  # already in the library
        if in_project(e.path):
            out.skipped_projects += 1
            continue
        entries.append(e)
    metas = reader.read([e for e in entries if kind_of(e.path) != "sidecar"], control.checkpoint, meta_progress)
    keep = []
    for e in entries:
        if kind_of(e.path) == "video":
            m = metas.get(e.path)
            if not (is_personal_video(os.path.basename(e.path)) or (m and (m.is_camera or m.has_gps))):
                out.skipped_videos.append(e.path)
                continue
        keep.append(e)
    out.entries = {e.path: e for e in keep}
    uuid_of = {e.path: e.drive_uuid for e in keep}
    for group in pair_files([(e.path, e.size, e.mtime_ns) for e in keep], metas):
        item = make_item(group, metas, choose_date)
        item.drive_uuid = uuid_of[item.path]
        out.items.append(item)
    return out


def mark_duplicates(found: PhotoScan, library: str | None, drives: list[Drive], cache=None,
                    control: ScanControl | None = None,
                    progress: Callable[[Progress], None] | None = None) -> int:
    """Mark items that are exact copies (same bytes) of a file already in the library, or of an
    earlier item in this batch. Read-only. Returns how many were marked."""
    from ..dupes.exact import find_exact_duplicates

    control = control or ScanControl()
    mains = {it.path: it for it in found.items}
    entries = [found.entries[p] for p in mains if p in found.entries]
    lib = os.path.normpath(library) if library else None
    if lib and os.path.isdir(lib):
        entries += [e for e in scan([lib], drives, [], control, None, min_size=1).entries
                    if kind_of(e.path) in ("photo", "raw", "video")]
    for it in found.items:
        it.duplicate_of = ""
    result = find_exact_duplicates(entries, drives, cache, control, progress)
    marked = 0
    for g in result.groups:
        paths = [f.path for f in g.files]
        in_lib = sorted(p for p in paths if lib and p.startswith(lib + "/"))
        batch = sorted((mains[p] for p in paths if p in mains), key=lambda i: (i.taken, i.path))
        keeper = in_lib[0] if in_lib else (batch[0].path if batch else None)
        for it in batch:
            if it.path != keeper:
                it.duplicate_of = keeper
                marked += 1
    found.duplicates_checked = True
    return marked


def mark_imported(found: PhotoScan, phone: Drive, copied: dict[tuple[str, int], float]) -> int:
    """Items copied off this phone in an earlier import (same path and size, not undone since):
    they stay unticked, so photos you've since deleted from the library don't come back.
    `copied` is History.copied_from(phone.uuid). Returns how many were marked."""
    from datetime import datetime

    marked = 0
    for it in found.items:
        e = found.entries.get(it.path)
        when = copied.get((os.path.relpath(it.path, phone.mountpoint), e.size if e else -1))
        it.imported_on = f"{datetime.fromtimestamp(when):%Y-%m-%d}" if when is not None else ""
        marked += bool(it.imported_on)
    return marked


def _details(item: Item, role: str) -> str:
    if role == "raw":
        return "RAW (goes with its JPEG)"
    if role == "live":
        return "Live Photo video (goes with its photo)"
    if role == "sidecar":
        return "Sidecar (goes with its photo)"
    kind = "Video" if item.kind == "video" else "Photo"
    bits = [f"{kind} · {item.taken:%Y-%m-%d %H:%M:%S}"]
    if item.guessed:
        bits.append(f"date guessed from the {SOURCE_TEXT[item.source].replace('date from the ', '')}")
    extras = {m.role for m in item.members[1:]}
    if "raw" in extras:
        bits.append("RAW+JPEG")
    if "live" in extras:
        bits.append("Live Photo")
    if not item.gps_ok:
        bits.append("no GPS")
    if item.source == MTIME:
        bits.append("check it, then tick")
    if item.imported_on:
        bits.append(f"imported on {item.imported_on}: tick to import it again")
    return " · ".join(bits)


def build_sort_plan(events: list[Event], library: str, drives: list[Drive]) -> Plan:
    plan = Plan("sort", "Sort photos & videos")
    plan.meta = {"events": events, "library": library}
    lib_drive = next((d for d in sorted(drives, key=lambda d: -len(d.mountpoint))
                      if library == d.mountpoint or library.startswith(d.mountpoint.rstrip("/") + "/")), None)
    fam = family(lib_drive.fstype) if lib_drive else "posix"
    # Group by destination folder: two events on one day at one place share a folder.
    by_folder: dict[str, list[tuple[Event, Item]]] = defaultdict(list)
    for ev in events:
        rel = f"{ev.start:%Y}/{safe_name(ev.folder, fam)}"
        for it in ev.items:
            by_folder[rel].append((ev, it))
    index = {id(ev): i for i, ev in enumerate(events)}
    for rel, pairs in by_folder.items():
        folder = os.path.join(library, rel)
        stamps: dict[str, list[Item]] = defaultdict(list)
        for _, it in pairs:
            stamps[f"{it.taken:%Y-%m-%d_%H-%M-%S}"].append(it)
        names: dict[int, str] = {}
        for stamp, its in stamps.items():
            its.sort(key=lambda i: (i.taken, i.path))
            exts = [{os.path.splitext(m.path)[1].lower() for m in i.members if m.role != "sidecar"} for i in its]
            clash = any(exts[a] & exts[b] for a in range(len(its)) for b in range(a + 1, len(its)))
            for n, it in enumerate(its, 1):
                names[id(it)] = stamp + (f"_{n:02d}" if clash else "")  # burst: _01, _02 ...
        for ev, it in pairs:
            base = names[id(it)]
            for mem in it.members:
                ext = os.path.splitext(mem.path)[1].lower()
                name = base + (mem.sidecar_of_ext if mem.role == "sidecar" else "") + ext
                fm = make_move(mem.path, os.path.join(folder, safe_name(name, fam)), drives)
                if is_phone(fm.src_drive):
                    fm.action = "copy"  # the phone itself is never changed
                fm.group = str(index[id(ev)])  # one group per event (events may share a folder)
                if it.duplicate_of:
                    where = ("already in your library" if library and it.duplicate_of.startswith(library + "/")
                             else "imported once" if fm.action == "copy" else "sorted once")
                    fm.blockers = [f"Exact copy of {os.path.basename(it.duplicate_of)} ({where})"]
                fm.info = {"item": it, "event": ev, "folder": rel, "role": mem.role,
                           "details": _details(it, mem.role),
                           "main_src": it.path, "thumb": mem.path if mem.role != "sidecar" else None,
                           "unsure": it.source == MTIME}
                fm.checked = it.source != MTIME and not fm.blockers and not it.imported_on
                plan.moves.append(fm)
    plan.moves.sort(key=lambda m: (m.info["item"].taken, m.info["main_src"], m.info["role"] != "main"))
    return validate(plan)


def prepare_apply(plan: Plan) -> int:
    """Files that belong together move together: a RAW, Live Photo video or sidecar only
    moves if its main photo does. Returns how many rows were dropped."""
    active = {m.src for m in plan.active()}
    dropped = 0
    for m in plan.moves:
        if m.checked and m.ok and m.info.get("role") != "main" and m.info.get("main_src") not in active:
            m.checked = False
            dropped += 1
    return dropped
