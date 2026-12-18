# Empty folders: design

Date: 2026-12-19. Status: waiting for the owner's approval.

Checked against the code by reading it as the builder (2026-12-19): photo library fields, the sorter's project test,
`make_move` on a folder (works: lstat only), missing `folder-x` icon, and the folder-date clash below were settled.

## Why

The owner's drives are messy: years of copying, unzipping and moving leave folders with nothing in them, and
mediasweep's own clean-ups (about 3,000 duplicates trashed from one NTFS drive so far) add more. They want a way to
find empty folders on a drive and get rid of them, safely and undoably, like everything else in mediasweep.

## Goals

- A tool of its own that finds empty folders on the chosen drives/folders, shows them, and removes the ticked ones.
- Same promises as every tool: the scan only reads; removal goes through Plan → preview → apply via the journaled
  executor → History → Undo.
- Runs as the last step of **Tidy this drive**, after Duplicates, Movies & TV and Photos have emptied folders.

## Non-goals

- Removing folders that hold any real file (photo, document, anything not on the leftovers list below).
- Empty (0-byte) files. Folders only.
- Phones (copy-only rule): never scanned by this tool.
- Doing it automatically or on a schedule.

## Anti-goals (a failure even if it "works")

- Removing a folder an app, a game or a code project expects to exist (hidden folders, project folders, app data).
- Removing a home special folder (Desktop, Downloads, …), a drive root, a library folder or the folder the user
  chose to scan.
- Anything that can't be put back from History.

## Approaches considered

- **A. A page of its own (chosen by the owner).** Sidebar page with the usual wizard; reuses the remove-and-undo code
  Movies & TV already has (`rmdir` op, undo recreates); last step of Tidy. Costs a sixth tool page.
- B. An "Also look for: Empty folders" option in the Duplicates scan. Rejected: the Duplicates review is built
  around groups of copies and the last-copy guard, which don't fit folders, and it would find folders *before* the
  duplicates are trashed, missing the ones that clean-up empties.
- C. A step on the Files page. Rejected: that page is about moving files from one place to another.

## What counts as empty (builder: these are my calls, the owner can correct them on review)

A folder is **empty** if, after looking at everything below it (symlinks never followed):
- it holds no files at all, and every folder inside it is empty too; or
- the only files in it (and in its subfolders) are **leftovers**: `desktop.ini`, `Thumbs.db`, `ehthumbs.db`,
  `.DS_Store`, and AppleDouble `._*` files of 4 KiB or less. (`folder.jpg` and album art are real pictures: not
  leftovers.) This is an option, on by default: "Count folders with only Windows/Mac leftovers as empty".

