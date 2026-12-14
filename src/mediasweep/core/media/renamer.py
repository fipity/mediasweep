"""Movie & TV renamer: find videos, match them on TMDB, plan Plex/Jellyfin moves.

Files are moved into the library folder chosen for *their own* drive, so a
rename never copies anything between drives.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from ..config import Config
from ..drives import Drive
from ..fsnames import family, safe_name
from ..plan import FileMove, Plan, make_move, validate
from .extras import Subtitle, find_subtitles, is_junk, name_subtitles, release_folders
from ..scanner import Progress, ScanControl, scan
from .match import SURE, clean_episode_title, find_movie, find_show, norm
from .naming import MediaMatch, display_title, episode_code, library_relpath
from .parse import MediaGuess, is_video, parse
from .tmdb import TMDB, TMDBAuthError, TMDBError


@dataclass
class VideoItem:
    path: str
    drive: Drive
    guess: MediaGuess
    match: MediaMatch | None = None
    candidates: list[MediaMatch] = field(default_factory=list)
    error: str = ""
    subtitles: list[Subtitle] = field(default_factory=list)

    @property
    def show_key(self) -> tuple:
        return (self.guess.kind, norm(self.guess.title), self.guess.year, self.guess.country)


@dataclass
class FindResult:
    items: list[VideoItem] = field(default_factory=list)
    personal: list[str] = field(default_factory=list)  # camera/phone videos, left for the sorter
    stale_drives: set[str] = field(default_factory=set)
    roots: list[str] = field(default_factory=list)
    files_by_dir: dict[str, list[str]] = field(default_factory=dict)   # every scanned file, by folder
    videos_by_dir: dict[str, list[str]] = field(default_factory=dict)  # every video incl. personal ones
    sizes: dict[str, int] = field(default_factory=dict)


# Folders that hold app data or code, never a movie library.
_SKIP_DIRS = {"node_modules", "site-packages", "dist-packages", "__pycache__", "venv"}


def skip_for_renamer(path: str) -> bool:
    """Hidden folders (~/.claude, ~/.local, ...), ~/snap app data and code dependency folders."""
    parts = path.split("/")[:-1]
    if any(p.startswith(".") or p in _SKIP_DIRS for p in parts if p):
        return True
    home = os.path.expanduser("~").rstrip("/")
    return path.startswith(home + "/snap/")


def find_videos(roots: list[str], drives: list[Drive], excludes: list[str] = (),
                control: ScanControl | None = None,
                progress: Callable[[Progress], None] | None = None) -> FindResult:
    res = scan(roots, drives, excludes, control, progress, min_size=0)
    by_uuid = {d.uuid: d for d in drives}
    out = FindResult(stale_drives=set(res.stale_drives), roots=[os.path.abspath(r) for r in roots])
    for e in res.entries:
        if skip_for_renamer(e.path):
            continue
        d = os.path.dirname(e.path)
        out.files_by_dir.setdefault(d, []).append(e.path)
        out.sizes[e.path] = e.size
        if e.size == 0 or not is_video(e.path):
            continue
        out.videos_by_dir.setdefault(d, []).append(e.path)
        g = parse(e.relpath)
        if g.kind == "personal":
            out.personal.append(e.path)
            continue
        out.items.append(VideoItem(e.path, by_uuid[e.drive_uuid], g))
    out.items.sort(key=lambda i: i.path)
    subs = find_subtitles([i.path for i in out.items if not i.guess.is_sample], out.files_by_dir)
    for i in out.items:
        i.subtitles = subs.get(i.path, [])
    return out


def for_item(base: MediaMatch, item: VideoItem, tmdb: TMDB | None, season_cache: dict) -> MediaMatch:
    """The show/movie match, completed with this file's season, episodes and part."""
    g = item.guess
    if base.kind == "movie":
        return replace(base, part=g.part, season=None, episodes=[], episode_titles=[])
    season = g.season if g.season is not None else 1
    titles: list[str] = []
    if tmdb and base.tmdb_id and g.episodes:
        key = (base.tmdb_id, season)
        if key not in season_cache:
            try:
                season_cache[key] = tmdb.season(base.tmdb_id, season)
            except TMDBAuthError:
                raise
            except TMDBError:
                season_cache[key] = {}
        data = season_cache[key]
        by_num = {e.get("episode_number"): e.get("name", "") for e in data.get("episodes", [])}
        titles = [clean_episode_title(by_num.get(n, "")) for n in g.episodes]
    elif g.episode_title:
        titles = [g.episode_title]
    return replace(base, season=season, episodes=list(g.episodes), episode_titles=titles, part=None)


