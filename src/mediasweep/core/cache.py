"""SQLite cache of file hashes, keyed on (drive UUID, relative path, size, mtime).

A cached hash is only reused when size and mtime still match, so a changed file
is always re-hashed. Lives in ~/.cache/mediasweep/cache.db, never on a scanned drive.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from . import paths
from .drives import Drive

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    drive_uuid TEXT NOT NULL,
    relpath    TEXT NOT NULL,
    size       INTEGER NOT NULL,
    mtime_ns   INTEGER NOT NULL,
    quick_hash TEXT,
    full_hash  TEXT,
    PRIMARY KEY (drive_uuid, relpath)
);
CREATE INDEX IF NOT EXISTS files_full ON files(full_hash);
CREATE TABLE IF NOT EXISTS phash (
    drive_uuid TEXT NOT NULL,
    relpath    TEXT NOT NULL,
    size       INTEGER NOT NULL,
    mtime_ns   INTEGER NOT NULL,
    hash       INTEGER,            -- 64-bit dHash stored signed; NULL = couldn't be read / too plain
    width      INTEGER,
    height     INTEGER,
    colour     BLOB,               -- 3x3 RGB averages (27 bytes)
    PRIMARY KEY (drive_uuid, relpath)
);
CREATE TABLE IF NOT EXISTS vhash (
    drive_uuid TEXT NOT NULL,
    relpath    TEXT NOT NULL,
    size       INTEGER NOT NULL,
    mtime_ns   INTEGER NOT NULL,
    duration   REAL,               -- seconds; 0 = couldn't be read
    width      INTEGER,            -- as shown (rotation applied)
    height     INTEGER,
    frames     BLOB,               -- similar_videos frame fingerprints; NULL = not taken yet
    PRIMARY KEY (drive_uuid, relpath)
);
CREATE TABLE IF NOT EXISTS drives (
    uuid            TEXT PRIMARY KEY,
    label           TEXT,
    fstype          TEXT,
    last_mountpoint TEXT,
    last_seen       REAL,
    stale           INTEGER NOT NULL DEFAULT 0
);
"""


def default_path() -> Path:
    return paths.ensure(paths.cache_dir()) / "cache.db"


