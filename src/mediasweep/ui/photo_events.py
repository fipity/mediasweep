"""Events on the Photos & Videos page, for PhotosView: regroup (split_events with the sliders and the user's
edits -> sort plan, event list, map, summary) and Rename / Merge / Split here / Reset."""

from __future__ import annotations

from collections import Counter

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QInputDialog, QTreeWidgetItem

from ..core.photos import places as pl
from ..core.photos import sorter
from ..core.photos.events import EventEdits, Home, split_events
from ..core.plan import Plan
from . import theme
from .photo_cards import ROLE_CARD
from .photo_common import count_text, when


class EventsMixin:
    """PhotosView's events: grouping, the summary line, and the user's edits."""

    def regroup(self) -> None:
        """Split into events with the current sliders and home area, and rebuild the preview."""
        found = self.found
        h = self.config.home_area
        home = Home(h["lat"], h["lon"], h.get("radius_km", 10)) if h.get("lat") is not None else None
        place_of = pl.with_area_names(self.places.name_for if self.places.ready else None, self.config.area_names)
        events = split_events(found.items, self.config.event_gap_hours, self.config.event_distance_km, home,
                              place_of, self.edits)
        self._events = events
        lib = self.library()
        cur = self.events.currentItem()
        keep_sel = cur.data(0, Qt.UserRole + 1) if cur else None  # first photo of the selected event
        self.events.blockSignals(True)  # old rows point at old event numbers
        self.events.clear()
        self.events.blockSignals(False)
        if not lib:
            self.map.set_events([])
            self._set_plan(None)
            self.status.setText(f"Found {len(found.items):,} photos/videos. Choose where to sort them into "
                                "(Sort into…) to see the preview.")
            return
        keep = {m.src: m.checked for m in self.preview.model.plan.moves} if self.preview.model else {}
        plan = sorter.build_sort_plan(events, lib, self.drives())
        for m in plan.moves:
            if m.src in keep and m.ok:
                m.checked = keep[m.src]
        self._set_plan(plan)
        counts = Counter(m.group for m in plan.moves if m.info.get("role") == "main")
        folder_of = {m.group: m.info["folder"] for m in plan.moves}
        everything = QTreeWidgetItem([f"All events ({len(counts)})", f"{sum(counts.values()):,}", ""])
        everything.setData(0, Qt.UserRole, None)
        mains = [m for m in plan.moves if m.info.get("role") == "main"]
        shown = [e for i, e in enumerate(events) if counts.get(str(i))]
        everything.setData(0, ROLE_CARD, {
            "title": "All events", "thumbs": [m.info.get("thumb") for m in mains[:4]],
            "when": (f"{len(counts)} event{'s' if len(counts) != 1 else ''} · "
                     + when(shown[0].start, shown[-1].end).split(" · ")[0]) if shown else "",
            "counts": count_text(mains), "flags": []})
        self.events.addTopLevelItem(everything)
        select = everything
        dots = []
        for i, ev in enumerate(events):
            g = str(i)
            if not counts.get(g):
                continue
            it = QTreeWidgetItem([folder_of[g].split("/", 1)[-1], f"{counts[g]:,}", str(ev.days)])
            it.setData(0, Qt.UserRole, g)
            it.setData(0, Qt.UserRole + 1, ev.items[0].path)
            ev_mains = [m for m in mains if m.group == g]
            flags = []
            guessed = sum(1 for m in ev_mains if m.info["item"].guessed)
            if guessed:
                flags.append((f"{guessed} guessed date{'s' if guessed != 1 else ''}", "review"))
            copies = sum(1 for m in ev_mains if m.info["item"].duplicate_of)
            if copies:
                flags.append((f"{copies} already sorted", "muted"))
            if ev.renamed:
                flags.append(("Renamed", "info"))
            it.setData(0, ROLE_CARD, {
                "title": ev.place or f"{ev.start:%A}", "when": when(ev.start, ev.end),
                "thumbs": [m.info.get("thumb") for m in ev_mains[:4]], "counts": count_text(ev_mains),
                "flags": flags})
            it.setToolTip(0, folder_of[g] + ("\n(renamed by you)" if ev.renamed else ""))
            if ev.renamed:
                f = QFont(it.font(0))
                f.setItalic(True)
                it.setFont(0, f)
            self.events.addTopLevelItem(it)
            if keep_sel and any(x.path == keep_sel for x in ev.items):
                select = it
            if ev.lat is not None:
                dots.append((i, ev.place or f"{ev.start:%Y-%m-%d}", ev.lat, ev.lon, counts[g]))
        self.events.resizeColumnToContents(0)
        self.map.set_events(dots)
        self.events.blockSignals(True)
        self.events.setCurrentItem(select)
        self.events.blockSignals(False)
        self._event_selected(select, None)
        self._edit_buttons()
        self._summary(found, plan, events)

    def _summary(self, found, plan: Plan, events) -> None:
        mains = [m for m in plan.moves if m.info.get("role") == "main"]
        guessed = sum(1 for m in mains if m.info["item"].guessed)
        unsure = sum(1 for m in mains if m.info.get("unsure"))
        no_place = sum(1 for e in events if not e.place)
        folders = len({m.group for m in mains})
        msg = f"{len(mains):,} photos/videos in {folders:,} event folder{'s' if folders != 1 else ''}."
        if self.phone:
            msg = f"On {self.phone.name}: " + msg
            before = sum(1 for m in mains if m.info["item"].imported_on and not m.info["item"].duplicate_of)
            if before:
                msg += (f" {before:,} {'was' if before == 1 else 'were'} imported before and "
                        f"{'is' if before == 1 else 'are'} left unticked.")
        if guessed:
            msg += f" {guessed:,} {'has a' if guessed == 1 else 'have a'} guessed date"
            msg += (f" ({unsure:,} only from the file's modified time: left unticked)." if unsure else
                    " (from the file name).")
        k = len(found.skipped_videos)
        if k:
            msg += f" {k:,} video{' looks' if k == 1 else 's look'} like movies/TV and {'was' if k == 1 else 'were'} left alone."
        if found.skipped_projects:
            msg += f" {found.skipped_projects:,} file{'s' if found.skipped_projects != 1 else ''} inside code projects skipped."
        dupes = sum(1 for m in mains if m.info["item"].duplicate_of)
        if dupes and self.phone:
            msg += (f" {dupes:,} {'is' if dupes == 1 else 'are'} already in your library (exact copies) and "
                    "won't be imported again.")
        elif dupes:
            msg += (f" {dupes:,} exact cop{'y' if dupes == 1 else 'ies'} of photos already in your library "
                    f"(or sorted once in this batch) will be left where {'it is' if dupes == 1 else 'they are'}.")
        if not found.exiftool:
            msg += " " + theme.span("exiftool isn't installed, so camera dates and GPS can't be read: "
                                    "sudo apt install libimage-exiftool-perl", "trash")
        elif not self.places.ready and no_place:
            msg += " Download place names to name the event folders."
        self.status.setText(msg)

    def _event_selected(self, cur, _prev) -> None:
        g = cur.data(0, Qt.UserRole) if cur else None
        if g is not None and int(g) >= len(self._events):
            return
        self.preview.set_group(g)
        if g is None:
            self.map.select(None)
            self.map.fit(animate=True)
        else:
            ev = self._events[int(g)]
            self.map.select(int(g), [(i.lat, i.lon) for i in ev.items if i.gps_ok])

    def _map_clicked(self, eid: int) -> None:
        for n in range(self.events.topLevelItemCount()):
            it = self.events.topLevelItem(n)
            if it.data(0, Qt.UserRole) == str(eid):
                self.events.setCurrentItem(it)
                break

    def _selected_events(self) -> list[int]:
        return sorted(int(it.data(0, Qt.UserRole)) for it in self.events.selectedItems()
                      if it.data(0, Qt.UserRole) is not None)

    def _edit_buttons(self) -> None:
        sel = self._selected_events()
        self.rename_btn.setEnabled(len(sel) == 1)
        self.merge_btn.setEnabled(len(sel) >= 2)
        self.split_btn.setEnabled(bool(self.preview.model))
        self.undo_edits_btn.setEnabled(bool(self.edits.names or self.edits.breaks or self.edits.joins))

    def rename_event(self) -> None:
        sel = self._selected_events()
        if len(sel) != 1:
            return
        ev = self._events[sel[0]]
        name, ok = QInputDialog.getText(
            self, "Rename event", f"Place name for the event starting {ev.start:%Y-%m-%d %H:%M}\n"
            "(leave empty to use the automatic name):", text=ev.place)
        if ok:
            self.edits.rename(ev, name)
            self.regroup()

    def merge_events(self) -> None:
        sel = self._selected_events()
        if len(sel) >= 2:
            self.edits.merge(self._events[sel[0]:sel[-1] + 1])
            self.regroup()

    def split_event(self) -> None:
        row = self.preview.current_row()
        if row is None:
            self.status.setText("Select a photo in the Files list first: the new event starts at that photo.")
            return
        item = self.preview.model.plan.moves[row].info["item"]
        ev = next(e for e in self._events if item in e.items)
        if ev.items[0] is item:
            self.status.setText("That's already the first photo of its event.")
            return
        self.edits.split(item)
        self.regroup()

    def reset_edits(self) -> None:
        self.edits = EventEdits()
        self.regroup()
