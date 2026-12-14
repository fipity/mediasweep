"""Work out what a video file is from its name (and its folder's name).

Uses guessit. Personal camera/phone videos (VID_..., PXL_..., GOPR..., dates)
are recognised and left for the photo & video sorter.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

VIDEO_EXTS = {
    ".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".mpg", ".mpeg", ".ts", ".m2ts",
    ".webm", ".flv", ".ogm", ".divx", ".vob", ".3gp", ".mts",
}

# Names cameras and phones give videos; these are personal footage, not movies.
_PERSONAL = re.compile(
    r"""^(
        (VID|PXL|IMG|MVI|MOV|DSC|DSCF|DJI|GOPR|GH\d\d|GX\d\d|MAH|CIMG|MVIMG|VideoCapture)[-_ ]?\d.*
      | (Screen[-_ ]?Recording|Screencast|Screenrecorder|signal|WhatsApp[ _]Video)\b.*
      | P\d{7}\.\w+                 # Panasonic P1000123.MP4
      | C\d{4}\.(mp4|mxf)            # Sony C0001.MP4
      | \d{8}[-_ ]\d{6}.*            # 20241225_101010.mp4
      | \d{4}-\d{2}-\d{2}[ _]\d.*    # 2024-12-25 10.10.10.mp4
      | \d{5,}\.(mts|m2ts|mov|mp4)    # camcorder 00012.MTS
    )$""",
    re.I | re.X,
)


@dataclass
class MediaGuess:
    kind: str                    # "movie", "episode" or "personal"
    title: str = ""
    year: int | None = None
    season: int | None = None
    episodes: list[int] = field(default_factory=list)
    episode_title: str = ""
    alt_title: str = ""
    part: int | None = None      # CD1 / Part 2
    country: str = ""            # e.g. "US" for "The Office US"
    is_sample: bool = False
    ext: str = ""

    @property
    def search_titles(self) -> list[str]:
        out = [self.title]
        if self.alt_title and self.kind == "movie":
            out.insert(0, f"{self.title} {self.alt_title}")
        return [t for t in out if t]


# Extensions other files also use: ".ts" is TypeScript source far more often than an
# MPEG transport stream. These count as video only if the content says so.
# (offset of the first 0x47 sync byte, packet size)
_SNIFF = {".ts": (0, 188), ".m2ts": (4, 192), ".mts": (4, 192)}


def is_video(path: str) -> bool:
    ext = os.path.splitext(path)[1].lower()
    if ext not in VIDEO_EXTS:
        return False
    if ext in _SNIFF:
        return _looks_like_transport_stream(path, *_SNIFF[ext])
    return True


def _looks_like_transport_stream(path: str, first: int, size: int) -> bool:
    """Read-only check for MPEG-TS sync bytes in the first three packets."""
    try:
        with open(path, "rb") as f:
            head = f.read(first + 2 * size + 1)
    except OSError:
        return False
    return len(head) > first + 2 * size and all(head[first + k * size] == 0x47 for k in range(3))


def is_personal_video(name: str) -> bool:
    return bool(_PERSONAL.match(name))


def parse(path: str) -> MediaGuess:
    """Parse a video path. Uses the parent folder name too, which often holds the
    proper title for files named like '01.mkv' or 'movie.mkv'."""
    from guessit import guessit

    name = os.path.basename(path)
    ext = os.path.splitext(name)[1].lower()
    if is_personal_video(name):
        return MediaGuess(kind="personal", ext=ext)

    parts = path.replace("\\", "/").split("/")
    context = "/".join(parts[-3:]) if len(parts) >= 3 else "/".join(parts)
    g = guessit(context)
    kind = "episode" if g.get("type") == "episode" and g.get("episode") is not None else "movie"
    episodes = g.get("episode")
    if isinstance(episodes, int):
        episodes = [episodes]
    other = g.get("other") or []
    if isinstance(other, str):
        other = [other]
    part = g.get("part") or g.get("cd")
    if isinstance(part, list):
        part = part[0]
    season = g.get("season")
    if isinstance(season, list):
        season = season[0]
    country = g.get("country")
    title = g.get("title") or ""
    if isinstance(title, list):
        title = " ".join(title)
    alt = g.get("alternative_title") or ""
    if isinstance(alt, list):
        alt = " ".join(alt)
    ep_title = g.get("episode_title") or ""
    if isinstance(ep_title, list):
        ep_title = " ".join(ep_title)
    year = g.get("year")
    if isinstance(year, list):
        year = year[0]
    return MediaGuess(
        kind=kind,
        title=str(title).strip(),
        year=year,
        season=(season if season is not None else (1 if kind == "episode" else None)),
        episodes=sorted(episodes or []),
        episode_title=str(ep_title),
        alt_title=str(alt),
        part=part,
        country=getattr(country, "alpha2", "") or "",
        is_sample="Sample" in other or re.search(r"(^|[-_. ])sample([-_. ]|$)", name, re.I) is not None,
        ext=ext,
    )
