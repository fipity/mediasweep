"""Offline place names for GPS points. Lookups never leave this computer.

Data, downloaded once on request (the only network use: plain file downloads,
no coordinates are ever sent):
  - Australia: ABS Suburbs and Localities 2021 polygons (CC BY 4.0, Australian Bureau of Statistics)
  - Elsewhere: GeoNames cities500 populated places (CC BY 4.0, geonames.org)
Both are imported into ~/.local/share/mediasweep/places.db.

name_for(lat, lon): the suburb/locality polygon containing the point (Australia),
otherwise the nearest GeoNames populated place within MAX_KM.
"""

from __future__ import annotations

import array
import io
import math
import os
import re
import sqlite3
import zipfile
import zlib
from collections.abc import Callable

from .. import paths

ABS_SAL_URL = ("https://www.abs.gov.au/statistics/standards/australian-statistical-geography-standard-asgs/"
               "edition-3-july-2021-june-2026/access-and-downloads/digital-boundary-files/"
               "SAL_2021_AUST_GDA2020_SHP.zip")
ABS_SAL_MB = 99
GEONAMES_URL = "https://download.geonames.org/export/dump/cities500.zip"
GEONAMES_MB = 13
ATTRIBUTION = ("Place names: Suburbs and Localities 2021 © Australian Bureau of Statistics (CC BY 4.0); "
               "GeoNames (geonames.org, CC BY 4.0).")
MAX_KM = 15.0
SIMPLIFY_DEG = 0.0002   # ~20 m: drop polygon vertices closer than this to the last kept one
_CELL = 0.25            # grid cell (degrees) for the point index


def db_path() -> str:
    return str(paths.ensure(paths.data_dir()) / "places.db")


def _clean_sal(name: str) -> str:
    """'Richmond (Vic.)' -> 'Richmond'."""
    return re.sub(r"\s*\((?:[A-Z][A-Za-z. ]*)\)\s*$", "", name).strip()


