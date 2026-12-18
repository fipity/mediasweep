"""Remembered window state (size, page, which view of each tool, last Files folders, welcome seen) in
~/.config/mediasweep/ui-state.json, 0600. Only the app's own settings: never file lists or scan results."""

from __future__ import annotations

import json
import os

from ..core import paths
from ..core import applog

FILE = "ui-state.json"


def path() -> str:
    return str(paths.config_dir() / FILE)


def load() -> dict:
    try:
        with open(path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        applog.warn("The remembered window state couldn't be read; starting fresh", once="ui-state-load")
        return {}


def save(state: dict) -> None:
    paths.ensure(paths.config_dir())
    tmp = path() + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, path())