def lookup(items: list[VideoItem], tmdb: TMDB, control: ScanControl | None = None,
           progress: Callable[[int, int, str], None] | None = None) -> None:
    """Fill each item's candidates and best match. One search per unique title."""
    control = control or ScanControl()
    searched: dict[tuple, list[MediaMatch] | Exception] = {}
    season_cache: dict = {}
    todo = [i for i in items if not i.guess.is_sample and i.guess.title]
    for n, item in enumerate(todo):
        control.checkpoint()
        if progress:
            progress(n, len(todo), item.path)
        key = item.show_key
        if key not in searched:
            try:
                searched[key] = (find_movie(tmdb, item.guess) if item.guess.kind == "movie"
                                 else find_show(tmdb, item.guess))
            except TMDBAuthError:
                raise
            except TMDBError as exc:
                searched[key] = exc
        found = searched[key]
        if isinstance(found, Exception):
            item.error = str(found)
            continue
        item.candidates = found
        if found:
            item.match = for_item(found[0], item, tmdb, season_cache)


def library_dir(drive: Drive, config: Config, kind: str) -> str | None:
    rel = config.library_roots.get(drive.uuid)
    if rel is None:
        return None
    sub = config.movies_folder if kind == "movie" else config.tv_folder
    return os.path.normpath(os.path.join(drive.mountpoint, rel, sub))


def describe(m: MediaMatch | None) -> str:
    if m is None:
        return ""
    kind = "Movie" if m.kind == "movie" else "TV"
    text = f"{kind} · {display_title(m.title, m.year)}"
    if m.kind == "episode":
        text += f" {episode_code(m.season or 1, m.episodes)}"
    if m.source == "manual":
        text += " · picked by you"
    elif m.source == "parsed":
        text += " · from the file name"
    else:
        text += f" · {m.confidence}% match"
    return text


def _move_for(item: VideoItem, drives: list[Drive], config: Config) -> FileMove:
    blockers: list[str] = []
    dst = item.path
    m = item.match
    if item.guess.is_sample:
        if config.clean_junk:
            fm = make_move(item.path, item.path, drives, action="trash")
            fm.info = {"item": item, "match": None, "junk": True, "details": "Sample clip · to the Trash"}
            return fm
        blockers.append("Sample clip: left alone (turn on junk clean-up to send it to the Trash)")
    elif item.error:
        blockers.append(item.error)
    elif m is None:
        blockers.append("No match found on TMDB: use Change match…")
    else:
        lib = library_dir(item.drive, config, m.kind)
        if lib is None:
            blockers.append(f"Choose a library folder for {item.drive.display_name} in Settings")
        else:
            dst = os.path.join(lib, library_relpath(m, item.guess.ext, family(item.drive.fstype)))
    fm = make_move(item.path, dst, drives)
    fm.blockers = blockers
    details = describe(m)
    if item.subtitles and config.move_subtitles:
        n = len({s.track for s in item.subtitles})
        details += f" · +{n} subtitle{'s' if n != 1 else ''}"
    fm.info = {"item": item, "match": m, "details": details,
               "confidence": m.confidence if m else 0, "unsure": bool(m and m.source == "tmdb" and m.confidence < SURE)}
    fm.checked = not blockers and not fm.info["unsure"]
    return fm


def _subtitle_moves(item: VideoItem, video: FileMove, drives: list[Drive]) -> list[FileMove]:
    moving = video.action == "move" and not video.blockers
    fam = family(video.dst_drive.fstype)
    names = name_subtitles(os.path.splitext(os.path.basename(video.dst))[0], item.subtitles)
    out = []
    for sub in item.subtitles:
        dst = os.path.join(os.path.dirname(video.dst), safe_name(names[sub.path], fam)) if moving else sub.path
        sm = make_move(sub.path, dst, drives)
        sm.blockers = [] if moving else ["Stays with its video"]
        sm.info = {"subtitle_of": item.path, "details": f"Subtitle · {sub.describe()}"}
        sm.checked = video.checked and moving
        out.append(sm)
    return out


def protected_dirs(roots: list[str], drives: list[Drive], config: Config) -> set[str]:
    """Folders never treated as a release folder or removed when empty."""
    home = os.path.expanduser("~")
    keep = {home, "/"} | {os.path.join(home, n) for n in
                          ("Downloads", "Videos", "Desktop", "Documents", "Music", "Pictures", "Public", "Templates")}
    for r in roots:
        while True:
            keep.add(r)
            parent = os.path.dirname(r)
            if parent == r:
                break
            r = parent
    for d in drives:
        keep.add(d.mountpoint)
        rel = config.library_roots.get(d.uuid)
        if rel is not None:
            lib = os.path.normpath(os.path.join(d.mountpoint, rel))
            keep |= {lib, os.path.join(lib, config.movies_folder), os.path.join(lib, config.tv_folder)}
    return {os.path.normpath(k) for k in keep}