class Places:
    def __init__(self, path: str | None = None):
        self.path = path or db_path()
        self.db = sqlite3.connect(self.path, timeout=30)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS points (id INTEGER PRIMARY KEY, name TEXT, lat REAL, lon REAL,
                                               pop INTEGER, country TEXT, cell INTEGER);
            CREATE INDEX IF NOT EXISTS points_cell ON points(cell);
            CREATE TABLE IF NOT EXISTS areas (id INTEGER PRIMARY KEY, name TEXT, state TEXT, rings BLOB,
                                              lat REAL, lon REAL);
            CREATE VIRTUAL TABLE IF NOT EXISTS areas_box USING rtree(id, minlon, maxlon, minlat, maxlat);
            CREATE TABLE IF NOT EXISTS sources (name TEXT PRIMARY KEY, rows INTEGER, imported REAL);
        """)
        self._cache: dict[tuple[float, float], str | None] = {}

    def close(self) -> None:
        self.db.close()

    def sources(self) -> dict[str, int]:
        return dict(self.db.execute("SELECT name, rows FROM sources"))

    @property
    def ready(self) -> bool:
        return bool(self.sources())

    # --- lookup -------------------------------------------------------------------

    def name_for(self, lat: float, lon: float) -> str | None:
        key = (round(lat, 4), round(lon, 4))
        if key not in self._cache:
            self._cache[key] = self._area(lat, lon) or self._nearest(lat, lon)
        return self._cache[key]

    def _area(self, lat: float, lon: float) -> str | None:
        rows = self.db.execute(
            "SELECT a.name, a.rings FROM areas_box b JOIN areas a ON a.id = b.id "
            "WHERE b.minlon <= ? AND b.maxlon >= ? AND b.minlat <= ? AND b.maxlat >= ?",
            (lon, lon, lat, lat)).fetchall()
        for name, blob in rows:
            if _inside(lon, lat, _unpack(blob)):
                return name
        return None

    def _nearest(self, lat: float, lon: float) -> str | None:
        r = int(math.ceil((MAX_KM / 111.0) / _CELL)) + 1
        ci, cj = int(math.floor(lat / _CELL)), int(math.floor(lon / _CELL))
        cells = [_cell_id(ci + a, cj + b) for a in range(-r, r + 1) for b in range(-r, r + 1)]
        best, best_d = None, MAX_KM
        q = f"SELECT name, lat, lon FROM points WHERE cell IN ({','.join('?' * len(cells))})"
        for name, plat, plon in self.db.execute(q, cells):
            d = _km(lat, lon, plat, plon)
            if d < best_d:
                best, best_d = name, d
        return best

    def search(self, text: str, limit: int = 20) -> list[tuple[str, float, float]]:
        """Places by name, for choosing a home area or an area's places: (label, lat, lon)."""
        like = text.strip() + "%"
        out = [(f"{n}, {s}", la, lo) for n, s, la, lo in self.db.execute(
            "SELECT name, state, lat, lon FROM areas WHERE name LIKE ? ORDER BY name LIMIT ?", (like, limit))]
        out += [(f"{n}, {c}", la, lo) for n, c, la, lo in self.db.execute(
            "SELECT name, country, lat, lon FROM points WHERE name LIKE ? ORDER BY pop DESC LIMIT ?",
            (like, limit))]
        return out[:limit]

    # --- import ---------------------------------------------------------------------

    def import_geonames(self, zip_path: str, progress: Callable[[int], None] | None = None,
                        checkpoint: Callable[[], None] = lambda: None) -> int:
        self.db.execute("DELETE FROM points")
        n = 0
        with zipfile.ZipFile(zip_path) as z:
            member = next(m for m in z.namelist() if m.endswith(".txt"))
            with z.open(member) as raw:
                batch = []
                for line in io.TextIOWrapper(raw, encoding="utf-8"):
                    f = line.rstrip("\n").split("\t")
                    if len(f) < 15 or f[6] != "P":
                        continue
                    lat, lon = float(f[4]), float(f[5])
                    batch.append((f[1], lat, lon, int(f[14] or 0), f[8],
                                  _cell_id(int(math.floor(lat / _CELL)), int(math.floor(lon / _CELL)))))
                    if len(batch) >= 5000:
                        checkpoint()
                        self.db.executemany("INSERT INTO points (name, lat, lon, pop, country, cell) "
                                            "VALUES (?, ?, ?, ?, ?, ?)", batch)
                        n += len(batch)
                        batch.clear()
                        if progress:
                            progress(n)
                self.db.executemany("INSERT INTO points (name, lat, lon, pop, country, cell) "
                                    "VALUES (?, ?, ?, ?, ?, ?)", batch)
                n += len(batch)
        self.db.execute("INSERT OR REPLACE INTO sources VALUES ('geonames', ?, strftime('%s','now'))", (n,))
        self.db.commit()
        self._cache.clear()
        return n

    def import_abs_sal(self, zip_path: str, progress: Callable[[int], None] | None = None,
                       checkpoint: Callable[[], None] = lambda: None) -> int:
        import shapefile  # pyshp

        self.db.execute("DELETE FROM areas")
        self.db.execute("DELETE FROM areas_box")
        n = 0
        with zipfile.ZipFile(zip_path) as z:
            base = next(m[:-4] for m in z.namelist() if m.lower().endswith(".shp"))
            files = {ext: io.BytesIO(z.read(next(m for m in z.namelist() if m.lower() == (base + ext).lower())))
                     for ext in (".shp", ".shx", ".dbf")}
        with shapefile.Reader(shp=files[".shp"], shx=files[".shx"], dbf=files[".dbf"]) as sf:
            fields = [f[0] for f in sf.fields[1:]]
            name_f = next(f for f in fields if f.upper().startswith("SAL_NAME"))
            state_f = next((f for f in fields if f.upper().startswith(("STE_NAME", "STATE_NAME"))), None)
            for sr in sf.iterShapeRecords():
                shape, rec = sr.shape, sr.record.as_dict()
                if not shape.points:
                    continue
                rings = _rings(shape)
                xs = [x for ring in rings for x in ring[0::2]]
                ys = [y for ring in rings for y in ring[1::2]]
                cur = self.db.execute(
                    "INSERT INTO areas (name, state, rings, lat, lon) VALUES (?, ?, ?, ?, ?)",
                    (_clean_sal(str(rec[name_f])), str(rec.get(state_f, "")) if state_f else "", _pack(rings),
                     (min(ys) + max(ys)) / 2, (min(xs) + max(xs)) / 2))
                self.db.execute("INSERT INTO areas_box VALUES (?, ?, ?, ?, ?)",
                                (cur.lastrowid, min(xs), max(xs), min(ys), max(ys)))
                n += 1
                if n % 500 == 0:
                    checkpoint()
                    if progress:
                        progress(n)
        self.db.execute("INSERT OR REPLACE INTO sources VALUES ('abs_sal', ?, strftime('%s','now'))", (n,))
        self.db.commit()
        self._cache.clear()
        return n


