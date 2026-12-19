# Space: biggest folders and files (design)

Status: approved by the owner, 2026-12-19 ("go with your picks" on the three open questions).

## Why

The owner's drives are messy and full, and nobody remembers why: an old laptop backup, a game install, a pile
of downloads. Duplicates and Empty folders clean what can be found by rule; this page is for **judgement**: see
what takes the space, then clear it. The owner asked for **a viewer and a cleaning tool**, able to send **whole
folders and single files** to the Trash, laid out as **two tabs (folders and files) with a block map**
(mockup agreed 2026-12-19, `layout-v2`).

## Goals

- Per drive (or chosen folder): see where the space goes, at any depth, in seconds to a minute.
- Spot single huge files buried deep ("Biggest files").
- Tick folders and/or files and move them to the Trash, with a confirmation that says what's inside and what is
  an only copy; Undo from History.

## Non-goals

- Emptying the Trash (the app never does; unchanged).
- Moving big things to another drive (that's the Files page; maybe later as "Move…" here).
- A saved size index or background scanning. Each visit looks again.
- Phones (never walked here; copy-only rule).

## Anti-goals (a failure even if it works)

- Something trashed that the person didn't see: a folder that changed since the look, a protected folder
  (home's Desktop, a library) going in one click, a folder that resolves somewhere else through a link.
- A big only copy trashed without the person noticing it was the only copy.
- The window freezing on a big drive, or memory blowing up on a million files.
- Hard links or sparse files making the numbers lie (counted twice, or far bigger than the disk use).

## Approaches considered

**Getting the sizes**
1. *Fresh read-only walk each time* — **chosen** (Claude's call; the owner handed over the how). Always current,
   needs nothing run first, same rules as the other walkers.
2. Reuse the duplicate scan's cache — rejected: it only holds files that had a same-size twin, and is as old as
   the last scan.
3. Saved size index (SQLite) — rejected for now: instant reopen but stale by design, much more to build.

**Trashing a folder**
1. *The whole folder in one rename into the drive's Trash* — **chosen**. Fast, one History op, one-step Undo.
   Needs `Trasher` to accept folders (today it refuses them on purpose).
2. Every file inside separately, then remove the folders — rejected: a 12,000-file backup becomes 12,000 History
   ops and a slow undo.

## What the owner decided

- A new sidebar page **Space** after Empty folders (Choose → Look → Review → Trash → Done, like the other tools).
- Review layout = mockup `layout-v2`:
  - **Block map** on top: the current folder's children as blocks, area = space, colour = what's mostly inside;
    small ones merged into one "N smaller" block. Click a block to go inside.
  - **Path bar** ("Backup drive ▸ Videos ▸ 2021") to go back up.
  - **Tabs**: *Biggest folders* (the current folder's subfolders and files, biggest first, with a bar, file count)
    and *Biggest files* (the largest files anywhere under the current folder, with where each one is).
  - Map, path and both tabs always show the same current folder.
  - Footer: ticked count and size, and the free space each drive would have once its Trash is emptied;
    **Move to Trash…**
- Both folders and files can be ticked, in either tab.
- Rows show **only-copy marks** ("412 GB only copies", "also on Laptop") from the duplicate scan data.
- Protected folders can't be ticked as a whole; you go inside and pick files.
- Not a step of *Tidy this drive* (it's judgement, not rules).

## How it works (constraints the builder must keep)

**The look (core, no Qt)** — `core/space.py`:
- One read-only walk per root with `os.scandir`, never following symlinks, staying on the root's filesystem
  (`st_dev`), cancellable/pausable (`ScanControl`), progress every N entries with a phase like the others.
- Size = **space on disk**: `st_blocks * 512` when the filesystem reports blocks, else `st_size`. Sparse files
  therefore count what they use.
- **Hard links** (Claude's call, after the builder check): the drive total counts each `(st_dev, st_ino)` once.
  Each folder counts its own files in full, and also keeps how much of that is hard-linked from outside it
  ("of which 380 GB also linked elsewhere"). Treemap areas use the folder's full size; *freed* numbers (footer,
  confirmation) count only bytes not linked from outside what's ticked. So snapshot-style backups (`cp -al`,
  rsnapshot, Timeshift) neither look empty nor promise space they won't free.
- Folders: total bytes, file count, bytes per category (`scanstats.CATEGORIES`: Photos, Videos, Music,
  Documents, Archives, Other), newest mtime, and a flag saying why it can't be ticked (if so).
- Files: keep every file at or above **1 MiB** in compact arrays (size, folder id, name) so *Biggest files*
  for any subtree is a fast query (folders numbered in walk order so a subtree is an id range). Files under
  1 MiB are only counted into their folder ("N smaller files · 3.1 GB" row in *Biggest folders*). Memory target:
  a 1 M-file drive stays well under 500 MB.
- Unreadable folders: shown with what could be read and a note; never tickable themselves. **Their parents can be
  ticked** (owner, 2026-12-19): the row and the confirmation warn "2 folders inside couldn't be read; they'll go
  to the Trash too", and the pre-trash re-walk compares only what it could read the first time. A drive that goes away mid-look:
  the result for it is dropped and the page says so (as Empty folders does).
- Hidden files/folders, system/excluded folders (`config.excluded`, `ALWAYS_SKIP_DIRS`, `.Trash*`): **counted
  and shown** (they take space) but **never tickable as a whole**; files inside hidden folders also not
  tickable (`.git`, `.config`…, and Steam in `~/.local/share/Steam`: Steam uninstalls its own games).
  Excluded folders are walked for size only.
- **Exception, rebuildable folders** (owner, 2026-12-19): a whole folder named `.cache`, `node_modules` or `.venv`
  can be ticked (programs rebuild them) unless it lies inside a protected place (mediasweep's own folders,
  libraries). Only the whole folder, not things inside it. `.cache` straight in home counts too.
- Roots under the phones' gvfs folder or on a phone drive are not walked.

**Never tickable as a whole** (shown greyed with "open it to pick files"): drive tops, chosen roots, home and its
special folders (`emptydirs.special_dirs`), library roots and their Movies/TV folders, the photo library,
mediasweep's own folders, anything above those, hidden and excluded folders, folders inside a code project root
itself (the project root folder *can* be ticked: "old project, 4 GB"; Claude's call). Reuse
`emptydirs.never_offered` where it fits.

**Only-copy marks** — from `HashCache` (`files` table) and `drive-stats.json`. Claude's call, after the builder
check: the marks claim only what's known. `scanstats` records, per scan, which drives were scanned together
(schema addition, old files read as "just this drive"):
- A file whose full hash matches another cached path that still exists (same size, any connected drive) →
  "also on <drive>".
- A file under a root that the last duplicate scan covered and with no cached twin → "no copy found", with the
  tooltip "in the duplicate scan of Backup and Laptop on 12 Dec". (The dup scan only hashes files with a
  same-size twin, so a file it never hashed was unique among what that scan saw.) The confirmation's total uses
  the same words.
- Otherwise no mark. If the drive was never duplicate-scanned: one hint above the tabs ("Scan for duplicates to
  see which are only copies"). Folders sum their files: "412 GB only copies".
- Marks say which scan they come from in their tooltip.

**Trashing** (Plan → validate → confirmation → journaled executor → History/Undo):
- Each ticked item becomes `FileMove(action="trash")`; folders carry `info["folder"] = {"files": n, "bytes": b,
  "newest_ns": t}` from the look. A ticked file inside a ticked folder is dropped (the folder covers it).
- `Trasher.trash` gains folder support for this path only (explicit flag, e.g. `trash(path, folder=True)`), one
  rename into `files/`, never a copy; other callers keep refusing folders. Restore and `find_in_trash` /
  `recover_interrupted` handle folders.
- A folder that has another filesystem mounted anywhere inside it can't be ticked (Claude's call: renaming it
  would carry a mounted drive into the Trash).
- Just before trashing a folder: re-walk it (read-only) and compare file count, bytes and newest mtime with the
  look; any difference → skip "Something changed in the folder since the look". `realpath` must equal the
  looked-at path (no link swapped in). Files: the usual size+mtime precheck.
- validate: missing, symlink, read-only parent (`fsops.locked_folder`, NTFS hint), phone, protected (re-check).
- Confirmation dialog: per drive, what goes (count, size), the biggest five things inside each ticked folder,
  the total that is an only copy (bold, with the "as of" date), free space now → once emptied. Cancel is the
  default button.
- After trashing: the view subtracts what went (no re-walk); Done step with Undo like the others; History
  shows the batch ("3 items · 650 GB").

**UI** (`ui/space_view.py`, wired like Empty folders: stage/progressed/said, ToolWizard, `_wire`):
- Block map: own painted widget, squarified treemap of the current folder's children; colours from
  `theme` category colours (`cat_photos`… `cat_other`) plus one theme colour for "mixed" (no category > 50 %)
  and one for "N smaller". Ticked items outlined. Keyboard: arrows move between blocks, Enter goes in,
  Backspace goes up, Space ticks; every block has an accessible name ("Videos, 402 GB, mostly videos").
- Both tabs are lists with the same tick model; right-click = the usual file menu (Open, Show in folder, Copy
  path, Quick Look for files).
- Sidebar: Space with a hard-drive-style Lucide icon; shortcuts become Ctrl+1…9 (Space Ctrl+7, History Ctrl+8,
  Settings Ctrl+9). Home's drive card gets a "What's using space" tool button. Drop folders on the page to look
  in them.
- Progress: total for the ETA from `drive-stats.json`'s file count when known, else "unknown" like the others.

## The golden rule "Never trash the last copy" (owner, 2026-12-19)

It stays for the duplicate tools (enforced in `rules.validate_selection`), and CLAUDE.md is reworded to say so.
On Space, only copies may be trashed: rows carry the marks, and the confirmation states in bold how much has
no copy found (with which scan). No extra tick-to-confirm. Everything stays in the Trash until the person
empties it; the app never does.

## Left to the builder

Treemap colouring thresholds and label rules, list column widths, exact wording beyond what's quoted here, the
1 MiB threshold if memory tests say otherwise, how many items the confirmation lists, progress cadence.
