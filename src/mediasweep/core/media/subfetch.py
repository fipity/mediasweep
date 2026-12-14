"""Find subtitles for movies/episodes and build an "embed subtitles" Plan. No Qt.

For each video and each wanted language that the video doesn't already carry inside:
1. a subtitle file you already have next to it (Movie.en.srt, Subs/...) is embedded as is;
2. otherwise OpenSubtitles is searched: the file's fingerprint first (an exact match for this
   release, so it's in sync), then the TMDB id (if a TMDB key is set) or the title and year.

Nothing is downloaded while previewing: download_for_apply() fetches only the ticked rows,
just before the executor embeds them (each download counts against the daily quota).
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .. import paths
from ..drives import Drive
from ..plan import Plan, UnknownDrive, make_move, validate
from ..scanner import ScanControl
from . import embed
from .opensubs import Candidate, OpenSubsAuthError, OpenSubsError, OpenSubtitles, QuotaReached, movie_hash
from .match import norm

LOCAL_EXTS = {".srt", ".ass", ".ssa", ".vtt"}


@dataclass
class SubChoice:
    lang: str                  # ISO 639-1 ("en"), or e.g. "pt-BR"
    source: str                # "local" or "opensubtitles"
    match: str                 # "local", "exact" (this very file), "id" (same movie on TMDB), "title"
    path: str = ""             # local subtitle, or the downloaded file once fetched
    file_id: int = 0
    release: str = ""
    downloads: int = 0
    hi: bool = False
    forced: bool = False

    @property
    def sure(self) -> bool:
        return self.match in ("local", "exact", "id", "title")

    def describe(self) -> str:
        name = embed.lang_name(self.lang)
        if self.hi:
            name += " (SDH)"
        if self.forced:
            name += " (forced)"
        if self.match == "local":
            return f"{name}: your {os.path.basename(self.path)}"
        how = {"exact": "made for this exact file", "id": "same movie", "title": "same title & year",
               "guess": "title only, check sync"}[self.match]
        return f"{name}: {how} · {self.release or 'OpenSubtitles'} ({self.downloads:,} downloads)"


@dataclass
class FindStats:
    videos: int = 0
    already: int = 0            # had every wanted language inside already
    unreadable: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _is_ok(c: Candidate) -> bool:
    return c.files == 1 and not c.machine_translated


def _release_score(c: Candidate, video: str) -> int:
    """Shared words between the subtitle's release name and the video file name."""
    words = set(re.split(r"[\W_]+", os.path.basename(video).lower())) - {"", "mkv", "mp4", "avi"}
    rel = set(re.split(r"[\W_]+", (c.release or c.file_name).lower())) - {""}
    return len(words & rel)


def pick(cands: list[Candidate], lang: str, video: str, want_hi: bool) -> Candidate | None:
    pool = [c for c in cands if c.language.lower() == lang.lower() and _is_ok(c) and not c.foreign_parts_only]
    if not pool:
        return None
    return max(pool, key=lambda c: (c.moviehash_match, c.hearing_impaired == want_hi, c.from_trusted,
                                    _release_score(c, video), c.downloads))


def _criteria(item, use_id: bool) -> dict:
    g = item.guess
    m = item.match
    episode = g.kind == "episode" and g.episodes
    crit: dict = {"type": "episode" if episode else "movie"}
    if episode:
        crit["season_number"] = g.season if g.season is not None else 1
        crit["episode_number"] = g.episodes[0]
    if use_id and m is not None and m.tmdb_id and m.source in ("tmdb", "manual"):
        crit["parent_tmdb_id" if episode else "tmdb_id"] = m.tmdb_id
    else:
        crit["query"] = (m.title if m else g.title) or g.title
        year = (m.year if m else None) or g.year
        if year and not episode:
            crit["year"] = year
    return crit


def _same_title(c: Candidate, item) -> bool:
    g = item.guess
    title = item.match.title if item.match else g.title
    year = (item.match.year if item.match else None) or g.year
    if norm(c.title) != norm(title or ""):
        return False
    if g.kind == "episode":
        return c.season == (g.season if g.season is not None else 1) and bool(g.episodes) and c.episode == g.episodes[0]
    return bool(year) and c.year == year


def find_for(item, langs: list[str], client: OpenSubtitles | None, want_hi: bool,
             existing: set[str]) -> tuple[list[SubChoice], list[str]]:
    """The subtitles to add to one video, and the languages nothing was found for."""
    out: list[SubChoice] = []
    todo = [lang for lang in langs if lang.split("-")[0].lower() not in existing]
    # 1. subtitle files already next to the video
    for lang in list(todo):
        for s in item.subtitles:
            if s.lang and s.lang.lower() == lang.split("-")[0].lower() and \
                    os.path.splitext(s.path)[1].lower() in LOCAL_EXTS:
                out.append(SubChoice(lang, "local", "local", path=s.path, hi=s.sdh, forced=s.forced))
                todo.remove(lang)
                break
    if not todo or client is None:
        return out, todo
    # 2. OpenSubtitles: the file's fingerprint together with the id/title, then id/title alone
    use_id = item.match is not None and item.match.source in ("tmdb", "manual") and bool(item.match.tmdb_id)
    crit = _criteria(item, use_id)
    h = movie_hash(item.path)
    cands = client.search(todo, **(dict(crit, moviehash=h) if h else crit))
    missing = []
    for lang in todo:
        c = pick(cands, lang, item.path, want_hi)
        if c is None and h:
            cands += client.search([lang], **crit)
            c = pick(cands, lang, item.path, want_hi)
        if c is None:
            missing.append(lang)
            continue
        if c.moviehash_match:
            how = "exact"
        elif use_id:
            how = "id"
        elif _same_title(c, item):
            how = "title"
        else:
            how = "guess"
        out.append(SubChoice(lang, "opensubtitles", how, file_id=c.file_id, release=c.release,
                             downloads=c.downloads, hi=c.hearing_impaired, forced=c.foreign_parts_only))
    return out, missing