AREA_MEMBER_KM = 50.0   # a place only counts as the one picked for an area within this distance of it


def with_area_names(place_of: Callable[[float, float], str | None] | None, areas: list[dict]):
    """Wrap place_of so places that belong to one of the user's areas come back as the area's name.
    A place is matched by name AND by being near the place that was picked (so another town with
    the same name elsewhere isn't caught)."""
    if place_of is None or not areas:
        return place_of
    index: dict[str, list[tuple[str, float, float]]] = {}
    for area in areas:
        name = str(area.get("name", "")).strip()
        for p in area.get("places", []):
            if name and p.get("name"):
                index.setdefault(p["name"], []).append((name, float(p["lat"]), float(p["lon"])))

    def named(lat: float, lon: float) -> str | None:
        place = place_of(lat, lon)
        for area, la, lo in index.get(place or "", ()):
            if _km(lat, lon, la, lo) <= AREA_MEMBER_KM:
                return area
        return place
    return named


def _cell_id(i: int, j: int) -> int:
    return (i + 1000) * 10000 + (j + 2000)


def _km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371.0088 * 2 * math.asin(min(1.0, math.sqrt(a)))


def _rings(shape) -> list[list[float]]:
    """Flat [x0, y0, x1, y1, ...] per ring, lightly simplified."""
    parts = list(shape.parts) + [len(shape.points)]
    rings = []
    for a, b in zip(parts, parts[1:]):
        pts = shape.points[a:b]
        flat: list[float] = []
        lx = ly = None
        for k, (x, y) in enumerate(pts):
            if lx is None or k == len(pts) - 1 or abs(x - lx) > SIMPLIFY_DEG or abs(y - ly) > SIMPLIFY_DEG:
                flat += (x, y)
                lx, ly = x, y
        if len(flat) >= 6:
            rings.append(flat)
    return rings


def _pack(rings: list[list[float]]) -> bytes:
    head = array.array("I", [len(rings)] + [len(r) for r in rings])
    body = array.array("d", [v for r in rings for v in r])
    return zlib.compress(head.tobytes() + body.tobytes(), 6)


def _unpack(blob: bytes) -> list[array.array]:
    raw = zlib.decompress(blob)
    n = array.array("I", raw[:4])[0]
    lens = array.array("I", raw[4:4 + 4 * n])
    data = array.array("d", raw[4 + 4 * n:])
    out, pos = [], 0
    for ln in lens:
        out.append(data[pos:pos + ln])
        pos += ln
    return out


def _inside(x: float, y: float, rings) -> bool:
    """Even-odd rule over all rings (holes included)."""
    inside = False
    for r in rings:
        n = len(r) // 2
        j = n - 1
        for i in range(n):
            xi, yi, xj, yj = r[2 * i], r[2 * i + 1], r[2 * j], r[2 * j + 1]
            if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
                inside = not inside
            j = i
    return inside


def download(url: str, dest: str, progress: Callable[[int, int], None] | None = None,
             checkpoint: Callable[[], None] = lambda: None, transport=None) -> str:
    """Plain file download (nothing about the user is sent). Writes dest atomically."""
    tmp = dest + ".part"
    try:
        _fetch(url, tmp, progress, checkpoint, transport)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)  # our own unfinished download in the cache folder
        raise
    os.replace(tmp, dest)
    return dest


def _fetch(url, tmp, progress, checkpoint, transport) -> None:
    import httpx

    with httpx.Client(timeout=60, follow_redirects=True, transport=transport,
                      headers={"User-Agent": "mediasweep (desktop app)"}) as client:
        with client.stream("GET", url) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            with open(tmp, "wb") as f:
                for chunk in r.iter_bytes(1 << 16):
                    checkpoint()
                    f.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
