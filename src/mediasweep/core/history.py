"""History of every batch of changes, for the log screen and for undo/restore.

Stored in ~/.local/share/mediasweep/history.db. Each operation is written as
"pending" *before* it happens and updated afterwards (write-ahead), so an
interrupted batch can be reconciled on the next start. Paths are stored
relative to their drive (UUID), so a USB stick can be restored even if it
mounts at a different path.

A plain-text log of each batch is also written to ~/.local/share/mediasweep/logs/.

Phase 3 extends the same tables with rename/move/copy operations.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from . import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    kind      TEXT NOT NULL,
    title     TEXT NOT NULL,
    created   REAL NOT NULL,
    finished  REAL,
    status    TEXT NOT NULL,
    log_path  TEXT
);
CREATE TABLE IF NOT EXISTS ops (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id    INTEGER NOT NULL REFERENCES batches(id),
    seq         INTEGER NOT NULL,
    op          TEXT NOT NULL,
    status      TEXT NOT NULL,
    drive_uuid  TEXT NOT NULL,
    drive_label TEXT,
    src_rel     TEXT NOT NULL,
    dst_rel     TEXT,
    info_rel    TEXT,
    size        INTEGER NOT NULL DEFAULT 0,
    freed       INTEGER NOT NULL DEFAULT 0,
    error       TEXT,
    updated     REAL
);
CREATE INDEX IF NOT EXISTS ops_batch ON ops(batch_id, seq);
"""

# Columns added in Phase 3 (move/rename/copy). Added with ALTER TABLE when missing.
EXTRA_COLUMNS = {
    "dst_drive_uuid": "TEXT",     # target drive for move/copy_move (NULL = same as drive_uuid)
    "dst_drive_label": "TEXT",
    "trash_rel": "TEXT",          # copy_move: where the original went, on the source drive
    "trash_info_rel": "TEXT",
    "mtime_ns": "INTEGER",        # mtime of the result, to check nothing changed before undo
    "hash": "TEXT",               # BLAKE3 of verified copies
    "dst_size": "INTEGER",        # remux: size of the new file (the original's size is in size)
}

# op status values
PENDING, DONE, FAILED, SKIPPED, RESTORED = "pending", "done", "failed", "skipped", "restored"
UNDONE = RESTORED  # one word for "put back", whatever the operation was
# op kinds: "trash", "move" (same drive), "copy_move" (other drive: copy, verify, trash original), "mkdir",
# "rmdir" (an empty folder the batch left behind; undo recreates it), "remux" (subtitles embedded: a new,
# verified file at dst_rel; the original in its drive's Trash at trash_rel)


@dataclass
class Batch:
    id: int
    kind: str
    title: str
    created: float
    finished: float | None
    status: str
    log_path: str | None
    count: int = 0
    freed: int = 0
    folders: int = 0     # empty folders removed (rmdir ops done or restored)


@dataclass
class Op:
    id: int
    batch_id: int
    seq: int
    op: str
    status: str
    drive_uuid: str
    drive_label: str
    src_rel: str
    dst_rel: str | None
    info_rel: str | None
    size: int
    freed: int
    error: str | None
    dst_drive_uuid: str | None = None
    dst_drive_label: str | None = None
    trash_rel: str | None = None
    trash_info_rel: str | None = None
    mtime_ns: int | None = None
    hash: str | None = None
    dst_size: int | None = None

    @property
    def target_drive(self) -> str:
        return self.dst_drive_uuid or self.drive_uuid


OP_COLUMNS = ("id, batch_id, seq, op, status, drive_uuid, drive_label, src_rel, dst_rel, info_rel, "
              "size, freed, error, dst_drive_uuid, dst_drive_label, trash_rel, trash_info_rel, mtime_ns, hash, dst_size")


def default_path() -> Path:
    return paths.ensure(paths.data_dir()) / "history.db"


