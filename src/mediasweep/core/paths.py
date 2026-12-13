"""Where mediasweep keeps its own files (XDG base directories).

Nothing here ever points at a drive being scanned: scans are read-only and all
state lives in the user's home.
"""

from __future__ import annotations

import os
from pathlib import Path

APP = "mediasweep"


def _xdg(env: str, default: str) -> Path:
    value = os.environ.get(env)
    base = Path(value) if value and os.path.isabs(value) else Path.home() / default
    return base / APP


def config_dir() -> Path:
    override = os.environ.get("MEDIASWEEP_CONFIG_DIR")
    return Path(override) if override else _xdg("XDG_CONFIG_HOME", ".config")


def cache_dir() -> Path:
    override = os.environ.get("MEDIASWEEP_CACHE_DIR")
    return Path(override) if override else _xdg("XDG_CACHE_HOME", ".cache")


def data_dir() -> Path:
    override = os.environ.get("MEDIASWEEP_DATA_DIR")
    return Path(override) if override else _xdg("XDG_DATA_HOME", ".local/share")


def ensure(path: Path, mode: int = 0o700) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=mode)
    return path
