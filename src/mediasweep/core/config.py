"""User settings, stored as TOML in ~/.config/mediasweep/config.toml (mode 0600).

The TMDB key and the OpenSubtitles key/login live here (or in the TMDB_API_KEY environment variable / a dev
.env file), never in the repository.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import tomli_w

from . import paths

DEFAULT_EXCLUDES = [
    # Folder names skipped anywhere
    "**/.git",
    "**/node_modules",
    "**/.cache",
    "**/.venv",
    "**/__pycache__",
    # System folders, so ticking the internal disk means "my files", not the OS
    "/usr", "/var", "/etc", "/opt", "/snap", "/boot", "/srv", "/root", "/tmp",
    "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/cdrom", "/swap.img",
]

# scan_roots entries are either an absolute folder path or "drive:<UUID>",
# so a ticked USB stick stays ticked even if it mounts at a different path.
DRIVE_PREFIX = "drive:"


@dataclass
class Config:
    # Scanning
    scan_roots: list[str] = field(default_factory=list)  # absolute paths the user ticked
    excluded: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDES))
    min_file_size: int = 1  # bytes; empty files are never treated as duplicates
    # Duplicates
    default_keep_rule: str = "oldest"
    preferred_drive_uuid: str = ""
    # Movie & TV renamer
    tmdb_api_key: str = ""
    metadata_language: str = "en-AU"
    # drive UUID -> library folder on that drive (path relative to the drive, "" = drive root)
    library_roots: dict[str, str] = field(default_factory=dict)
    movies_folder: str = "Movies"
    tv_folder: str = "TV Shows"
    move_subtitles: bool = True        # subtitles move and are renamed with their video
    remove_empty_folders: bool = True  # remove release folders left empty (undoable)
    clean_junk: bool = False           # .nfo/.txt/.url/.exe/samples in release folders -> Trash
    # Subtitles from OpenSubtitles.com, embedded into the video file
    opensubtitles_api_key: str = ""
    opensubtitles_username: str = ""
    opensubtitles_password: str = ""   # config.toml is 0600; leave empty to use OPENSUBTITLES_PASSWORD
    subtitle_languages: list[str] = field(default_factory=lambda: ["en"])  # ISO 639-1, e.g. ["en", "fr"]
    subtitle_hearing_impaired: bool = False  # prefer SDH subtitles (sound descriptions)
    # Photo & video sorter
    photo_library_drive: str = ""      # drive UUID of the photo library folder
    photo_library_rel: str = ""        # its path relative to that drive
    event_gap_hours: float = 6.0
    event_distance_km: float = 5.0
    home_area: dict = field(default_factory=dict)  # {"name", "lat", "lon", "radius_km"}; empty = not set
    # Your own names for groups of places, e.g. {"name": "Phillip Island", "places": [{"name": "Cowes",
    # "lat": .., "lon": ..}, ...]}: photos in any of those places get the area's name.
    area_names: list[dict] = field(default_factory=list)
    photo_skip_duplicates: bool = True  # exact copies (of the library or each other) are left where they are
    map_tiles_online: bool = False      # OpenStreetMap tiles: opt-in, the tile server sees the viewed area
    # Duplicates: extra searches run with "Scan for duplicates"
    find_similar_photos: bool = True
    # Empty folders
    empty_folders_leftovers: bool = True   # folders with only desktop.ini/Thumbs.db/.DS_Store count as empty
    find_movie_versions: bool = True
    find_similar_videos: bool = False  # needs ffmpeg; the first scan of many videos is slow (then cached)
    similarity_threshold: int = 8      # dHash bits (of 64) that may differ for photos to count as similar
    # Look ---------------------------------------------------------------------
    ui_theme: str = "system"           # "system" (follow Ubuntu's light/dark setting), "light" or "dark"

    @classmethod
    def path(cls) -> Path:
        return paths.config_dir() / "config.toml"

    @classmethod
    def load(cls) -> "Config":
        cfg = cls()
        p = cls.path()
        if p.exists():
            with p.open("rb") as fh:
                raw = tomllib.load(fh)
            known = {f.name for f in fields(cls)}
            for k, v in raw.items():
                if k in known:
                    setattr(cfg, k, v)
        return cfg

    def tmdb_key(self) -> str:
        """The key from Settings, else TMDB_API_KEY from the environment or a dev .env.
        (An environment key is used but never written into config.toml.)"""
        return self.tmdb_api_key or os.environ.get("TMDB_API_KEY") or _dotenv().get("TMDB_API_KEY", "")

    def opensubs_key(self) -> str:
        return self.opensubtitles_api_key or _env("OPENSUBTITLES_API_KEY")

    def opensubs_user(self) -> str:
        return self.opensubtitles_username or _env("OPENSUBTITLES_USERNAME")

    def opensubs_password(self) -> str:
        return self.opensubtitles_password or _env("OPENSUBTITLES_PASSWORD")

    def save(self) -> None:
        p = self.path()
        paths.ensure(p.parent)
        data = asdict(self)
        tmp = p.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            tomli_w.dump(data, fh)
        os.replace(tmp, p)
        os.chmod(p, 0o600)


def _env(name: str) -> str:
    return os.environ.get(name) or _dotenv().get(name, "")


def _dotenv() -> dict[str, str]:
    """Read a development .env in the current directory, if any."""
    out: dict[str, str] = {}
    p = Path.cwd() / ".env"
    if not p.is_file():
        return out
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out