class History:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else default_path()
        self.logs_dir = paths.ensure(self.path.parent / "logs")
        self.conn = sqlite3.connect(self.path, timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")  # history must survive a crash
        self.conn.executescript(SCHEMA)
        have = {r[1] for r in self.conn.execute("PRAGMA table_info(ops)")}
        for col, typ in EXTRA_COLUMNS.items():
            if col not in have:
                self.conn.execute(f"ALTER TABLE ops ADD COLUMN {col} {typ}")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # Writing ------------------------------------------------------------------

    def start_batch(self, kind: str, title: str) -> int:
        now = time.time()
        cur = self.conn.execute(
            "INSERT INTO batches (kind, title, created, status) VALUES (?, ?, ?, 'running')",
            (kind, title, now))
        batch_id = cur.lastrowid
        stamp = dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d_%H-%M-%S")
        log_path = self.logs_dir / f"{stamp}_{kind}_{batch_id}.log"
        self.conn.execute("UPDATE batches SET log_path=? WHERE id=?", (str(log_path), batch_id))
        self.conn.commit()
        with log_path.open("w", encoding="utf-8") as fh:
            fh.write(f"# mediasweep {kind} batch {batch_id}: {title}\n")
            fh.write(f"# started {dt.datetime.fromtimestamp(now).isoformat(timespec='seconds')}\n")
            fh.write("# time\tstatus\tdrive\toriginal\tnow at\tsize\tnote\n")
        return batch_id

    def add_op(self, batch_id: int, seq: int, op: str, drive_uuid: str, drive_label: str,
               src_rel: str, size: int, dst_rel: str | None = None, dst_drive_uuid: str | None = None,
               dst_drive_label: str | None = None) -> int:
        """Record an operation as pending BEFORE doing it."""
        cur = self.conn.execute(
            """INSERT INTO ops (batch_id, seq, op, status, drive_uuid, drive_label, src_rel, size, updated,
                                dst_rel, dst_drive_uuid, dst_drive_label)
               VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?)""",
            (batch_id, seq, op, drive_uuid, drive_label, src_rel, size, time.time(),
             dst_rel, dst_drive_uuid, dst_drive_label))
        self.conn.commit()
        return cur.lastrowid

    def finish_op(self, op_id: int, status: str, dst_rel: str | None = None,
                  info_rel: str | None = None, freed: int = 0, error: str | None = None,
                  trash_rel: str | None = None, trash_info_rel: str | None = None,
                  mtime_ns: int | None = None, hash: str | None = None, dst_size: int | None = None) -> None:
        self.conn.execute(
            """UPDATE ops SET status=?, dst_rel=COALESCE(?, dst_rel), info_rel=COALESCE(?, info_rel),
               freed=?, error=?, updated=?, trash_rel=COALESCE(?, trash_rel),
               trash_info_rel=COALESCE(?, trash_info_rel), mtime_ns=COALESCE(?, mtime_ns),
               hash=COALESCE(?, hash), dst_size=COALESCE(?, dst_size) WHERE id=?""",
            (status, dst_rel, info_rel, freed, error, time.time(), trash_rel, trash_info_rel,
             mtime_ns, hash, dst_size, op_id))
        self.conn.commit()
        self._log_op(op_id)

    def set_op_status(self, op_id: int, status: str, error: str | None = None) -> None:
        self.conn.execute("UPDATE ops SET status=?, error=?, updated=? WHERE id=?",
                          (status, error, time.time(), op_id))
        self.conn.commit()
        self._log_op(op_id)

    def finish_batch(self, batch_id: int) -> str:
        counts = dict(self.conn.execute(
            "SELECT status, COUNT(*) FROM ops WHERE batch_id=? GROUP BY status", (batch_id,)).fetchall())
        done = counts.get(DONE, 0)
        restored = counts.get(RESTORED, 0)
        problems = counts.get(FAILED, 0) + counts.get(SKIPPED, 0) + counts.get(PENDING, 0)
        if restored and not done:
            status = "restored"
        elif restored:
            status = "partly restored"
        elif done and not problems:
            status = "done"
        elif done:
            status = "partly done"
        else:
            status = "nothing done"
        self.conn.execute("UPDATE batches SET status=?, finished=? WHERE id=?", (status, time.time(), batch_id))
        self.conn.commit()
        b = self.batch(batch_id)
        if b and b.log_path:
            with open(b.log_path, "a", encoding="utf-8") as fh:
                fh.write(f"# {dt.datetime.now().isoformat(timespec='seconds')} batch status: {status}\n")
        return status

    def _log_op(self, op_id: int) -> None:
        row = self.conn.execute(
            """SELECT b.log_path, o.status, o.drive_label, o.drive_uuid, o.src_rel, o.dst_rel, o.size, o.error
               FROM ops o JOIN batches b ON b.id = o.batch_id WHERE o.id=?""", (op_id,)).fetchone()
        if not row or not row[0]:
            return
        log_path, status, label, uuid, src, dst, size, err = row
        line = "\t".join([dt.datetime.now().isoformat(timespec="seconds"), status,
                          f"{label or ''} ({uuid})", src or "", dst or "", str(size), err or ""])
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    # Reading ------------------------------------------------------------------

    def batch(self, batch_id: int) -> Batch | None:
        for b in self.batches(batch_id=batch_id):
            return b
        return None

    def batches(self, batch_id: int | None = None) -> list[Batch]:
        sql = """SELECT b.id, b.kind, b.title, b.created, b.finished, b.status, b.log_path,
                        COALESCE(SUM(CASE WHEN o.status IN ('done','restored') AND o.op NOT IN ('mkdir', 'rmdir') THEN 1 END), 0),
                        COALESCE(SUM(CASE WHEN o.status='done' THEN o.freed END), 0),
                        COALESCE(SUM(CASE WHEN o.status IN ('done','restored') AND o.op='rmdir' THEN 1 END), 0)
                 FROM batches b LEFT JOIN ops o ON o.batch_id = b.id"""
        args: tuple = ()
        if batch_id is not None:
            sql += " WHERE b.id=?"
            args = (batch_id,)
        sql += " GROUP BY b.id ORDER BY b.id DESC"
        return [Batch(*r) for r in self.conn.execute(sql, args).fetchall()]

    def recent_sources(self, since: float) -> list[tuple[str, str]]:
        """(drive uuid, path relative to it) of files moved away or trashed (and not undone) since `since`."""
        cur = self.conn.execute("SELECT drive_uuid, src_rel FROM ops WHERE status='done' "
                                "AND op IN ('trash', 'move', 'copy_move') AND updated >= ?", (since,))
        return [(u, r) for u, r in cur.fetchall()]

    def ops(self, batch_id: int) -> list[Op]:
        cur = self.conn.execute(f"SELECT {OP_COLUMNS} FROM ops WHERE batch_id=? ORDER BY seq, id", (batch_id,))
        return [Op(*r) for r in cur.fetchall()]

    def pending_ops(self) -> list[Op]:
        cur = self.conn.execute(f"SELECT {OP_COLUMNS} FROM ops WHERE status='pending' ORDER BY batch_id, seq")
        return [Op(*r) for r in cur.fetchall()]

    def running_batches(self) -> list[int]:
        return [r[0] for r in self.conn.execute("SELECT id FROM batches WHERE status='running'")]

    def copied_from(self, drive_uuid: str) -> dict[tuple[str, int], float]:
        """Files already copied off a drive (phone imports that weren't undone):
        (path relative to that drive, size) -> when, as a Unix time."""
        cur = self.conn.execute("SELECT src_rel, size, MAX(updated) FROM ops WHERE op='copy' AND status='done' "
                                "AND drive_uuid=? GROUP BY src_rel, size", (drive_uuid,))
        return {(rel, size): when or 0.0 for rel, size, when in cur.fetchall()}