class HashCache:
    """One instance per thread (sqlite3 connections are not shared across threads)."""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else default_path()
        self.conn = sqlite3.connect(self.path, timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        self._pending = 0

    def close(self) -> None:
        self.flush()
        self.conn.close()

    def flush(self) -> None:
        self.conn.commit()
        self._pending = 0

    def _maybe_commit(self) -> None:
        self._pending += 1
        if self._pending >= 500:
            self.flush()

    def lookup(self, drive_uuid: str, relpath: str, size: int, mtime_ns: int) -> tuple[str | None, str | None]:
        row = self.conn.execute(
            "SELECT size, mtime_ns, quick_hash, full_hash FROM files WHERE drive_uuid=? AND relpath=?",
            (drive_uuid, relpath),
        ).fetchone()
        if row and row[0] == size and row[1] == mtime_ns:
            return row[2], row[3]
        return None, None

    def store(self, drive_uuid: str, relpath: str, size: int, mtime_ns: int,
              quick_hash: str | None = None, full_hash: str | None = None) -> None:
        """Insert or update. A new size/mtime wipes hashes that were not given."""
        self.conn.execute(
            """
            INSERT INTO files (drive_uuid, relpath, size, mtime_ns, quick_hash, full_hash)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (drive_uuid, relpath) DO UPDATE SET
              quick_hash = CASE WHEN files.size = excluded.size AND files.mtime_ns = excluded.mtime_ns
                                THEN COALESCE(excluded.quick_hash, files.quick_hash) ELSE excluded.quick_hash END,
              full_hash  = CASE WHEN files.size = excluded.size AND files.mtime_ns = excluded.mtime_ns
                                THEN COALESCE(excluded.full_hash, files.full_hash) ELSE excluded.full_hash END,
              size = excluded.size,
              mtime_ns = excluded.mtime_ns
            """,
            (drive_uuid, relpath, size, mtime_ns, quick_hash, full_hash),
        )
        self._maybe_commit()

    def hashed_under(self, drive_uuid: str, rels: list[str]) -> dict[str, tuple[str, int, int]]:
        """Fully hashed files on this drive at or under these relative folders ("." = all of it):
        relpath -> (full hash, size, mtime_ns as hashed)."""
        out: dict[str, tuple[str, int, int]] = {}
        base = "SELECT relpath, full_hash, size, mtime_ns FROM files WHERE drive_uuid = ? AND full_hash IS NOT NULL"
        for rel in dict.fromkeys(rels):
            if rel in (".", ""):
                cur = self.conn.execute(base, (drive_uuid,))
            else:
                cur = self.conn.execute(base + " AND (relpath = ? OR substr(relpath, 1, ?) = ?)",
                                        (drive_uuid, rel, len(rel) + 1, rel + "/"))
            for r, h, size, mtime in cur:
                out[r] = (h, size, mtime)
        return out

    def holders(self, hashes) -> dict[str, list[tuple[str, str, int, int]]]:
        """Every cached file with one of these full hashes: hash -> [(drive uuid, relpath, size, mtime_ns)].
        One list per hash, so a hash shared by thousands of files costs thousands of rows, not millions."""
        out: dict[str, list[tuple[str, str, int, int]]] = {}
        hs = list(hashes)
        for i in range(0, len(hs), 500):
            chunk = hs[i:i + 500]
            cur = self.conn.execute(
                f"SELECT full_hash, drive_uuid, relpath, size, mtime_ns FROM files WHERE full_hash IN "
                f"({','.join('?' * len(chunk))})", chunk)
            for h, u, r, size, mtime in cur:
                out.setdefault(h, []).append((u, r, size, mtime))
        return out

    # Photo fingerprints (similar photos) ------------------------------------------

    def lookup_phash(self, drive_uuid: str, relpath: str, size: int, mtime_ns: int):
        """(hash, width, height, colour); hash None for an unreadable/plain photo; False if not cached."""
        row = self.conn.execute(
            "SELECT size, mtime_ns, hash, width, height, colour FROM phash WHERE drive_uuid=? AND relpath=?",
            (drive_uuid, relpath)).fetchone()
        if not row or row[0] != size or row[1] != mtime_ns:
            return False
        h = row[2]
        return (h + (1 << 64) if h is not None and h < 0 else h), row[3], row[4], bytes(row[5] or b"")

    def store_phash(self, drive_uuid: str, relpath: str, size: int, mtime_ns: int,
                    h: int | None, width: int | None, height: int | None, colour: bytes = b"") -> None:
        signed = h - (1 << 64) if h is not None and h >= 1 << 63 else h
        self.conn.execute(
            "INSERT OR REPLACE INTO phash (drive_uuid, relpath, size, mtime_ns, hash, width, height, colour) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (drive_uuid, relpath, size, mtime_ns, signed, width, height, colour))
        self._maybe_commit()

    # Video fingerprints (similar videos) ------------------------------------------

    def lookup_vhash(self, drive_uuid: str, relpath: str, size: int, mtime_ns: int):
        """(duration, width, height, frames or None); False if not cached or the file changed."""
        row = self.conn.execute(
            "SELECT size, mtime_ns, duration, width, height, frames FROM vhash WHERE drive_uuid=? AND relpath=?",
            (drive_uuid, relpath)).fetchone()
        if not row or row[0] != size or row[1] != mtime_ns:
            return False
        return float(row[2] or 0), int(row[3] or 0), int(row[4] or 0), (bytes(row[5]) if row[5] is not None else None)

    def store_vhash(self, drive_uuid: str, relpath: str, size: int, mtime_ns: int, duration: float, width: int,
                    height: int, frames: bytes | None = None) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO vhash (drive_uuid, relpath, size, mtime_ns, duration, width, height, frames) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (drive_uuid, relpath, size, mtime_ns, duration, width, height, frames))
        self._maybe_commit()

    # Drives -----------------------------------------------------------------

    def remember_drive(self, drive: Drive) -> None:
        self.conn.execute(
            """
            INSERT INTO drives (uuid, label, fstype, last_mountpoint, last_seen, stale)
            VALUES (?, ?, ?, ?, ?, 0)
            ON CONFLICT (uuid) DO UPDATE SET label=excluded.label, fstype=excluded.fstype,
              last_mountpoint=excluded.last_mountpoint, last_seen=excluded.last_seen, stale=0
            """,
            (drive.uuid, drive.label, drive.fstype, drive.mountpoint, time.time()),
        )
        self.flush()

    def mark_stale(self, uuid: str) -> None:
        self.conn.execute("UPDATE drives SET stale=1 WHERE uuid=?", (uuid,))
        self.flush()

    def is_stale(self, uuid: str) -> bool:
        row = self.conn.execute("SELECT stale FROM drives WHERE uuid=?", (uuid,)).fetchone()
        return bool(row and row[0])

    def known_drives(self) -> list[dict]:
        cur = self.conn.execute("SELECT uuid, label, fstype, last_mountpoint, last_seen, stale FROM drives")
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