A folder is **not empty** (and so neither is anything above it) if it holds:
- any other file, a symlink (it points at something; we don't follow it), a socket/FIFO/device;
- a hidden folder (name starts with "."): hidden folders are never looked into or removed;
- anything that can't be read (permission denied, I/O error): unknown counts as not empty.

**Never offered**, even when empty (builder: reuse and extend `renamer.protected_dirs`):
- drive mount points, the scan roots the user chose and every folder above them;
- the home folder and its special folders, using the real names from `~/.config/user-dirs.dirs` (localised
  names like "Imágenes"), falling back to the English ones; `~/snap`;
- library roots and their Movies/TV folders (`config.library_roots`, `movies_folder`, `tv_folder`), and the Photos
  library folder (`config.photo_library_drive` + `photo_library_rel`);
- mediasweep's own config/cache/data folders;
- anything inside a code project (a folder holding one of `photos.sorter.PROJECT_MARKERS`: `.git`, `package.json`,
  `pyproject.toml`, `Cargo.toml`, `go.mod`, …; reuse the sorter's cached code-project test) or inside an excluded folder
  (`config.excluded`, `ALWAYS_SKIP_DIRS`, `.Trash*`, `$RECYCLE.BIN`, `System Volume Information`, `lost+found`);
- other filesystems mounted inside a chosen folder (not crossed, as in `scanner`).

**Offered but unticked**: folders changed in the last 7 days ("Changed this week": maybe just made, to put things
into), *unless* a mediasweep batch moved files out of them in that time (History ops whose source folder is that
folder or below it): those are exactly the folders Tidy should clear, and trashing files updates the folder's date; folders whose leftovers include a `desktop.ini` with a custom icon (`IconResource=`/`IconFile=`), which Windows
users made on purpose.

## What the user sees

Sidebar page **Empty folders** (Lucide icon `folder-x`), after Files. Shortcuts become Ctrl+1…Ctrl+8 (Home,
Duplicates, Movies & TV, Photos & Videos, Files, Empty folders, History, Settings); the F1 list follows.

Wizard steps: **Choose → Look → Review → Remove → Done** (`ToolWizard`, wired with `main_window._wire` like the other
tools; stage/progressed/said signals).

- **Choose**: the shared DrivesPanel (drives + extra folders), the leftovers option, the Look button. Same drop zone
  as other tool pages.
- **Look**: progress card with folders looked at and the current path; Pause/Cancel. Count-only progress (there's no
  total in advance); no ETA until a second pass would be needed, which it isn't.
- **Review**: one row per *top-most* empty folder (removing it removes the empty folders inside), in the shared
  `PreviewTable`: folder (middle-elided, "~" for home), drive, details ("empty", "3 empty folders inside",
  "only desktop.ini, Thumbs.db"), last changed. Ticked by default except the unticked cases above. Filter, tick all /
  none, right-click menu (Show in folder), Quick Look not needed. A summary line: "412 empty folders on 2 drives".
  Rows with problems (read-only parent, see below) are blocked with the reason.
- **Remove**: one button, "Remove N folders". Confirmation lists the count, says leftovers go to the Trash and the
  folders can be put back from History.
- **Done**: "Removed N folders (M leftover files to the Trash)", Undo, History, Look again; in Tidy, "Finish".

Home's DriveCard gets no extra button (Tidy covers it). Tidy: `TIDY` gains `("empty", "Empty folders")` as step 4.

## How it works (core, no Qt)

- `core/emptydirs.py`: `find_empty_dirs(roots, drives, config, control, progress) -> EmptyResult` walks each root
  bottom-up once, with the scanner's rules (no symlinks followed, no crossing filesystems, excludes, DriveGone →
  stale drive). For each folder it records: empty or not, leftover files inside (paths), empty subfolders, mtime.
  Returns top-most empty folders that aren't protected, plus counts and errors.
- `build_plan(result, drives) -> Plan` (kind "empty-folders"): one `FileMove` per top-most folder with a new action
  `"rmdir"` (src = dst = the folder; `info["dirs"]` = its empty folders deepest first; `info["leftovers"]` = files to
  trash first; `info["details"]` for the table). Unticked rows per the rules above.
- `plan.validate` for `rmdir` rows (before its "Not a regular file" check, which would otherwise catch them): still a real folder (not a symlink); still empty except the recorded leftovers and
  empty subfolders (re-listed now); not protected; its parent not read-only (`fsops.locked_folder(folder)`), and if
  there are leftovers, the folder itself not read-only (Windows-customised folders: read-only flag plus desktop.ini,
  so the hint from `fsops.read_only_hint` applies).
- `executor.apply_plan` for `rmdir` rows: trash each leftover (normal `trash` op), then `os.rmdir` each folder deepest
  first, each logged as an `rmdir` op (already undoable: undo recreates the folder; trash undo restores the files into
  it, in reverse order). `os.rmdir` refuses a non-empty folder, so a file that appeared since the preview stops it:
  that row is reported as skipped ("Something was added since the preview"), nothing else in it is touched.
- History: batch kind "empty-folders", title "Remove N empty folders". The History list's file count excludes
  `rmdir` ops today, so this kind shows its folder count instead ("12 folders").
- Config: `empty_folders_leftovers: bool = True`.

## Constraints

- Golden rules: the scan writes nothing; no `os.remove`/`unlink` of user files (leftovers go to the Trash; only
  `os.rmdir` on folders that are empty at that moment); phones never; Plan → preview → executor → undoable.
- Undo recreates the folder but not its date or permissions (as for Movies & TV's empty folders today): say so in the
  docs, not in the UI.
- FAT/exFAT/NTFS: names compared as the filesystem does (`fsnames.name_key`) when re-checking contents.
- Big drives: one directory walk, no file reads; must handle 100,000+ folders without freezing the UI (QRunnable,
  progress every 256 folders), and thousands of rows in the PreviewTable.

## Left to the builder

- Exact widget layout, texts beyond those above, and whether the Review step also gets a Before & after tab
  (probably not: the list is the change).
- Icon SVG: add Lucide `folder-x` to resources/icons if missing (ISC licence, as the others).
- Test plan: core rules (each "not empty" and "never offered" case, leftovers on/off, nested top-most, recent
  folders), validate (file appeared, read-only parent, Windows-customised folder), executor apply + undo round trip
  (folder tree and leftovers back exactly), cancel mid-scan, unplugged drive, UI wiring (page, wizard steps,
  accessible names, Tidy step 4), demo screenshots set.
