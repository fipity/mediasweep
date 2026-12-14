"""Read capture dates and GPS from photos and videos, and decide each file's date.

exiftool (libimage-exiftool-perl) is run in batches, read-only. Without it, dates come
from file names and modification times only, and there is no GPS.

Date priority:  EXIF DateTimeOriginal  ->  video creation date (UTC -> local)
                ->  date in the file name  ->  file modification time.
The last two are "guessed".
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from .. import paths

PHOTO_EXTS = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".webp", ".gif", ".tif", ".tiff", ".avif", ".jxl"}
RAW_EXTS = {".dng", ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".orf", ".rw2", ".raf",
            ".pef", ".srw", ".x3f", ".3fr", ".iiq", ".rwl", ".erf", ".mef", ".mos", ".kdc"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".3gp", ".mts", ".m2ts", ".avi", ".mkv", ".webm", ".insv", ".lrv"}
SIDECAR_EXTS = {".xmp", ".aae"}

EXIF = "exif"        # sources, best first
VIDEO = "video"
FILENAME = "filename"
MTIME = "mtime"
SOURCE_TEXT = {EXIF: "camera date", VIDEO: "video date", FILENAME: "date from the file name",
               MTIME: "file's modified time"}


def kind_of(path: str) -> str | None:
    ext = os.path.splitext(path)[1].lower()
    if ext in PHOTO_EXTS:
        return "photo"
    if ext in RAW_EXTS:
        return "raw"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in SIDECAR_EXTS:
        return "sidecar"
    return None


@dataclass
class Meta:
    taken: str | None = None        # ISO local wall-clock time, no zone ("2024-01-02T10:11:12.345")
    source: str | None = None       # EXIF or VIDEO
    lat: float | None = None
    lon: float | None = None
    gps_error_m: float | None = None
    make: str = ""
    model: str = ""
    content_id: str = ""            # Apple Live Photo pairing id

    @property
    def has_gps(self) -> bool:
        return self.lat is not None and self.lon is not None

    @property
    def is_camera(self) -> bool:
        return bool(self.make or self.model)


# --- parsing exiftool output ---------------------------------------------------

_DT = re.compile(r"(\d{4}):(\d\d):(\d\d)[ T](\d\d):(\d\d):(\d\d)(\.\d+)?\s*(Z|[+-]\d\d:?\d\d)?")


def _parse_dt(value, subsec=None) -> tuple[datetime, timezone | None] | None:
    if not isinstance(value, str):
        return None
    m = _DT.search(value)
    if not m:
        return None
    y, mo, d, h, mi, s = (int(x) for x in m.groups()[:6])
    if y < 1900 or mo == 0 or d == 0:
        return None  # "0000:00:00 00:00:00" and friends
    try:
        dt = datetime(y, mo, d, h, mi, s)
    except ValueError:
        return None
    frac = m.group(7)
    if not frac and subsec not in (None, ""):
        frac = "." + re.sub(r"\D", "", str(subsec))
    if frac and len(frac) > 1:
        dt += timedelta(microseconds=int((frac[1:] + "000000")[:6]))
    tz = None
    if m.group(8):
        z = m.group(8)
        if z == "Z":
            tz = timezone.utc
        else:
            sign = 1 if z[0] == "+" else -1
            hh, mm = int(z[1:3]), int(z[-2:])
            tz = timezone(sign * timedelta(hours=hh, minutes=mm))
    return dt, tz


def _local_from_utc(dt: datetime) -> datetime:
    """A UTC wall time -> this computer's local wall time on that date (DST aware)."""
    return dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def meta_from_exiftool(rec: dict, kind: str) -> Meta:
    """rec is one object from `exiftool -json -n -G0`."""
    m = Meta()
    get = rec.get
    if kind in ("photo", "raw"):
        for key, sub in (("EXIF:DateTimeOriginal", "EXIF:SubSecTimeOriginal"),
                         ("XMP:DateTimeOriginal", None), ("EXIF:CreateDate", "EXIF:SubSecTimeDigitized"),
                         ("XMP:CreateDate", None)):
            p = _parse_dt(get(key), get(sub) if sub else None)
            if p:
                m.taken, m.source = p[0].isoformat(), EXIF
                break
    else:
        # Apple/Android "Keys" creation date carries the local offset: its wall time is local already.
        p = _parse_dt(get("QuickTime:CreationDate"))
        if p and p[1] is not None:
            m.taken, m.source = p[0].isoformat(), VIDEO
        else:
            p = _parse_dt(get("QuickTime:CreateDate")) or _parse_dt(get("QuickTime:MediaCreateDate"))
            if p:
                dt, tz = p
                local = (dt.replace(tzinfo=tz).astimezone().replace(tzinfo=None) if tz else _local_from_utc(dt))
                m.taken, m.source = local.isoformat(), VIDEO
            else:
                p = _parse_dt(get("EXIF:DateTimeOriginal")) or _parse_dt(get("H264:DateTimeOriginal"))
                if p:
                    m.taken, m.source = p[0].isoformat(), VIDEO
    lat, lon = get("Composite:GPSLatitude"), get("Composite:GPSLongitude")
    if lat is None:
        lat, lon = get("EXIF:GPSLatitude"), get("EXIF:GPSLongitude")
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        m.lat, m.lon = float(lat), float(lon)
    err = get("EXIF:GPSHPositioningError")
    if isinstance(err, (int, float)):
        m.gps_error_m = float(err)
    m.make = str(get("EXIF:Make") or get("QuickTime:Make") or "").strip()
    m.model = str(get("EXIF:Model") or get("QuickTime:Model") or "").strip()
    m.content_id = str(get("MakerNotes:ContentIdentifier") or get("QuickTime:ContentIdentifier") or "")
    return m