def build_plan(items: list[VideoItem], drives: list[Drive], config: Config, found: FindResult | None = None,
               keep_ticks: dict[str, bool] | None = None) -> Plan:
    plan = Plan("rename", "Rename movies & TV")
    plan.meta = {"items": items, "found": found}
    for item in items:
        fm = _move_for(item, drives, config)
        plan.moves.append(fm)
        if config.move_subtitles and item.subtitles:
            plan.moves += _subtitle_moves(item, fm, drives)
    if found is not None and (config.clean_junk or config.remove_empty_folders):
        leaving = [m.src for m in plan.moves if "item" in m.info and not m.blockers]
        protected = protected_dirs(found.roots, drives, config)
        releases = release_folders(leaving, found.videos_by_dir, found.files_by_dir, protected)
        if config.clean_junk:
            taken = {m.src for m in plan.moves}
            for d, files in sorted(releases.items()):
                for f in sorted(files):
                    if f not in taken and is_junk(f, found.sizes.get(f, 0), False):
                        jm = make_move(f, f, drives, action="trash")
                        jm.info = {"junk": True, "release_dir": d, "details": "Junk · to the Trash"}
                        plan.moves.append(jm)
                        taken.add(f)
        if config.remove_empty_folders:
            dirs: set[str] = set()
            for d in releases:
                for k in found.files_by_dir:  # every folder below the release, incl. ones with only folders
                    while k.startswith(d + "/"):
                        dirs.add(k)
                        k = os.path.dirname(k)
                while d not in protected and os.path.dirname(d) != d:
                    dirs.add(d)
                    d = os.path.dirname(d)
            plan.cleanup_dirs = sorted(dirs - protected)
    if keep_ticks:
        for m in plan.moves:
            if m.src in keep_ticks and not m.blockers:
                m.checked = keep_ticks[m.src]
    return validate(plan)


def prepare_apply(plan: Plan) -> int:
    """Before applying: subtitles only move with their video, and a release folder's junk is
    only trashed if every video leaving that folder is going. Returns how many rows were dropped."""
    active = {m.src for m in plan.active()}
    dropped = 0
    for m in plan.moves:
        if not (m.checked and m.ok):
            continue
        if "subtitle_of" in m.info and m.info["subtitle_of"] not in active:
            m.checked = False
            dropped += 1
        elif m.info.get("release_dir"):
            d = m.info["release_dir"]
            videos = [v.src for v in plan.moves if "item" in v.info and (v.src.startswith(d + "/"))]
            if not videos or not all(v in active for v in videos):
                m.checked = False
                dropped += 1
    return dropped


def rematch(plan: Plan, row: int, chosen: MediaMatch, tmdb: TMDB | None, drives: list[Drive], config: Config,
            whole_show: bool = True) -> list[int]:
    """Use `chosen` for a row (and, for TV, every episode of the same parsed show). Returns changed rows."""
    picked: VideoItem = plan.moves[row].info["item"]
    chosen = replace(chosen, source="manual", confidence=100)
    changed = [picked]
    if whole_show and picked.guess.kind == "episode" and chosen.kind == "episode":
        changed = [mv.info["item"] for mv in plan.moves
                   if mv.info.get("item") and mv.info["item"].show_key == picked.show_key]
    season_cache: dict = {}
    for item in changed:
        if chosen.kind == "episode" and item.guess.kind != "episode":
            item.guess = replace(item.guess, kind="episode", season=item.guess.season or 1)
        if chosen.kind == "movie" and item.guess.kind == "episode":
            item.guess = replace(item.guess, kind="movie")
        item.error = ""
        item.match = for_item(chosen, item, tmdb, season_cache)
        item.match.source = "manual"
    rebuild(plan, drives, config, changed=changed)
    ids = {id(i) for i in changed}
    return [i for i, m in enumerate(plan.moves) if id(m.info.get("item")) in ids]


def rebuild(plan: Plan, drives: list[Drive], config: Config, changed: list[VideoItem] = ()) -> None:
    """Rebuild the plan in place (after a new match or an option change), keeping the user's ticks
    except on rows for `changed` items (and their subtitles), which become ticked."""
    fresh = {i.path for i in changed}
    keep = {m.src: m.checked for m in plan.moves
            if not (m.info.get("item") and m.info["item"].path in fresh) and m.info.get("subtitle_of") not in fresh}
    new = build_plan(plan.meta.get("items", []), drives, config, plan.meta.get("found"), keep)
    for m in new.moves:
        if m.src not in keep and not m.blockers:
            m.checked = True if (m.info.get("item") and m.info["item"].path in fresh) or \
                m.info.get("subtitle_of") in fresh else m.checked
    plan.moves, plan.cleanup_dirs, plan.meta = new.moves, new.cleanup_dirs, new.meta
