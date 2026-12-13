# CLAUDE.md: mediasweep

Linux desktop app (Python 3 + PySide6) with three tools: duplicate finder, movie/TV
renamer (TMDB, Plex/Jellyfin naming), and photo/video sorter (events split by time
AND GPS distance, offline place names). Owner's full spec and agreed plan are the
source of truth; this file summarises them.

## Golden rules (never break these)

- **Scans only read.** Nothing is written to a scanned drive. All state lives in
  `~/.config|.cache|.local/share/mediasweep`.
- **Every change is a Plan → preview → apply via the journaled executor → undoable.**
  (Executor arrives in Phase 3; Phase 2 trashing must already log what it did.)
- **Deletion only goes to the Trash**, using the drive's own `.Trash-<uid>` on
  removable drives. Never `os.remove`/`unlink` a user file. Never copy a USB
  file to the home Trash.
- **Never trash the last copy.** Enforced in core (`core/dupes/rules.py:
  validate_selection`), not just the UI. A kept copy must be on a connected drive.
- Symlinks are never followed; hard links are never duplicates.
- GPS coordinates never leave the machine. Map tiles are opt-in and off by default.
- No secrets or personal paths in the repo. TMDB key → `~/.config/mediasweep/config.toml`
  or `.env` (gitignored). Test fixtures use made-up UUIDs and made-up GPS.

## Layout

```
src/mediasweep/
  app.py                 entry point (mediasweep / python -m mediasweep)
  core/                  pure Python, NO Qt imports (testable, CLI-ready)
    paths.py             XDG dirs; MEDIASWEEP_{CONFIG,CACHE,DATA}_DIR override them
    config.py            Config dataclass <-> config.toml (0600); scan_roots use "drive:<UUID>" for drives
    drives.py            lsblk JSON -> Drive(uuid,label,fstype,mountpoint,...); drive_for_path; mount_signature
    scanner.py           read-only walker: ScanControl (pause/cancel), FileEntry, DriveGone -> stale
    cache.py             HashCache (SQLite WAL): files(uuid, relpath, size, mtime_ns, quick, full), drives
    hashing.py           quick_hash (xxh3-64 of size+head/mid/tail 64K), full_hash (BLAKE3)
    dupes/exact.py       size -> quick -> full grouping; hard links collapsed per (dev, inode)
    dupes/rules.py       keep rules, apply_rule, validate_selection / can_select (last-copy guard)
  ui/                    PySide6 only
    main_window.py       drives panel | tool tabs | scan bar (Scan / Pause / Cancel)
    drives_panel.py      drive list (polls /proc/self/mountinfo every 2 s), extra folders, exclusions
    dupes_view.py        exact duplicates tree + preview pane
    workers.py           QRunnable wrappers; signals carry results back to the UI thread
tests/                   pytest; conftest isolates XDG dirs, provides make_drive/present/write
```

## Run & test

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/mediasweep
.venv/bin/pytest -q            # UI tests run offscreen
```

## Conventions

- Core functions take injectable hooks for testing (`drive_present`, `hasher_full`, ...).
  Tests use temp folders as fake drives (`make_drive`) with `present` as drive_present.
- Files are identified as (drive UUID, path relative to mount point); absolute
  paths are only for the current session.
- Long work runs in a `QRunnable`; each worker thread opens its own `HashCache`
  (sqlite connections aren't shared across threads).
- Default absolute exclusions (/usr, /var, /tmp, ...) only apply *below* a chosen
  root (`scanner.excludes_for_root`), so an explicitly chosen folder is always scanned.
- Commit after each phase with tests passing; update this file's Status section.

## Agreed decisions (from the plan review, 2026-12-14)

- Hashes: xxh3 quick hash, BLAKE3 full hash and copy verification.
- Own freedesktop Trash module (not send2trash) so we know each trashed file's
  location for the log and restore.
- Own offline geocoder: ABS Suburbs & Localities polygons for Australia, GeoNames
  elsewhere; downloaded once.
- Own lightweight QGraphicsView OSM tile map (no QtWebEngine). **Online tiles off by
  default**, opt-in with a warning that tiles reveal the viewed area.
- Multi-day events: a **"home area" setting**. Away from home, consecutive events at
  the same place join across overnight gaps (≤ 36 h); at home each day stays separate.
  Without a home area set, no joining.
- Place names are suburb/town level (e.g. "Cowes", not "Phillip Island"); user
  can rename in the preview. "Prefer island/park names" is on the Later list.
- Packaging: .deb installing to /opt/mediasweep with its own venv, depends on
  libimage-exiftool-perl; ffmpeg recommended.
- Phase 6 is split into 6a (dates, pairing, events, places, sliders) and 6b
  (map, edit/merge/split, dup-scan-first).
- Repo: private `fipity/mediasweep`. Never make it public without asking; before
  that, scan history for secrets/personal data (see owner's spec).

## Status

- **Phase 1 done** (drives, scanning, cache, exact duplicates, keep rules, UI). 30 tests.
- Trash button exists but is disabled until Phase 2.
- **Next: Phase 2, safe trashing**: `core/trash.py` (freedesktop spec: topdir
  `.Trash-<uid>` with relative paths in .trashinfo on removable drives, home Trash
  for the home filesystem), re-verify kept + selected copies just before trashing,
  confirmation dialog with count and space per drive, trash log in
  `~/.local/share/mediasweep/`, restore from History. Hard-link aliases: trashing
  one link frees nothing; decide how to show that.
