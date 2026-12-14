""""Keep one" rules and the never-select-every-copy guard.

The guard lives here, in core, so neither the UI nor a future CLI can bypass it:
a selection for trashing is only valid if at least one copy in the group stays
unselected AND sits on a drive that is still present (not stale).
"""

from __future__ import annotations

from collections.abc import Iterable

from .exact import DupFile, DupGroup

KEEP_RULES = {
    "best": "Keep the best quality",
    "newest": "Keep the newest",
    "oldest": "Keep the oldest",
    "shortest_path": "Keep the shortest path",
    "drive": "Keep the copy on a chosen drive",
}


class LastCopyError(ValueError):
    """Raised when a selection would trash every available copy in a group."""


def _tiebreak(f: DupFile) -> tuple[int, str]:
    return (len(f.path), f.path)


def choose_keeper(group: DupGroup, rule: str, preferred_drive: str = "",
                  stale: Iterable[str] = ()) -> DupFile:
    stale = set(stale)
    available = [f for f in group.files if f.entry.drive_uuid not in stale]
    if not available:
        raise LastCopyError("No copy in this group is on a connected drive")
    if rule == "best":  # largest picture / best video, then biggest file, then shortest path
        return min(available, key=lambda f: (tuple(-q for q in f.quality), -f.entry.size, *_tiebreak(f)))
    if rule == "newest":
        return min(available, key=lambda f: (-f.entry.mtime_ns, *_tiebreak(f)))
    if rule == "oldest":
        return min(available, key=lambda f: (f.entry.mtime_ns, *_tiebreak(f)))
    if rule == "shortest_path":
        # Judged on the path inside its drive (fewest folders, then fewest characters),
        # so a USB mount point like /media/<user>/<label> doesn't count against it.
        return min(available, key=lambda f: (f.entry.relpath.count("/"), len(f.entry.relpath), f.path))
    if rule == "drive":
        on_drive = [f for f in available if f.entry.drive_uuid == preferred_drive]
        return min(on_drive or available, key=_tiebreak)
    raise ValueError(f"Unknown keep rule: {rule}")


def apply_rule(groups: Iterable[DupGroup], rule: str, preferred_drive: str = "",
               stale: Iterable[str] = ()) -> set[str]:
    """Paths to select for trashing: everything except one keeper per group (stale copies are never selected)."""
    stale = set(stale)
    selected: set[str] = set()
    for g in groups:
        if not g.auto_ok:  # e.g. different cuts of a movie: the user decides
            continue
        try:
            keeper = choose_keeper(g, rule, preferred_drive, stale)
        except LastCopyError:
            continue
        for f in g.files:
            if f is not keeper and f.entry.drive_uuid not in stale:
                selected.add(f.path)
    return selected


def kept_available(group: DupGroup, selected: set[str], stale: Iterable[str] = ()) -> list[DupFile]:
    stale = set(stale)
    return [f for f in group.files if f.path not in selected and f.entry.drive_uuid not in stale]


def validate_selection(group: DupGroup, selected: set[str], stale: Iterable[str] = ()) -> None:
    stale = set(stale)
    for f in group.files:
        if f.path in selected and f.entry.drive_uuid in stale:
            raise LastCopyError(f"{f.path} is on a drive that is no longer connected")
    if not kept_available(group, selected, stale):
        raise LastCopyError("At least one copy in each group must be kept on a connected drive")


def can_select(group: DupGroup, selected: set[str], path: str, stale: Iterable[str] = ()) -> bool:
    """Would ticking `path` still leave a valid selection?"""
    try:
        validate_selection(group, selected | {path}, stale)
    except LastCopyError:
        return False
    return True
