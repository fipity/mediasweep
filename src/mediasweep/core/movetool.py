"""'Move files to a folder': a small general tool built on the plan/executor engine.

Moves every file from a source folder into a target folder (same drive: rename;
other drive: copy, verify, then Trash the original), with names made safe for
the target drive. Also the simplest way to exercise the engine by hand.
"""

from __future__ import annotations

import os
import stat

from .drives import Drive, drive_for_path
from .fsnames import family, name_key, numbered, safe_name, safe_relpath
from .plan import Plan, make_move, validate
from .scanner import ALWAYS_SKIP_DIRS


def build_move_plan(source: str, target: str, drives: list[Drive], include_subfolders: bool = True,
                    keep_structure: bool = True) -> Plan:
    source, target = os.path.abspath(source), os.path.abspath(target)
    dst_drive = drive_for_path(target, drives)
    fam = family(dst_drive.fstype) if dst_drive else "posix"
    plan = Plan("move", f"Move files from {os.path.basename(source) or source} to "
                        f"{os.path.basename(target) or target}")
    used: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in ALWAYS_SKIP_DIRS and not d.startswith(".Trash")
            and os.path.join(dirpath, d) != target                      # never walk into the target
            and not os.path.islink(os.path.join(dirpath, d))
        ) if include_subfolders else []
        for name in sorted(filenames):
            src = os.path.join(dirpath, name)
            try:
                if not stat.S_ISREG(os.lstat(src).st_mode):
                    continue
            except OSError:
                continue
            if keep_structure:
                rel = safe_relpath(os.path.relpath(src, source), fam)
            else:
                rel = safe_name(name, fam)
                n = 2
                base = rel
                while name_key(rel, fam) in used:
                    rel = numbered(base, n)
                    n += 1
            used.add(name_key(rel, fam))
            plan.moves.append(make_move(src, os.path.join(target, rel), drives))
    return validate(plan)
