"""Plex / Jellyfin library names.

Movies: Movie Title (Year)/Movie Title (Year).ext
        Movie Title (Year)/Movie Title (Year) - pt1.ext        (multi-part)
TV:     Show Title (Year)/Season 01/Show Title (Year) - S01E01 - Episode Title.ext
        ... - S01E01-E02 - Title One & Title Two.ext            (multi-episode)
Specials go in "Season 00".

Every component is passed through fsnames.safe_name for the target drive, so
"Mission: Impossible" becomes "Mission - Impossible" on FAT/exFAT/NTFS.
Naming is a function of (MediaMatch, ext) so custom templates can slot in later.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..fsnames import safe_name


@dataclass
class MediaMatch:
    kind: str                  # "movie" or "episode"
    title: str                 # movie or show title (from TMDB, or parsed)
    year: int | None = None
    tmdb_id: int | None = None
    season: int | None = None
    episodes: list[int] = field(default_factory=list)
    episode_titles: list[str] = field(default_factory=list)
    part: int | None = None
    poster_path: str | None = None
    poster_file: str | None = None  # local cached copy, filled in by the UI/worker
    confidence: int = 0        # 0-100
    source: str = "tmdb"       # "tmdb", "manual" or "parsed"


def display_title(title: str, year: int | None) -> str:
    return f"{title} ({year})" if year else title


def episode_code(season: int, episodes: list[int]) -> str:
    if not episodes:
        return f"S{season:02d}"
    code = f"S{season:02d}E{episodes[0]:02d}"
    if len(episodes) > 1:
        code += f"-E{episodes[-1]:02d}"
    return code


def episode_title_text(titles: list[str]) -> str:
    titles = [t for t in titles if t]
    if not titles:
        return ""
    unique = list(dict.fromkeys(titles))
    if len(unique) <= 2:
        return " & ".join(unique)
    return unique[0]


def library_relpath(m: MediaMatch, ext: str, fam: str) -> str:
    """Path relative to the Movies/TV library folder."""
    base = display_title(m.title, m.year)
    if m.kind == "movie":
        name = base + (f" - pt{m.part}" if m.part else "")
        return f"{safe_name(base, fam)}/{safe_name(name + ext, fam)}"
    season = m.season if m.season is not None else 1
    ep = episode_title_text(m.episode_titles)
    name = f"{base} - {episode_code(season, m.episodes)}" + (f" - {ep}" if ep else "")
    return f"{safe_name(base, fam)}/{safe_name(f'Season {season:02d}', fam)}/{safe_name(name + ext, fam)}"
