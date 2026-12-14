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
from ..fsnames import family
from ..plan import FileMove, Plan, make_move, validate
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

    @property
    def show_key(self) -> tuple:
        return (self.guess.kind, norm(self.guess.title), self.guess.year, self.guess.country)


@dataclass
class FindResult:
    items: list[VideoItem] = field(default_factory=list)
    personal: list[str] = field(default_factory=list)  # camera/phone videos, left for the sorter
    stale_drives: set[str] = field(default_factory=set)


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
    res = scan(roots, drives, excludes, control, progress, min_size=1)
    by_uuid = {d.uuid: d for d in drives}
    out = FindResult(stale_drives=set(res.stale_drives))
    for e in res.entries:
        if skip_for_renamer(e.path) or not is_video(e.path):
            continue
        g = parse(e.relpath)
        if g.kind == "personal":
            out.personal.append(e.path)
            continue
        out.items.append(VideoItem(e.path, by_uuid[e.drive_uuid], g))
    out.items.sort(key=lambda i: i.path)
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
        blockers.append("Sample clip: left alone (junk clean-up comes in Phase 5)")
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
    fm.info = {"item": item, "match": m, "details": describe(m),
               "confidence": m.confidence if m else 0, "unsure": bool(m and m.source == "tmdb" and m.confidence < SURE)}
    fm.checked = not blockers and not fm.info["unsure"]
    return fm


def build_plan(items: list[VideoItem], drives: list[Drive], config: Config) -> Plan:
    plan = Plan("rename", "Rename movies & TV")
    plan.moves = [_move_for(i, drives, config) for i in items]
    return validate(plan)


def rematch(plan: Plan, row: int, chosen: MediaMatch, tmdb: TMDB | None, drives: list[Drive], config: Config,
            whole_show: bool = True) -> list[int]:
    """Use `chosen` for a row (and, for TV, every episode of the same parsed show). Returns changed rows."""
    picked: VideoItem = plan.moves[row].info["item"]
    chosen = replace(chosen, source="manual", confidence=100)
    rows = [row]
    if whole_show and picked.guess.kind == "episode" and chosen.kind == "episode":
        rows = [i for i, mv in enumerate(plan.moves)
                if mv.info.get("item") and mv.info["item"].show_key == picked.show_key]
    season_cache: dict = {}
    for i in rows:
        item: VideoItem = plan.moves[i].info["item"]
        if chosen.kind == "episode" and item.guess.kind != "episode":
            item.guess = replace(item.guess, kind="episode", season=item.guess.season or 1)
        if chosen.kind == "movie" and item.guess.kind == "episode":
            item.guess = replace(item.guess, kind="movie")
        item.error = ""
        item.match = for_item(chosen, item, tmdb, season_cache)
        item.match.source = "manual"
        plan.moves[i] = _move_for(item, drives, config)
        plan.moves[i].checked = not plan.moves[i].blockers
    validate(plan)
    return rows
