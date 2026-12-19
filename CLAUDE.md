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
- **Never trash the last copy in the duplicate tools.** Enforced in core (`core/dupes/rules.py:
  validate_selection`), not just the UI. A kept copy must be on a connected drive. Space may trash only copies
  (owner, 2026-12-19): it marks them and the confirmation says, in bold, how much has no copy found.
- Symlinks are never followed; hard links are never duplicates.
- **Phones are copy-only.** Nothing on a phone is moved, renamed, trashed or written (MTP has no Trash).
- GPS coordinates never leave the machine. Map tiles are opt-in and off by default.
- Network: TMDB, OpenSubtitles.com (only from Add subtitles…; owner approved 2026-12-14) and opt-in map
  tiles. Nothing else. OpenSubtitles gets languages, title/year or TMDB id, S/E and the moviehash only.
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
    dupes/rules.py       keep rules (best = DupFile.quality), apply_rule (skips groups with auto_ok False),
                         validate_selection / can_select (last-copy guard)
                         (versions groups: plan_trash adds the trashed video's companion_subtitles as
                         TrashItem(with_video=...); run_trash skips them unless that video was trashed)
    dupes/similar.py     fingerprint (Pillow: dHash 9x8 + 3x3 colour layout, EXIF rotation; too plain -> None),
                         similar_pairs (numpy blocks: hamming <= threshold AND aspect AND colour), find_similar
                         (cache.phash table, union-find groups, kind="similar")
    dupes/similar_videos.py find_similar_videos: ffprobe length + shape (rotation applied, WORKERS at once, cache/drive
                         checks on the scan thread, batches of 4 x WORKERS) for every video; pairs of
                         about the same length (max(0.5 s, 1 %)) and shape -> first look: middle frame only ->
                         maybe_alike (GATE x tolerances; colour alone when plain) -> closer look: the other 4 frames
                         (10..90 %) -> compare: >= 3 detailed frames, all but 1 within threshold. ffmpeg exact seek,
                         -threads 1 (faster for one frame), WORKERS = min(8, cpus) at once, batches so Pause works;
                         32x32 rgb24 to a pipe; dHash + colour like photos. cache.vhash frames = middle or all 5. Groups are
                         kind="similar" (shown with photos; noun(g) = photos|videos); files in versions groups and
                         extra exact copies excluded (one file in two tabs could lose both copies)
    dupes/versions.py    find_versions: guessit key (movie title+part, year-less joins a lone year; episode
                         S/E), extras dirs skipped, hard links collapsed; quality (height, source rank) from name +
                         exiftool probe(); auto_ok False for different editions/lengths or unknown quality
    dupes/trash_runner.py plan_trash (validate + per-drive summary + preflight) -> run_trash
                         (re-verify keeper & file just before each move) -> restore_batch; recover_interrupted.
                         DriveSummary.free_now/free_after_empty; TrashReport.space[uuid] = SpaceAfter (free now,
                         trash_size of that Trash incl. earlier items) -> ui TrashDoneDialog (Open Trash = trash:///)
                         Files in a read-only folder -> TrashPlan.locked/locked_dirs (left alone, named in the confirm
                         dialog); the drive check is check_writable(folder=False), each file's folder separately
    trash.py             freedesktop Trash: Trasher.location_for/check_writable/trash/restore; rename only,
                         never copy; no home-Trash fallback for other filesystems; only unlinks .trashinfo
    fsops.py             rename_noreplace (renameat2 RENAME_NOREPLACE + checked fallback), copy_verified
                         (O_EXCL copy, fsync, re-read BLAKE3 compare; removes only its own failed copy), fsync_dir;
                         locked_folder/locked_destination (read-only folder: plan.validate and plan_trash report it),
                         read_only_hint(fstype) (NTFS: Windows marks customised folders read-only; Linux obeys it)
    fsnames.py           family(fstype) -> posix|vfat|exfat|ntfs; safe_name/safe_relpath; name_key (CI on
                         FAT/exFAT/NTFS, NFC+casefold); length limits (bytes vs UTF-16); FAT32 4 GiB; numbered()
    plan.py              FileMove(src,dst,drives,size,mtime,checked,problems,info,group) / Plan; make_move;
                         validate(): missing/symlink/changed, name rules, CI clashes vs disk AND within batch,
                         chains/swaps refused, FAT32 size, free space (margin min(64 MiB, 2% of drive))
    executor.py          apply_plan (precheck, mkdir ops, move = rename_noreplace, copy_move = partial copy
                         -> verify -> rename into place -> trash original; remux = ffmpeg into partial -> fsync ->
                         embed.verify -> trash original -> rename partial into place, keeps mtime/mode),
                         undo_batch (reverse order, all op kinds incl. trash and remux), recover_interrupted
                         (all op kinds), find_in_trash
    movetool.py          build_move_plan for the Files page
    emptydirs.py         find_empty_dirs (one bottom-up walk per root, read-only; leftovers desktop.ini/Thumbs.db/
                         .DS_Store/._ <= 4 KiB count as empty when wanted; symlinks, hidden, unreadable, excluded,
                         other filesystems = content), never_offered (protected_dirs + special_dirs from
                         user-dirs.dirs + photo library + own dirs; also keeps the parent), unticked (changed < 7 days
                         unless emptied_recently(history), desktop.ini with IconResource/IconFile), build_plan ->
                         action "rmdir" rows (info dirs deepest-first incl. itself, leftovers). executor
                         _remove_folder re-lists first (name_key), leftovers -> trash ops, then rmdir ops
    space.py             look_space (one read-only pre-order walk per root: Folder ids id..end = subtree; per-folder
                         bytes (st_blocks) / files / cats / newest; files >= 1 MiB and hard-linked files in numpy
                         columns; why_not: PROTECTED/HIDDEN/EXCLUDED/MOUNTED/UNREADABLE/WHOLE_ONLY, .cache/node_modules/
                         .venv tickable whole; phones and gvfs never walked; unplugged -> stale, its rows dropped).
                         freed_bytes (hard link only when every link goes), only_copy_bytes, forget (after trashing).
                         CopyIndex (HashCache.hashed_under + holders, one list per hash; drive-stats scanned_with: COPY /
                         NO_COPY / UNKNOWN, scan_words). Hidden files and ~/.cache holding our own cache not tickable.
                         folder_summary + build_plan -> trash rows; folder rows info["folder"] (files, bytes, newest)
                         + info["real"]: executor _folder_precheck re-walks (FOLDER_CHANGED), Trasher.trash(folder=True)
    phones.py            Android/MTP (and PTP camera) phones via gvfs folders (/run/user/<uid>/gvfs/mtp:host=...,
                         MEDIASWEEP_GVFS_DIR for tests): list_phones -> Phone(drive fstype "mtp"/"ptp", uuid
                         "phone:<host>", storages, media_roots DCIM/Pictures/Movies). Copy-only source: plan.validate
                         and executor refuse anything but action="copy" from a phone and any write to one
    media/parse.py       guessit -> MediaGuess(kind movie/episode/personal, title, year, season, episodes,
                         part, country, is_sample); is_personal_video (VID_/PXL_/GOPR/dates -> photo sorter)
    media/naming.py      MediaMatch; library_relpath (Plex/Jellyfin, every part through fsnames.safe_name)
    media/tmdb.py        TMDB v3 client (api_key or v4 Bearer), SQLite cache (key never stored), posters,
                         429 retry, offline -> stale cache; client_for(config) is the ONLY constructor the app
                         uses (conftest swaps it for tests/fake_tmdb.py)
    media/match.py       confidence 0-100 (title similarity 70% + year 30%, +5 origin country, -15 if two
                         near-equal candidates); SURE=75 -> ticked
    media/extras.py      subtitles (find_subtitles: next to / Subs/ / Subs/<stem>/; tags_from -> lang/forced/sdh;
                         name_subtitles -> Stem[.N].lang[.forced][.sdh].ext), is_junk, release_folders
    media/thumbs.py      thumbnails Qt can't make (and ordinary photos on a phone, off the UI thread): video
                         frame (ffmpeg), RAW embedded preview (exiftool),
                         HEIC (pillow-heif, enable_heif() registers it once); cache/thumbs keyed by path+size+mtime (empty file =
                         failed); probe() = ffprobe width/height/duration (versions.probe prefers it)
    media/opensubs.py    OpenSubtitles.com REST v1 client (Api-Key + "mediasweep vX" UA; login -> 24 h token cached
                         0600 in cache, password never written by it; sorted lower-case params; 429 retry, 401
                         re-login, 406/407 -> QuotaReached); movie_hash; client_for(config) (conftest -> fake_opensubs)
    media/embed.py       ffmpeg stream-copy remux adding subtitle tracks (mkv keeps mkv, mp4/m4v/mov -> mov_text,
                         others -> .mkv); streams()/subtitle_langs() via ffprobe; verify() (same v/a tracks, +N subs,
                         length within max(2 s, 1%), size >= 95%); lang3/lang2 via babelfish
    media/subfetch.py    build_plan: per video, langs not already inside -> own sidecar first, else OpenSubtitles
                         (moviehash + TMDB id or title/year; pick: hash match, HI pref, trusted, release words,
                         downloads; machine/AI translations and forced-only skipped). Ticked unless title-only.
                         download_for_apply (ticked rows only; quota -> untick) fills info["embed"]
    media/renamer.py     find_videos, lookup (one search per show), build_plan (into the file's own drive's
                         library root; FileMove.blockers for tool-level problems; subtitle rows info.subtitle_of;
                         junk rows action="trash" info.release_dir; plan.cleanup_dirs), prepare_apply (drop
                         extras whose video isn't going), rebuild (keeps ticks), rematch (whole show), protected_dirs
    photos/metadata.py   exiftool -json -n -G0 batches (read-only) + SQLite cache; meta_from_exiftool; date_from_name;
                         choose_date (EXIF > video UTC->local > filename > mtime; last two "guessed")
    photos/events.py     pair_files (RAW+JPEG, sidecars incl. X.CR2.xmp, Live Photo .mov / ContentIdentifier),
                         make_item, split_events (gap OR distance from running centre; drop_jumps; home joining
                         <= 36 h when both away and same place), km(); event_name (most photos' place, or
                         "A & B" in visiting order when B has >= SECOND_MIN 2 and SECOND_SHARE 20 %);
                         EventEdits (names/breaks/joins keyed by item path, so renames/merges/splits survive sliders)
    photos/places.py     offline geocoder: places.db (ABS SAL polygons in R-tree + GeoNames cities500 grid);
                         import_abs_sal (pyshp), import_geonames, name_for, search; download() plain GET;
                         with_area_names(place_of, config.area_names): member place name AND within 50 km of
                         the picked one -> area name (user's islands/parks/regions)
    photos/sorter.py     find_media (skips hidden/snap/code projects/library; videos only if camera-like),
                         mark_duplicates (exact copies of the library or earlier batch items -> blockers),
                         build_sort_plan (Year/YYYY-MM-DD Place/stamp[_NN].ext, group = event index,
                         info.folder = event folder; rows from a phone get action="copy"), mark_imported
                         (History.copied_from: imported before and not undone -> unticked), prepare_apply
                         (companions follow their main file)
    eta.py               Eta: time left from the rate over the last 20 s (smoothed rate), silent for 3 s / under 1 %,
                         new phase resets, pause()/resume(); describe() -> "about 4 min left · done around 14:32".
                         Progress has done/total (0 = unknown); exact search = "Quick check" (files) then
                         "Comparing contents" (bytes, live via full_hash on_bytes). ui/progress.show(bar, eta, ...)
    scanstats.py         per-drive numbers for Home after each duplicate scan (files, bytes by category, wasted =
                         extra copies of exact groups, scanned roots) -> cache/drive-stats.json (0600, no file names)
    history.py           history.db (batches, ops: pending->done/failed/skipped/restored, paths relative
                         to drive UUID) + plain-text logs/; write-ahead so crashes can be reconciled
    applog.py            error log: data/errors/mediasweep.log (rotating 3 x 1 MiB, dir 0700, files 0600), every line
                         through redact() (home -> ~, user in /run/media|/media -> <user>, api_key/token/password/
                         Bearer blanked); report(tb, where) -> ErrorReport(summary, details, key); install_hooks
                         (sys + threading excepthook); crash.log via faulthandler, take_previous_crash() on next start;
                         warn(msg, *args, once=key) = a worked-around problem as a WARNING (+ traceback), once per key
  ui/                    PySide6 only
    theme.py             THE design system: Colours (LIGHT/DARK, WCAG AA checked by tests), SPACE, RADIUS, TYPE,
                         MOTION_MS; ThemeManager (Fusion + palette + generated stylesheet; follows Qt colorScheme live,
                         config.ui_theme system/light/dark; reduced motion -> 0 ms). Widgets use roles
                         (set_role: muted/small/title/heading/keep/trash/review/info), set_kind (primary/big/danger/flat),
                         colour()/brush()/span(). NO hard-coded colours anywhere else (test_theme checks)
    icons.py             Lucide SVGs (resources/icons, ISC) recoloured via QIconEngine; file_icon, drive_icon_name
    widgets.py           painted Card (soft shadow), Badge, UsageBar, Legend, Donut, BarChart, IconLabel, PageHeader,
                         Stat, EmptyState; button()/tool_button(); OnTheme(owner, fn) for theme-change callbacks
                         (never connect a lambda to theme.changed: it outlives its widget)
    sidebar.py           PAGES + Sidebar/NavButton (badges, compact below COMPACT_BELOW, arrows/Enter, focus ring
                         only for keyboard focus)
    home.py              HomePage: summary strip (could free / ticked / last change + Undo), DriveCard (usage bar
                         used/duplicates/free, Tidy this drive, per-tool buttons), donut + bars, empty state, drops
    settings_page.py     Settings page: Appearance (live) + the SettingsDialog embedded (Save / Revert rebuilds it)
    wizard.py            ToolWizard: Stepper (clickable only back to Choose / to Review when results exist) +
                         ChoosePanel (drives slot, tool options, start buttons, note) / ProgressPanel (Scan and Apply:
                         bar, phase, ETA, current path, Pause/Cancel) / review / DonePanel (result + Undo, History,
                         Start again). Arranges steps only; never does file work
    main_window.py       Sidebar | QStackedWidget pages (home, duplicates, movies, photos, files, empty, history,
                         settings; show_page, Ctrl+1-8); a ToolWizard per tool (dup_wizard, movie_wizard, photo_wizard, files_wizard); one
                         DrivesPanel moved into the current wizard's Choose slot; duplicate scan/trash drive dup_wizard
                         directly (done step replaces the old popup; TrashDoneDialog is its Details…); renamer/photos
                         report via their stage/progressed/said signals (_wire/_view_stage); badges every 1 s; stats
                         saved after each duplicate scan. files_wizard (no drives panel). MainWindow mixes in:
    main_dupes.py        DuplicatesMixin: start_scan/pause/cancel, _on_finished/_on_failed, trash_selected ->
                         ConfirmTrashDialog -> TrashJob -> _trash_done (Done step)
    main_tidy.py         TidyMixin: tidy_drive/tidy_next/tidy_stop, self.tidy = {drive, step} over TIDY; TidyBar on the
                         three tool pages; drive_tool
    main_menu.py         MenuMixin: _main_menu (sidebar ☰), undo_last, show_shortcuts, focus_filter, About
                         (mixins are plain classes before QMainWindow; patch dialogs on their own class, not on main_window)
    drives_panel.py      drive list (polls /proc/self/mountinfo every 2 s), extra folders, exclusions
    dupes_view.py        ExactDupesView(kind="exact"|"similar"|"versions"): tree + preview pane; trash_requested,
                         remove_paths(). DuplicateScanJob(similar=, versions=) fills DupResult.similar/.versions;
                         extra copies of exact dupes are excluded from both
                         Cards (default) or List: both show the same marks; set_ticked(path, on) is the one place a
                         mark changes (can_select guard) for cards, list ticks and keyboard; filter hides groups in both
    dupe_cards.py        GroupCards: painted, virtualised group cards (thumbnail, name/folder/drive, size/date/details,
                         Keep/Trash badge, "Best quality" for similar/versions, ⚠ note line); click badge toggles,
                         arrows move, K keeps, Delete/T marks Trash, Enter/double-click = Compare; accessible description
    compare_dialog.py    CompareDialog(view, group index): Panel per file (SyncView: zoom relative to fit + centre as
                         fraction, so different resolutions stay framed alike; peers follow via moved signal),
                         Sharpest (Laplacian variance) / Most pixels badges, Move to Trash / Keep only this one
                         through rules.can_select, Prev/Next groups. Opened by Compare… / double-click
    trash_dialog.py      ConfirmTrashDialog (per-drive counts/space/destination, file list; Cancel is default)
    history_view.py      History tab: batches, ops, Undo whole batch / selected (executor.undo_batch), open log
    preview_table.py     PreviewTable (shared by every tool): model over Plan, tick/untick, filter, problems,
                         debounced re-validate on tick changes, apply_requested(plan); optional thumbnail hook
    empty_view.py        Empty folders page (Choose → Look → Review → Remove → Done): EmptyFoldersView(drives_panel,
                         config) .options (leftovers) / .find_btn; EmptyScanJob (finds + validates in its thread);
                         ApplyJob; History shows "N folders" (Batch.folders). Last step of Tidy
    space_view.py        Space page (Choose → Look → Review → Trash → Done): SpaceView .options/.find_btn, TreeMap of the
                         open folder + path bar (Backspace = up) + Segmented Biggest folders | Biggest files (models over
                         SpaceResult, no copies of the tree); set_ticked is the one place ticks change; footer = freed
                         + free once emptied; SpaceJob; Done has "Keep looking" (forget, no re-walk). Not in Tidy
    space_dialog.py      ConfirmSpaceDialog (per drive: biggest five inside, free now -> once emptied; no-copy total
                         in bold with scan words; unreadable warning; Cancel is default)
    treemap.py           squarify (Bruls et al.), TreeMap (MAX_BLOCKS 24 + "N smaller"; click picks, corner circle /
                         Space ticks, double-click / Enter opens; accessible description = current block), dominant_kind
    files_view.py        Files page (Choose → Look → Review → Move → Done): FolderPicker (path, drive, free space), MoveView
                         (.where in the wizard's left slot, .options, .find_btn; same stage/progressed/said signals;
                         build_move_plan in a QRunnable; Before & after | All files; one Move button)
    subtitles_dialog.py  SubtitlesDialog (Movies & TV "Add subtitles…" / Tools): FindJob -> PreviewTable -> EmbedJob
                         (download_for_apply then apply_plan)
    renamer_view.py      Movies & TV (RenamerJob -> PreviewTable with poster thumbnails), MatchDialog. .options + .find_btn
                         go on the Choose step; the view is the Review step; signals stage/progressed/said. Review
                         switch (widgets.Segmented): Matches | Before & after | All files; preview.apply_btn is moved
                         into the view's own bottom bar so Apply shows in every mode; always set plans via _set_plan
    renamer_matches.py   TitleList/TitleModel/TitleDelegate: one row per movie/show (poster, kind + episodes, confidence
                         pill keep/review/muted, problems or destination, Rename/Skip/Some/Can't move toggle). Toggling
                         goes through PreviewModel.setData, so validation is the same as ticking rows
    plan_views.py        BeforeAfter: ticked rows of any Plan as Now/After folder trees (drive ▸ folders ▸ file, sizes),
                         trash rows under "Trash"; picking a file selects its twin; first 20,000 rows only
    settings_dialog.py   File > Settings: TMDB key (+Test), language, library folder per drive, folder names,
                         Photos tab: home area (offline place search or lat,lon) + radius, Area names tab
    area_names.py        AreaNamesEditor (list, Add/Edit/Remove) + AreaDialog (name + places via Places.search)
    photos_view.py       Photos & Videos (.options, .find_btn, .phone_btn on Choose; same stage/progressed/said): PhotoScanJob (+ duplicate check), event list (one row per event;
                         Rename/Merge/Split here/Reset) + Photos|List|Map|Before & after tabs, sliders re-split live,
                         PlacesDialog, Sort. self.events (QTreeWidget, hidden) stays the source of truth for events;
                         event_cards shares its model + selection. apply_btn lives in the view's bottom bar
    photo_events.py      EventsMixin for PhotosView: regroup (events -> sort plan, list, map), _summary, Rename/Merge/
                         Split here/Reset
    photo_common.py      thumbnail (row thumbnails), PathLabel (middle-elided), when/count_text/details
    places_dialog.py     PlacesDialog (one-time place-name download)
    photo_cards.py       EventCards (event rows as cards: 2x2 mosaic, place, when(), counts, flags, Sort/Skip pill ticks
                         the whole event via PreviewModel.setData; data in ROLE_CARD) and PhotoGrid (thumbnails of the
                         PreviewTable's proxy, shared selection, companions hidden, badge/Enter/X ticks one photo,
                         Space/double-click = Quick Look)
    errors.py            ErrorDialog (plain message, summary, Show details, Copy details, Open log folder, Close) +
                         Reporter (any thread -> UI thread, one dialog at a time, same problem shown once a session);
                         install() in app.py; show_failure(tb, where, parent) for every job's failed signal;
                         open_log_folder (main menu > Open error log folder)
    toast.py             Toaster(window).show(text, kind ok/info/warn, action=(label, fn)): bottom-centre, max 3,
                         pause on hover, screen-reader Alert; main_window.toast(). Never the only place a result is said
    quick_look.py        quick_look(parent, paths, index, follow): Space in dup cards / photo grid / file list (context
                         menu); arrows step and move the list's selection via follow; reads only
    file_actions.py      open_file, show_in_folder (FileManager1.ShowItems over the session bus, else the folder),
                         copy_path, file_menu(parent, path, quick_look, extra) = right-click menu everywhere
    shortcuts.py         SHORTCUTS (the F1 list) + ShortcutsDialog; global keys bound in main_window
    drops.py             DropZone(page, text, on_drop): folders only, overlay while dragging; main_window.drop_zones
    welcome.py           WelcomeDialog (first start: three promises + where to start); app.py shows it once
    ui_state.py          ui-state.json in config dir (0600): geometry, page, sidebar, dup tab/mode, movies view,
                         photos tab, Files folders, welcome_seen. main_window.save_state (close) / restore_state (app.py)
    map_view.py          QGraphicsView map: offline lat/lon grid by default; OSM tiles only after a Yes
                         (config.map_tiles_online), z/x/y only, 2 at a time, cached in cache/tiles, fetched when
                         the view settles (120 ms), old zoom level kept until the new one is complete.
                         cluster_points (screen-space, CLUSTER_PX 30, biggest first) -> _Marker per cluster (count
                         + "X + N more", label hidden if it'd overlap a bigger one); _Canvas.glide() animates
                         (log scale, OutCubic; wheel keeps the point under the mouse; ANIM_MS/FIT_MS, tests set 0)
    thumb_loader.py      ThumbLoader (2 threads): pixmap(path, size) -> cached or None + ready(path) later;
                         used by the Photos list (PreviewModel.update_rows) and the Duplicates preview pane
    workers.py           QRunnable wrappers; signals carry results back to the UI thread
  resources/mediasweep.svg  app icon (package data; window icon and .deb icon)
packaging/               build-deb.sh [--check]: wheels for app + deps -> /opt/mediasweep/wheels, postinst builds
                         /opt/mediasweep/venv offline, /usr/bin/mediasweep launcher, .desktop, hicolor icon;
                         debian/{control.in,postinst,prerm,postrm,copyright}. Build on the target Ubuntu (same Python)
demo/                    make_demo.py (made-up demo folder: Lisbon/Sintra/Porto photos, dups, similar, movie names);
                         screenshots.py (offscreen, temp HOME, fake drive + fake TMDB -> docs/screenshots/*.png)
.github/workflows/       tests.yml (every push/PR: Python 3.12 + 3.14 on ubuntu-24.04, pyflakes, pytest; also
                         workflow_call), release.yml (tag vX.Y.Z = __version__ -> tests -> build-deb --check in
                         ubuntu:26.04 container -> GitHub Release with .deb + SHA256SUMS, notes from
                         packaging/release-notes.md). .deb Depends pins python3 to the build's minor version
tests/                   pytest; conftest isolates XDG dirs, provides make_drive/present/write
```

## Run & test

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/mediasweep
.venv/bin/pytest -q            # UI tests run offscreen
.venv/bin/pytest -m fs         # opt-in: real FAT32/exFAT/NTFS images via udisksctl loop-setup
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
- Tests never touch the real Trash: conftest points XDG_DATA_HOME at a temp dir.
  `fake_topdirs(*roots)` makes temp folders behave as separate filesystems for Trasher.
- Op kinds in history: trash, move (same drive), copy_move (other drive), copy (phone import: verified copy,
  original untouched; undo trashes the copy and needs only the library drive), remux (subtitles embedded; dst_size =
  new file's size, trash_rel = original), mkdir, rmdir (a folder the batch
  left empty; undo recreates it). A FileMove with action="trash" goes to its drive's Trash inside any Plan. Paths are stored
  relative to their drive; copy_move also stores dst_drive_uuid and trash_rel (original's Trash spot).
- Unexpected errors: a job's `failed` handler calls `errors.show_failure(tb, "what it was doing", self)`; never put
  a raw traceback in a QMessageBox. Anything written to the error log goes through applog (redacted).
  Never swallow an error silently: an expected fallback gets a comment saying why (unknown language code, FUSE without
  dir fsync, missing optional file); anything else calls applog.warn(..., once=...) or shows it via errors.
- New tools should: build a Plan with make_move -> validate -> show PreviewTable -> ApplyJob ->
  reload History. In the UI: a view with stage/progressed/said signals inside a ToolWizard (main_window._wire). Never call os.rename/shutil.move directly.
- FAT/exFAT can't store dates before 1980 and keep mtimes to 2 s; compare with tolerance.
- Ubuntu 26.04 mounts removable media under /run/media/<user>/ (not /media/<user>/);
  nothing should assume either, always use lsblk mount points.
- Commit after each phase with tests passing; update this file's Status section.
- Tests: never call monkeypatch.undo() or touch os.environ by hand; conftest's isolation has its own MonkeyPatch, but
  use monkeypatch.context() for temporary patches anyway. (A test once undid the isolation and wrote to the real
  history.db.)
- UI colours, sizes and durations come from ui/theme.py only. Text pairs must stay >= 4.5:1 in both themes.
- CI runs as uid 1001: tests must not assume `.Trash-1000` unless they build Trasher(uid=1000). The release
  container (ubuntu:26.04) is minimal: anything Qt needs for the offline check goes in release.yml's apt list.
- Releasing: bump the version (pyproject, __init__, README, docs/SETUP.md), commit, push, then
  `git tag vX.Y.Z && git push origin vX.Y.Z` (only when the owner asks for a release).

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
- Place names are suburb/town level (e.g. "Sintra", not the park around it); user
  can rename in the preview. Island/park names: the owner chose their own area names (Settings › Area
  names, 2026-12-14) over downloading park/island data.
- Packaging: .deb installing to /opt/mediasweep with its own venv, depends on
  libimage-exiftool-perl; ffmpeg recommended.
- Phase 6 is split into 6a (dates, pairing, events, places, sliders) and 6b
  (map, edit/merge/split, dup-scan-first).
- Repo: `fipity/mediasweep`, public since 2026-12-14 (owner approved after a history scan).

## Status

- **Phase 1 done**: drives, scanning, cache, exact duplicates, keep rules, UI.
- **Phase 2 done**: freedesktop Trash (per-drive `.Trash-<uid>`), last-copy guard
  enforced again at run time, pre-trash re-verification, confirmation dialog,
  history.db + text logs, History tab with restore, crash reconciliation on start.
  59 tests + 3 opt-in real-filesystem tests (FAT32, exFAT, NTFS all passing).
- **Phase 3 done**: fsnames, fsops (no-overwrite rename, verified copy), Plan + validate,
  executor (apply/undo/recover for all op kinds), PreviewTable, Tools > Move files to a folder,
  History Undo. 115 tests + 6 opt-in real-filesystem tests (FAT32/exFAT/NTFS).
- **Phase 4 done**: guessit parsing + camera-video detection, TMDB client (cache, posters, Bearer or
  api_key), confidence matching, Plex/Jellyfin names, per-drive library roots, Movies & TV tab, Change
  match dialog (whole show), Settings dialog, TMDB attribution in About and README. 133 tests + 6 fs.
- **Phase 4 fixes after first real run**: `.ts` needs MPEG-TS sync bytes (TypeScript isn't video), renamer
  skips hidden folders/~/snap/node_modules, year-less movie guesses never auto-ticked, confirm dialog lists
  source folders (No is default). Qt signals carrying byte counts use `object` (Qt int is 32-bit).
- **Phase 5 done**: subtitles follow their video, empty release folders removed (rmdir op), opt-in junk
  clean-up to Trash (only in release folders). Options on the Movies & TV tab, saved in config.
  153 tests + 6 fs.
- **Phase 6a done**: dates, pairing, events, home area, offline places (download on request), sliders,
  sort plan with bursts, Photos & Videos tab. mtime-only dates never ticked. 172 tests (+1 needs exiftool)
  + 6 fs.
- **Phase 6b done**: map tab (offline grid, opt-in OSM tiles with warning), rename/merge/split events (edits
  survive sliders), exact-duplicate check before sorting (vs library and within the batch, rows blocked).
  178 tests + 6 fs. Video thumbnails (ffmpeg) deferred: ffmpeg isn't on the owner's laptop yet.
- **Phase 7 done**: similar photos (dHash + colour layout, numpy pair search: 50k photos ~9 s) and the same
  movie/episode in different quality (name grouping, exiftool height/length, unsafe groups never auto-ticked),
  both through the existing trash/guard/history. New deps: Pillow, numpy (HEIC only with optional pillow-heif).
  187 tests + 6 fs.
- **Phase 8 done**: .deb (103 MB, offline venv on install, checked with --check), icon + desktop entry, demo
  folder builder, screenshots from it. 189 tests + 6 fs. v1 complete.
- **Public since 2026-12-14** (owner approved after the secret/personal-data scan of files and full history:
  nothing found). Keep it that way: no secrets, personal paths or real GPS in commits.
- **After v1**: video/RAW thumbnails (ffmpeg, exiftool preview) in the Photos list and Duplicates pane, ffprobe
  for version quality, subtitles trashed/restored with a lower-quality movie. 196 tests + 6 fs.
- **Add subtitles (0.2.0)**: OpenSubtitles.com + own sidecars embedded into the video (remux op, undoable),
  Settings > Subtitles (key, login, languages, SDH). 209 tests + 6 fs.
- **Side-by-side compare (0.3.0)**: Duplicates > Compare… for exact and similar groups. 214 tests + 6 fs.
- **Time left (0.3.1)**: every progress display shows an estimate and finish time. 222 tests + 6 fs.
- **Map (0.3.2)**: nearby events merge into one dot until zoomed in, labels never overlap, smooth zoom.
  229 tests + 6 fs.
- **0.3.3**: Settings examples are neutral (the demo's Lisbon), not the owner's area.
- **Free space after trashing (0.3.4)**: confirm shows free now → once emptied; a summary after each trash
  (per drive: moved, Trash holds, free once emptied, Open Trash). The app never empties the Trash. 231 tests + 6 fs.
- **Two-place event names (0.3.5)**: names come from the photos' own places, not the centre; "A & B" when a
  second place has a fair share. 236 tests + 6 fs.
- **HEIC bundled (0.3.6)**: pillow-heif is a required dependency (in the .deb; licences of its bundled libheif,
  libde265 LGPLv3 and x265 GPLv2+ in debian/copyright). Compare opens HEIC at full size. 239 tests + 6 fs.
- **Area names (0.3.7)**: Settings › Area names groups places under your own name (island, park, region);
  config.area_names. 243 tests + 6 fs.
- **CI + releases**: GitHub Actions tests every push; tags publish the .deb as a GitHub Release.
- **Redesign phase 1 (mockup)**: theme tokens + generated stylesheet, light/dark following Ubuntu live, Lucide icons,
  new app icon, sidebar shell, Home dashboard with drive cards and charts. Tool pages keep their old insides (restyled)
  until phases 2-7. `demo/screenshots.py --set shell --themes light,dark --out DIR`. 264 tests + 6 fs.
- **Redesign phase 2 (wizards)**: Duplicates, Movies & TV and Photos & Videos are step pages (Choose → Scan →
  Review → Trash/Rename/Sort → Done) with a progress card (Pause/Cancel, time left) and a Done card with Undo.
  `demo/screenshots.py --set wizard`. 269 tests + 6 fs.
- **Redesign phase 3 (duplicate cards)**: Duplicates review shows each group as a card with Keep/Trash badges
  (struck-through names for Trash), a List view with the old columns, name filter, keyboard marking. 274 tests + 6 fs.
- **Redesign phase 4 (Movies & TV review)**: Matches list with posters and confidence, Before & after trees, the
  file list; one Apply button for all three. 279 tests + 6 fs.
- **Redesign phase 5 (photo events)**: event cards with mosaics, a photo grid for the picked event, Before & after;
  one Sort button for all tabs. 285 tests + 6 fs.
- **Redesign phase 6 (Files + Tidy)**: Files page is a wizard (from/into pickers, Before & after); "Tidy this drive"
  walks Duplicates → Movies & TV → Photos with a TidyBar (Next / Stop) and a Next button on each Done step.
  289 tests + 6 fs.
- **Redesign phase 7 (polish)**: toasts, Quick Look (Space), right-click menus, main menu (sidebar ☰), shortcuts
  (Ctrl+O/F/Z/B, F1 list), drop folders on any tool page, welcome on first start, remembered window state.
  297 tests + 6 fs.
- **Phone import (0.4.0)**: Photos & Videos > Import from phone… (gvfs MTP/PTP, copy-only, earlier imports and
  library copies skipped, phone thumbnails made in the background). 252 tests + 6 fs. Not yet tried with a real
  phone.
- **Redesign phase 8 (0.5.0)**: accessible names on every control (tests walk each page), small-window fixes (wrapping
  hints, middle-elided paths), "~" for home paths in the Duplicates pane and Trash confirmation, Done buttons wrap
  into rows, README screenshots + `docs/demo.gif` (`demo/screenshots.py --set gif`), `docs/showcase.md` (30 s Reel
  shot list). 301 tests + 6 fs.
- **Error log**: unexpected errors (UI thread, worker threads, background jobs, start-up) are written to a private,
  redacted log and shown once in a plain dialog (Copy details, Open log folder); hard crashes are caught by
  faulthandler and mentioned on the next start. Main menu > Open error log folder. 311 tests + 6 fs.
- **UI split**: main_window.py (851 -> ~480 lines) and photos_view.py (807 -> ~460) split into mixins and helper
  modules (main_dupes, main_tidy, main_menu, photo_events, photo_common, places_dialog); no behaviour change.
  311 tests + 6 fs.
- **Similar videos**: Duplicates > Also look for: Similar videos (needs ffmpeg, off by default:
  config.find_similar_videos). Re-encoded/resized copies of a clip, shown in the "Similar photos & videos" tab.
  Card detail lines drop the size before cutting the details. 316 tests + 6 fs.
- **0.6.0 released**: first release since 0.3.7 (redesign, phone import, error log, similar videos).
- **Silent failures logged**: a failed crash recovery (start / drive plug-in) is shown once and logged each try;
  remux losing the original's date/permissions, undo of folders, HEIC loader, thumbnails, Compare, similar-photo
  read errors, corrupt ui-state/drive-stats files and failed saves go to the log as warnings. 321 tests + 6 fs.
- **0.6.1 released**: the silent-failure logging.
- **Faster similar videos**: one decoding thread per ffmpeg and up to 8 at once (2.2x), a shape check, and a first
  look at the middle frame before the other four; same groups. A made-up worst case (22 clips of ~10 s): 8.4 s ->
  2.7 s, 110 -> 77 frames. 323 tests + 6 fs.
- **0.6.2 released**: the faster similar-videos scan.
- **Parallel video lengths**: ffprobe runs WORKERS at once too; 400 videos 22.9 s -> 3.4 s. A drive unplugged while
  reading lengths is marked stale and nothing of it is cached. 325 tests + 6 fs.
- **0.6.3 released**: video lengths read in parallel.
- **Read-only folders**: files in a read-only folder (on NTFS usually a folder Windows customised: desktop.ini + the
  read-only flag, which Linux obeys) are left alone with the reason before trashing or moving, instead of failing one
  by one; one such file no longer blocks a whole drive's trashing. 331 tests + 6 fs.
- **0.6.4 released**: read-only folder check.
- **Empty folders**: its own page (Ctrl+6) and the last step of Tidy. Finds top-most empty folders (leftovers
  optional), never offers drive tops, chosen roots, home's special folders, libraries, projects or own folders;
  removes them through the executor (leftovers to the Trash, rmdir ops), all undoable. Phones (also gvfs folders
  added by hand) are refused in find, validate and the executor; a row whose path now resolves elsewhere is skipped.
  359 tests + 6 fs.
- **Empty folders polish**: Done counts every removed folder (as History does), the review explains read-only folders
  (NTFS hint), a leftover that grew since the preview leaves its row alone. 362 tests + 6 fs.
- **0.7.0 released**: Empty folders.
- **Space**: its own page (Ctrl+7; History Ctrl+8, Settings Ctrl+9) and a Home drive-card button. A block map and the
  biggest folders / files of a drive; tick whole folders or single files for the Trash (one rename per folder,
  re-checked just before), marks files the last duplicate scan found a copy of. 416 tests + 6 fs.
- **0.8.0 released**: Space (and the Empty folders polish).
