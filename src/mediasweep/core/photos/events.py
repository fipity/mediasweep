"""Group photos into items (RAW+JPEG, sidecars, Live Photos) and items into events.

An event ends when the next photo is more than `gap_hours` later, OR (when both have
a good GPS fix) more than `distance_km` from the event's running centre. Bad fixes
(0,0; inaccurate; a lone jump away and back) are ignored. Items without GPS stay in
their event and borrow its place.

Home area: away from home, consecutive events at the same place are joined across
overnight gaps (up to 36 h). At home every day stays separate. No home set -> no joining.

Names come from where the photos were taken (not the event's centre, which can fall
between two towns): the place with the most photos, or "A & B" (in the order they were
visited) when a second place has at least SECOND_SHARE of them and SECOND_MIN photos.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .metadata import EXIF, FILENAME, MTIME, VIDEO, Meta, kind_of

JOIN_GAP = timedelta(hours=36)
MAX_GPS_ERROR_M = 1000
_SOURCE_RANK = {EXIF: 0, VIDEO: 1, FILENAME: 2, MTIME: 3}


def km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0088 * 2 * math.asin(min(1.0, math.sqrt(a)))


@dataclass
class Member:
    path: str
    role: str            # "main", "raw", "live" (Live Photo video), "sidecar"
    size: int = 0
    mtime_ns: int = 0
    sidecar_of_ext: str = ""  # "IMG_1.CR2.xmp" -> ".cr2" so the new name keeps that form


@dataclass
class Item:
    """One photo/video and the files that belong with it."""
    members: list[Member]
    taken: datetime
    source: str
    guessed: bool
    lat: float | None = None
    lon: float | None = None
    gps_ok: bool = False       # usable for this split (jumps removed)
    gps_base: bool = False     # plausible and accurate enough
    drive_uuid: str = ""
    duplicate_of: str = ""     # an identical file already in the library or earlier in this batch
    imported_on: str = ""      # phone import: copied off this phone before (YYYY-MM-DD), not undone

    @property
    def main(self) -> Member:
        return self.members[0]

    @property
    def path(self) -> str:
        return self.main.path

    @property
    def kind(self) -> str:
        return kind_of(self.main.path) or "photo"


@dataclass
class Event:
    items: list[Item] = field(default_factory=list)
    place: str = ""
    lat: float | None = None
    lon: float | None = None
    renamed: bool = False
    _n: int = 0

    @property
    def start(self) -> datetime:
        return self.items[0].taken

    @property
    def end(self) -> datetime:
        return self.items[-1].taken

    @property
    def days(self) -> int:
        return (self.end.date() - self.start.date()).days + 1

    @property
    def folder(self) -> str:
        return f"{self.start:%Y-%m-%d}" + (f" {self.place}" if self.place else "")

    def add(self, item: Item) -> None:
        self.items.append(item)
        if item.gps_ok:
            self._n += 1
            if self.lat is None:
                self.lat, self.lon = item.lat, item.lon
            else:  # running mean
                self.lat += (item.lat - self.lat) / self._n
                self.lon += (item.lon - self.lon) / self._n


# --- pairing -------------------------------------------------------------------------

def _stem_key(path: str) -> tuple[str, str]:
    d, name = os.path.split(path)
    return d, os.path.splitext(name)[0].lower()


def pair_files(files: list[tuple[str, int, int]], metas: dict[str, Meta]) -> list[list[Member]]:
    """files: (path, size, mtime_ns). Returns groups; the first member is the main file."""
    groups: dict[tuple[str, str], list[tuple[str, int, int]]] = {}
    for f in files:
        path = f[0]
        key = _stem_key(path)
        if kind_of(path) == "sidecar":
            stem = key[1]
            inner = os.path.splitext(stem)[1]
            if inner and kind_of("x" + inner) in ("photo", "raw", "video"):
                key = (key[0], os.path.splitext(stem)[0])  # IMG_1.CR2.xmp -> IMG_1
        groups.setdefault(key, []).append(f)

    out: list[list[Member]] = []
    for (_, _), fs in sorted(groups.items()):
        photos = [f for f in fs if kind_of(f[0]) == "photo"]
        raws = [f for f in fs if kind_of(f[0]) == "raw"]
        videos = [f for f in fs if kind_of(f[0]) == "video"]
        sides = [f for f in fs if kind_of(f[0]) == "sidecar"]
        members: list[Member] = []
        if photos or raws:
            main = (photos or raws)[0]
            members.append(Member(main[0], "main", main[1], main[2]))
            for f in photos[1:]:
                out.append([Member(f[0], "main", f[1], f[2])])  # e.g. a.jpg and a.png: separate photos
            members += [Member(f[0], "raw", f[1], f[2]) for f in (raws if photos else raws[1:])]
            for v in videos:
                if os.path.splitext(v[0])[1].lower() == ".mov":
                    members.append(Member(v[0], "live", v[1], v[2]))  # Live Photo
                else:
                    out.append([Member(v[0], "main", v[1], v[2])])
        elif videos:
            members.append(Member(videos[0][0], "main", videos[0][1], videos[0][2]))
            for v in videos[1:]:
                out.append([Member(v[0], "main", v[1], v[2])])
        if not members:
            continue  # a sidecar with nothing to follow stays where it is
        for s in sides:
            inner = os.path.splitext(os.path.splitext(os.path.basename(s[0]))[0])[1].lower()
            members.append(Member(s[0], "sidecar", s[1], s[2],
                                  sidecar_of_ext=inner if kind_of("x" + inner) else ""))
        out.append(members)

    # Live Photos whose two files have different names but the same Apple content id
    by_id: dict[tuple[str, str], list[int]] = {}
    for i, g in enumerate(out):
        cid = metas.get(g[0].path, Meta()).content_id
        if cid:
            by_id.setdefault((os.path.dirname(g[0].path), cid), []).append(i)
    drop: set[int] = set()
    for idxs in by_id.values():
        stills = [i for i in idxs if kind_of(out[i][0].path) in ("photo", "raw")]
        movs = [i for i in idxs if out[i][0].path.lower().endswith(".mov") and len(out[i]) == 1]
        if len(stills) == 1 and len(movs) == 1:
            m = out[movs[0]][0]
            out[stills[0]].append(Member(m.path, "live", m.size, m.mtime_ns))
            drop.add(movs[0])
    return [g for i, g in enumerate(out) if i not in drop]


def make_item(members: list[Member], metas: dict[str, Meta], choose) -> Item:
    """Date: the best-sourced date among the photo/RAW/video members (a RAW's EXIF counts)."""
    best = None
    for m in members:
        if m.role == "sidecar":
            continue
        dt, src, guessed = choose(metas.get(m.path, Meta()), os.path.basename(m.path), m.mtime_ns)
        if best is None or _SOURCE_RANK[src] < _SOURCE_RANK[best[1]]:
            best = (dt, src, guessed)
    lat = lon = err = None
    for m in members:
        meta = metas.get(m.path)
        if meta and meta.has_gps:
            lat, lon, err = meta.lat, meta.lon, meta.gps_error_m
            break
    item = Item(members, best[0], best[1], best[2], lat, lon)
    item.gps_base = lat is not None and _plausible(lat, lon) and (err is None or err <= MAX_GPS_ERROR_M)
    item.gps_ok = item.gps_base
    return item


def _plausible(lat: float, lon: float) -> bool:
    return -90 <= lat <= 90 and -180 <= lon <= 180 and not (abs(lat) < 1e-6 and abs(lon) < 1e-6)


def drop_jumps(items: list[Item], distance_km: float) -> None:
    """A lone fix far from both neighbours, which are close to each other, is a bad fix."""
    gps = [i for i in items if i.gps_ok]
    for a, b, c in zip(gps, gps[1:], gps[2:]):
        if c.taken - a.taken > timedelta(hours=2):
            continue
        far = 2 * max(distance_km, 1)
        if (km(a.lat, a.lon, b.lat, b.lon) > far and km(b.lat, b.lon, c.lat, c.lon) > far
                and km(a.lat, a.lon, c.lat, c.lon) < max(distance_km, 1)):
            b.gps_ok = False


@dataclass
class EventEdits:
    """The user's changes, tied to photos (not event numbers) so they survive moving the sliders."""
    names: dict[str, str] = field(default_factory=dict)  # item path -> place name for its event
    breaks: set[str] = field(default_factory=set)        # an event always starts at this item
    joins: set[str] = field(default_factory=set)         # this item never starts an event

    def rename(self, event: "Event", name: str) -> None:
        for it in event.items:
            self.names.pop(it.path, None)
        if name.strip():  # empty = back to the automatic name
            self.names[event.items[0].path] = name.strip()

    def merge(self, events: list["Event"]) -> None:
        """Join consecutive events into one."""
        for e in events[1:]:
            self.joins.add(e.items[0].path)
            self.breaks.discard(e.items[0].path)

    def split(self, item: "Item") -> None:
        """Start a new event at this item."""
        self.breaks.add(item.path)
        self.joins.discard(item.path)


@dataclass
class Home:
    lat: float
    lon: float
    radius_km: float = 10.0


def split_events(items: list[Item], gap_hours: float, distance_km: float, home: Home | None = None,
                 place_of=None, edits: EventEdits | None = None) -> list[Event]:
    """place_of(lat, lon) -> str names each event; used for the home-area joining too."""
    items = sorted(items, key=lambda i: (i.taken, i.path))
    for i in items:
        i.gps_ok = i.gps_base
    drop_jumps(items, distance_km)
    gap = timedelta(hours=gap_hours)
    events: list[Event] = []
    cur: Event | None = None
    edits = edits or EventEdits()
    for it in items:
        if cur is not None:
            if it.path in edits.breaks:
                cur = None
            elif it.path not in edits.joins:
                too_late = it.taken - cur.end > gap
                too_far = it.gps_ok and cur.lat is not None and km(it.lat, it.lon, cur.lat, cur.lon) > distance_km
                if too_late or too_far:
                    cur = None
        if cur is None:
            cur = Event()
            events.append(cur)
        cur.add(it)
    if home is not None:
        events = _join_trips(events, home, distance_km, place_of, edits)
    for e in events:
        e.place = event_name(e, place_of) if place_of else ""
        e.renamed = False
        for it in e.items:  # a name the user gave wins (even after merging)
            if it.path in edits.names:
                e.place, e.renamed = edits.names[it.path], True
                break
    return events


SECOND_SHARE = 0.2   # a second place needs this share of the event's located photos...
SECOND_MIN = 2       # ...and at least this many


def event_name(e: Event, place_of) -> str:
    """The place, or two places joined with "&" in the order they were first visited."""
    counts: dict[str, list[int]] = {}   # name -> [photos, first position]
    for n, it in enumerate(e.items):
        if it.gps_ok:
            name = place_of(it.lat, it.lon)
            if name:
                counts.setdefault(name, [0, n])[0] += 1
    if not counts:
        return (place_of(e.lat, e.lon) or "") if e.lat is not None else ""
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1][0], kv[1][1]))
    total = sum(c for c, _ in counts.values())
    if len(ranked) > 1 and ranked[1][1][0] >= max(SECOND_MIN, SECOND_SHARE * total):
        return " & ".join(name for name, _ in sorted(ranked[:2], key=lambda kv: kv[1][1]))
    return ranked[0][0]


def _join_trips(events: list[Event], home: Home, distance_km: float, place_of, edits: EventEdits) -> list[Event]:
    def place(e: Event) -> str:
        return (place_of(e.lat, e.lon) or "") if (place_of and e.lat is not None) else ""


    def away(e: Event) -> bool:
        return e.lat is not None and km(e.lat, e.lon, home.lat, home.lon) > home.radius_km

    joined: list[Event] = []
    for e in events:
        prev = joined[-1] if joined else None
        if (prev and away(prev) and away(e) and e.start - prev.end <= JOIN_GAP
                and e.items[0].path not in edits.breaks
                and ((place(prev) and place(prev) == place(e)) or km(prev.lat, prev.lon, e.lat, e.lon) <= distance_km)):
            for it in e.items:
                prev.add(it)
        else:
            joined.append(e)
    return joined
