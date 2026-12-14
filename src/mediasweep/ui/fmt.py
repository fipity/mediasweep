"""Small formatting helpers for the UI."""

from __future__ import annotations

import datetime as dt
import os


def human_size(n: int | None) -> str:
    if n is None:
        return "?"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1000 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1000
    return f"{n} B"


def short_home(path: str) -> str:
    """~/Pictures instead of /home/you/Pictures."""
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def human_time(mtime_ns: int) -> str:
    return dt.datetime.fromtimestamp(mtime_ns / 1e9).strftime("%Y-%m-%d %H:%M")


def fs_label(fstype: str) -> str:
    f = fstype.lower()
    return {"vfat": "FAT32", "exfat": "exFAT", "ntfs": "NTFS", "ntfs3": "NTFS", "fuseblk": "NTFS"}.get(f, f)


def ago(ts: float, now: float | None = None) -> str:
    """'just now', '5 min ago', '3 hours ago', 'yesterday', '4 days ago', or the date."""
    import time

    secs = max(0.0, (time.time() if now is None else now) - ts)
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{int(secs // 60)} min ago"
    if secs < 86400:
        h = int(secs // 3600)
        return f"{h} hour{'s' if h != 1 else ''} ago"
    days = int(secs // 86400)
    if days == 1:
        return "yesterday"
    if days < 14:
        return f"{days} days ago"
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