# --- running exiftool, with a cache ---------------------------------------------

TAGS = ["-EXIF:DateTimeOriginal", "-EXIF:SubSecTimeOriginal", "-EXIF:CreateDate", "-EXIF:SubSecTimeDigitized",
        "-XMP:DateTimeOriginal", "-XMP:CreateDate", "-QuickTime:CreationDate", "-QuickTime:CreateDate",
        "-QuickTime:MediaCreateDate", "-H264:DateTimeOriginal", "-Composite:GPSLatitude",
        "-Composite:GPSLongitude", "-EXIF:GPSLatitude", "-EXIF:GPSLongitude", "-EXIF:GPSHPositioningError",
        "-EXIF:Make", "-EXIF:Model", "-QuickTime:Make", "-QuickTime:Model", "-MakerNotes:ContentIdentifier",
        "-QuickTime:ContentIdentifier"]


def exiftool_path() -> str | None:
    return shutil.which("exiftool")


def run_exiftool(paths_: list[str], exe: str | None = None) -> list[dict]:
    """Read-only: exiftool never writes when only reading tags."""
    exe = exe or exiftool_path()
    if not exe or not paths_:
        return []
    args = "\n".join(["-json", "-n", "-G0", "-q", "-q", "-fast", "-charset", "filename=utf8",
                      "-api", "LargeFileSupport=1", *TAGS, *paths_]) + "\n"  # paths are absolute
    r = subprocess.run([exe, "-@", "-"], input=args.encode(), capture_output=True, timeout=600)
    try:
        return json.loads(r.stdout.decode("utf-8", "replace") or "[]")
    except json.JSONDecodeError:
        return []


class MetaReader:
    """Metadata for many files, cached by (drive uuid, relpath, size, mtime)."""

    def __init__(self, cache_path: str | None = None,
                 runner: Callable[[list[str]], list[dict]] | None = None, batch: int = 250):
        self.available = runner is not None or exiftool_path() is not None
        self.runner = runner or run_exiftool
        self.batch = batch
        path = cache_path or str(paths.ensure(paths.cache_dir()) / "photo_meta.db")
        self.db = sqlite3.connect(path, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS meta (uuid TEXT, relpath TEXT, size INT, mtime_ns INT, "
                        "data TEXT, PRIMARY KEY (uuid, relpath))")

    def close(self) -> None:
        self.db.close()

    def read(self, entries: Iterable, checkpoint: Callable[[], None] = lambda: None,
             progress: Callable[[int, int], None] | None = None) -> dict[str, Meta]:
        """entries: FileEntry-like objects (path, drive_uuid, relpath, size, mtime_ns)."""
        entries = list(entries)
        out: dict[str, Meta] = {}
        todo = []
        for e in entries:
            row = self.db.execute("SELECT size, mtime_ns, data FROM meta WHERE uuid=? AND relpath=?",
                                  (e.drive_uuid, e.relpath)).fetchone()
            if row and row[0] == e.size and row[1] == e.mtime_ns:
                out[e.path] = Meta(**json.loads(row[2]))
            elif self.available and "\n" not in e.path:
                todo.append(e)
            else:
                out[e.path] = Meta()
        for i in range(0, len(todo), self.batch):
            checkpoint()
            chunk = todo[i:i + self.batch]
            if progress:
                progress(i, len(todo))
            recs = {r.get("SourceFile"): r for r in self.runner([e.path for e in chunk])}
            for e in chunk:
                m = meta_from_exiftool(recs.get(e.path, {}), kind_of(e.path) or "photo")
                out[e.path] = m
                self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?, ?, ?, ?)",
                                (e.drive_uuid, e.relpath, e.size, e.mtime_ns, json.dumps(asdict(m))))
            self.db.commit()
        return out


# --- dates from file names --------------------------------------------------------

_NAME_DT = re.compile(r"(?<!\d)((?:19|20)\d\d)[-_.]?(\d\d)[-_.]?(\d\d)[ _T.-]{0,3}(\d\d)[-_.:h]?(\d\d)[-_.:m]?(\d\d)")  # may be followed by milliseconds
_NAME_D = re.compile(r"(?<!\d)((?:19|20)\d\d)[-_.]?(\d\d)[-_.]?(\d\d)(?!\d)")


def date_from_name(name: str, now: datetime | None = None) -> tuple[datetime, bool] | None:
    """(datetime, has_time) from names like IMG_20240105_101112.jpg, PXL_20240105_101112345.mp4,
    2024-01-05 10.11.12.jpg, Screenshot_2024-01-05-10-11-12.png, IMG-20240105-WA0001.jpg."""
    now = now or datetime.now()
    lo, hi = datetime(1990, 1, 1), now + timedelta(days=1)
    for rx, has_time in ((_NAME_DT, True), (_NAME_D, False)):
        for m in rx.finditer(name):
            try:
                dt = datetime(*(int(x) for x in m.groups()))
            except ValueError:
                continue
            if lo <= dt <= hi:
                return dt, has_time
    return None


def choose_date(meta: Meta, name: str, mtime_ns: int) -> tuple[datetime, str, bool]:
    """(local datetime, source, guessed)."""
    if meta.taken:
        return datetime.fromisoformat(meta.taken), meta.source or EXIF, False
    found = date_from_name(name)
    if found:
        return found[0], FILENAME, True
    return datetime.fromtimestamp(mtime_ns / 1e9), MTIME, True