def build_plan(items, drives: list[Drive], langs: list[str], client: OpenSubtitles | None, want_hi: bool = False,
               control: ScanControl | None = None,
               progress: Callable[[int, int, str], None] | None = None,
               free_space: Callable[[Drive], int | None] | None = None) -> tuple[Plan, FindStats]:
    control = control or ScanControl()
    plan = Plan("subtitles", "Embed subtitles")
    stats = FindStats()
    todo = [i for i in items if not i.guess.is_sample]
    stats.videos = len(todo)
    for n, item in enumerate(todo):
        control.checkpoint()
        if progress:
            progress(n, len(todo), item.path)
        try:
            info = embed.streams(item.path)
        except OSError as exc:
            stats.unreadable.append(f"{os.path.basename(item.path)}: {exc.strerror or exc}")
            continue
        existing = embed.subtitle_langs(info)
        if all(lang.split("-")[0].lower() in existing for lang in langs):
            stats.already += 1
            continue
        try:
            choices, missing = find_for(item, langs, client, want_hi, existing)
        except OpenSubsAuthError:
            raise
        except OpenSubsError as exc:
            choices, missing = [], []
            stats.errors.append(f"{os.path.basename(item.path)}: {exc}")
        dst = embed.target_path(item.path)
        try:
            fm = make_move(item.path, dst, drives, action="remux")
        except UnknownDrive:
            continue
        fm.info = {"choices": choices, "missing": missing, "item": item,
                   "existing": sorted(existing)}
        if not choices:
            fm.blockers = ["No " + " or ".join(embed.lang_name(x) for x in missing or langs)
                           + " subtitles found" + ("" if client else " (add your OpenSubtitles key in Settings)")]
        fm.checked = bool(choices) and all(c.sure for c in choices)
        plan.moves.append(fm)
    if free_space is not None:
        validate(plan, free_space=free_space)
    else:
        validate(plan)
    return plan, stats


def downloads_needed(plan: Plan) -> int:
    return sum(1 for m in plan.active() for c in m.info.get("choices", []) if c.source == "opensubtitles"
               and not c.path)


def to_utf8(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("cp1252", errors="replace")


def _store(text: str, name: str) -> str:
    d = paths.ensure(paths.cache_dir() / "subtitles")
    out = os.path.join(d, name)
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text.replace("\r\n", "\n"))
    return out


def download_for_apply(plan: Plan, client: OpenSubtitles | None, control: ScanControl | None = None,
                       progress: Callable[[int, int, str], None] | None = None) -> list[tuple[str, str]]:
    """Fetch the ticked rows' subtitles (and copy local ones as UTF-8) into the cache, then set each
    row's info["embed"]. Rows left with nothing to add are unticked. Returns (video, why) notes."""
    control = control or ScanControl()
    notes: list[tuple[str, str]] = []
    active = plan.active()
    quota: QuotaReached | None = None
    for n, m in enumerate(active):
        control.checkpoint()
        if progress:
            progress(n, len(active), m.src)
        ready = []
        for c in m.info.get("choices", []):
            try:
                if c.source == "local":
                    with open(c.path, "rb") as fh:
                        text = to_utf8(fh.read())
                    ext = os.path.splitext(c.path)[1].lower()
                    key = hashlib.sha1(f"{c.path}\0{os.path.getmtime(c.path)}".encode()).hexdigest()[:16]
                    path = _store(text, f"local-{key}{ext}")
                else:
                    if quota is not None:
                        raise quota
                    if not c.path:
                        if client is None:
                            raise OpenSubsAuthError("No OpenSubtitles key set")
                        data, _left = client.download(c.file_id)
                        text = to_utf8(data)
                        if "-->" not in text:
                            raise OpenSubsError("the download isn't a subtitle file")
                        c.path = _store(text, f"os-{c.file_id}.srt")
                    path = c.path
            except QuotaReached as exc:
                quota = exc
                notes.append((m.src, f"{embed.lang_name(c.lang)} not downloaded: daily OpenSubtitles limit reached"
                              + (f" (resets {exc.reset})" if exc.reset else "")))
                continue
            except (OSError, OpenSubsError) as exc:
                why = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
                notes.append((m.src, f"{embed.lang_name(c.lang)} skipped: {why}"))
                continue
            title = embed.lang_name(c.lang) + (" (SDH)" if c.hi else "") + (" (forced)" if c.forced else "")
            ready.append({"path": path, "lang": c.lang, "title": title, "forced": c.forced, "hi": c.hi})
        m.info["embed"] = ready
        if not ready:
            m.checked = False
    return notes
