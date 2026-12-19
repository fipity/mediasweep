"""Space: the confirmation before ticked folders and files go to the Trash. Cancel is the default."""

from __future__ import annotations

import os

from PySide6.QtWidgets import QDialog, QHBoxLayout, QVBoxLayout

from ..core import applog, space
from ..core.dupes.trash_runner import trash_size
from ..core.plan import Plan
from ..core.trash import Trasher
from . import widgets
from .fmt import human_size


def plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def drive_space(drive) -> tuple[int | None, int]:
    """(free now, bytes already in that drive's Trash). Read-only."""
    held = 0
    try:
        held = trash_size(Trasher().location_for(drive.mountpoint).trash_dir) or 0
    except OSError as exc:   # no Trash there yet, or it can't be read: count nothing extra
        applog.warn("Couldn't measure the Trash on %s: %s", drive.display_name, exc, once="space-trash-size")
    return drive.free_bytes(), held


def free_words(drive, freed: int, held: int, free_now: int | None) -> str:
    if free_now is None:
        return f"{drive.display_name}: {human_size(freed)} comes back once the Trash is emptied"
    return (f"{drive.display_name}: {human_size(free_now)} free now → {human_size(free_now + held + freed)} "
            "once the Trash is emptied")


class ConfirmSpaceDialog(QDialog):
    def __init__(self, plan: Plan, result: space.SpaceResult, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Move to the Trash")
        self.setMinimumWidth(520)
        rows = plan.active()
        paths = [m.src for m in rows]
        total = result.freed_bytes(paths)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.addWidget(widgets.label(f"Move {plural(len(rows), 'item')} ({human_size(total)}) to the Trash?",
                                    "heading", wrap=True))
        by_drive: dict[str, list] = {}
        for m in rows:
            by_drive.setdefault(m.src_drive.uuid, []).append(m)
        for ms in by_drive.values():
            drive = ms[0].src_drive
            mine = [m.src for m in ms]
            freed = result.freed_bytes(mine)
            biggest = []
            for m in ms:
                hit = result.find(m.src)
                if isinstance(hit, space.Folder):
                    biggest += [(f.size, os.path.basename(f.path)) for f in result.biggest_files(hit.id, 5)]
                    for c in result.children(hit.id)[:5]:
                        biggest.append((c.bytes, c.name + "/"))
                elif hit is not None:
                    biggest.append((hit.size, os.path.basename(hit.path)))
            biggest.sort(reverse=True)
            lines = [f"<b>{drive.display_name}</b>: {plural(len(ms), 'item')}, {human_size(freed)}"]
            if biggest:
                lines.append("Biggest inside: " + ", ".join(f"{n} ({human_size(s)})" for s, n in biggest[:5]))
            free_now, held = result.space.get(drive.uuid, (drive.free_bytes(), 0))
            lines.append(free_words(drive, freed, held, free_now) + ".")
            lay.addWidget(widgets.label("<br>".join(lines), "", wrap=True))
        only = result.only_copy_bytes(paths)
        words = [result.copies.scan_words(d[0].src_drive) for d in by_drive.values()] if result.copies else []
        words = [w for w in words if w]
        if only and words:
            lay.addWidget(widgets.label(f"<b>{human_size(only)} of this has no copy found</b> in {words[0]}. Make "
                                        "sure you don't need it.", "trash", wrap=True))
        elif not words:
            lay.addWidget(widgets.label("There's no duplicate scan of this drive, so mediasweep can't tell which "
                                        "of these have a copy elsewhere.", "muted", wrap=True))
        unreadable = sum(f.unreadable for m in rows if isinstance(f := result.find(m.src), space.Folder))
        if unreadable:
            lay.addWidget(widgets.label(f"{plural(unreadable, 'folder')} inside couldn't be read; "
                                        f"{'it goes' if unreadable == 1 else 'they go'} to the Trash too.",
                                        "review", wrap=True))
        left = [m for m in plan.moves if m.checked and m.problems]
        if left:
            lay.addWidget(widgets.label(f"{plural(len(left), 'item')} will be left alone: " + "; ".join(
                f"{os.path.basename(m.src)}: {m.problems[0]}" for m in left[:5]), "review", wrap=True))
        lay.addWidget(widgets.label("Nothing is deleted: it all goes to the drive's own Trash and can be put back "
                                    "from History.", "muted", wrap=True))
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_btn = widgets.button("Cancel")
        self.ok_btn = widgets.button("Move to Trash", "danger", "trash-2")
        self.ok_btn.setAutoDefault(False)
        self.cancel_btn.setDefault(True)
        self.cancel_btn.clicked.connect(self.reject)
        self.ok_btn.clicked.connect(self.accept)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.ok_btn)
        lay.addLayout(buttons)
