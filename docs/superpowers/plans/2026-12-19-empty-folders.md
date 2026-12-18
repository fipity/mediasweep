# Empty Folders Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A sidebar page "Empty folders" that finds empty folders on chosen drives/folders, previews them, and removes
the ticked ones undoably; also the last step of Tidy this drive.

**Architecture:** Pure-Python core (`core/emptydirs.py`) walks folders bottom-up once and returns top-most empty
folders; a `Plan` of `FileMove(action="rmdir")` rows goes through `plan.validate` and `executor.apply_plan`, which
trashes leftovers and `os.rmdir`s folders as journaled `trash`/`rmdir` ops (undo already exists for both). The UI is a
view with stage/progressed/said signals inside a `ToolWizard`, wired by `main_window._wire`, like Files.

**Tech Stack:** Python 3.12+, PySide6, pytest/pytest-qt (offscreen).

**Spec:** `docs/superpowers/specs/2026-12-19-empty-folders-design.md`

## Global Constraints

- The scan writes nothing. Folders are removed only with `os.rmdir` (refuses non-empty); leftover files only go to the
  Trash via `Trasher`; never `os.remove`/`unlink`/`shutil.rmtree` on user data.
- Plan → preview → `executor.apply_plan` → History → Undo; every removed folder is an `rmdir` op, every leftover a
  `trash` op.
- Symlinks are never followed; a symlink counts as content. Other filesystems mounted inside a root are not crossed.
- Phones (`phones.PHONE_FSTYPES`) are never scanned.
- Leftovers: `desktop.ini`, `Thumbs.db`, `ehthumbs.db`, `.DS_Store` (case-insensitive), and `._*` files ≤ 4096 bytes.
  `folder.jpg` is not a leftover. Option `config.empty_folders_leftovers: bool = True`.
- Unticked: changed within 7 days (unless mediasweep moved files out of it in that time); a `desktop.ini` with
  `IconResource=` or `IconFile=`.
- No Qt imports in `core/`. Colours/sizes from `ui/theme.py` only. Accessible names on every control.
- Error handling per CLAUDE.md: unexpected errors via `errors.show_failure`; expected fallbacks commented.

## Review Focus

- A file is added to a folder after the preview: that row is skipped with "Something was added since the preview"
  and nothing in it is touched (Task 2 test `test_file_added_after_preview_skips_row`).
- The drive is unplugged mid-scan: no rows from it, `stale_drives` holds it, no crash (Task 1 test
  `test_unplugged_drive_mid_scan`).
- A subfolder can't be read: it and every folder above it are not offered (Task 1 test `test_unreadable_is_not_empty`).
- A symlink (to a file or a folder) inside: not empty, and the link target is never walked (Task 1 test
  `test_symlink_is_content_and_not_followed`).
- On NTFS/FAT, leftover names differ in case between scan and removal (`THUMBS.DB`): still recognised (Task 2 test
  `test_leftover_names_case_insensitive_on_recheck`).

---

### Task 1: Find empty folders (core)

**Files:**
- Create: `src/mediasweep/core/emptydirs.py`
- Modify: `src/mediasweep/core/photos/sorter.py` (rename `_ProjectCheck` → `ProjectCheck`, keep `_ProjectCheck = ProjectCheck`)
- Modify: `src/mediasweep/core/config.py` (add `empty_folders_leftovers: bool = True`)
- Test: `tests/test_emptydirs.py`

**Interfaces:**
- Consumes: `scanner.ScanControl`, `Progress`, `ALWAYS_SKIP_DIRS`, `excludes_for_root`, `is_excluded`,
  `default_drive_present`, `DRIVE_GONE_ERRNOS`, `DriveGone`; `media.renamer.protected_dirs(roots, drives, config)`;
  `photos.sorter.ProjectCheck(stop_at)`, `drives.drive_for_path`, `phones.PHONE_FSTYPES`.
- Produces:
  ```python
  LEFTOVER_NAMES = {"desktop.ini", "thumbs.db", "ehthumbs.db", ".ds_store"}
  APPLEDOUBLE_MAX = 4096
  RECENT_DAYS = 7
  def is_leftover(name: str, size: int) -> bool
  def special_dirs(home: str | None = None) -> set[str]   # home + XDG user dirs from ~/.config/user-dirs.dirs
                                                          # (English names as fallback) + ~/snap
  def never_offered(roots: list[str], drives: list[Drive], config: Config) -> set[str]
  @dataclass
  class EmptyDir:
      path: str
      drive: Drive
      inner: list[str]       # empty folders inside, deepest first (path itself not included)
      leftovers: list[str]   # leftover files in path or below
      mtime_ns: int          # newest mtime of path and inner
      unticked: str = ""     # "Changed this week" / "Has a custom Windows icon" / ""
  @dataclass
  class EmptyResult:
      dirs: list[EmptyDir]
      looked: int = 0
      stale_drives: set[str] = field(default_factory=set)
      errors: list[tuple[str, str]] = field(default_factory=list)
  def find_empty_dirs(roots: list[str], drives: list[Drive], config: Config, *, leftovers: bool = True,
                      recently_emptied: set[str] = frozenset(), now_ns: int | None = None,
                      control: ScanControl | None = None, progress: Callable[[Progress], None] | None = None,
                      drive_present: Callable[[Drive], bool] = default_drive_present) -> EmptyResult
  ```
  `progress` gets `Progress(phase="Looking at folders", done=looked, total=0, current=path)` every 256 folders.
  Results sorted by path.

- [ ] **Step 1: Write the failing tests** in `tests/test_emptydirs.py` (fake drive with `make_drive`, a `Config()`):
  - `test_plain_and_nested_empty`: `A/` empty and `B/x/y/` empty → dirs == [A, B] with B.inner == [B/x/y, B/x].
  - `test_real_file_anywhere_below_means_not_empty`: `C/x/photo.jpg` → C and C/x absent.
  - `test_leftovers_count_as_empty_only_with_option`: `D/Thumbs.db`, `D/sub/.DS_Store`, `D/._a.jpg` (100 bytes) →
    with `leftovers=True` D offered, `sorted(D.leftovers)` == those three; with `leftovers=False` D absent;
    `E/folder.jpg` never offered; `F/._big` of 5000 bytes never offered.
  - `test_symlink_is_content_and_not_followed`: `G/link -> /elsewhere/dir` → G absent; the link target never listed
    (patch `os.scandir` to record paths).
  - `test_hidden_folders_are_content_and_never_entered`: `H/.config/` empty → H absent and `.config` not offered.
  - `test_unreadable_is_not_empty`: `I/locked/` chmod 000 (skip if root) → I and I/locked absent;
    `result.errors` has I/locked.
  - `test_never_offered`: drive root, the chosen root itself, `~/Downloads` (via `special_dirs(home=tmp)` with a
    `user-dirs.dirs` that maps `XDG_DOWNLOAD_DIR="$HOME/Descargas"` → "Descargas" protected, "Downloads" too),
    a library root from `config.library_roots`, the photo library, mediasweep's own folders (`paths.config_dir()`,
    `cache_dir()`, `data_dir()` pointed inside the drive via the `MEDIASWEEP_*_DIR` env set by conftest),
    `proj/build/` inside a folder holding
    `pyproject.toml`, `$RECYCLE.BIN/`, `.Trash-1000/`, and a `config.excluded` folder → none offered.
  - `test_unticked_reasons`: folder with mtime now - 2 days → `unticked == "Changed this week"`; same but in
    `recently_emptied` → `unticked == ""`; mtime 30 days ago → `""`; `desktop.ini` containing `IconResource=x` →
    `"Has a custom Windows icon"`.
  - `test_unplugged_drive_mid_scan`: `drive_present` returns False after the first `os.scandir` OSError (remove the
    root during the walk via a patched scandir) → `stale_drives == {uuid}`, `dirs == []`.
  - `test_cancel`: `control.cancel()` from the first progress callback → raises `Cancelled`.
  - `test_phone_drive_skipped`: a drive with `fstype="mtp"` among roots → nothing walked there.

- [ ] **Step 2: Run** `.venv/bin/pytest -q tests/test_emptydirs.py` — expect ImportError/failures.

- [ ] **Step 3: Implement `core/emptydirs.py`.** Walk each root with an explicit stack (like `scanner._walk_root`),
  then decide bottom-up: a folder is empty iff it has no entries other than leftovers (when enabled) and empty
  subfolders; symlinks, other file types, hidden entries, unreadable folders and excluded/skip folders make it (and
  every ancestor) not empty. Protected folders (`never_offered`) and anything inside a code project are never
  offered, and a protected folder makes its parent *not empty* (it must stay, so its parent can't be removed).
  Report only top-most offerable empty folders. `special_dirs` parses `XDG_*_DIR="$HOME/…"` lines (ignore others; missing file → English names).

- [ ] **Step 4: Run** the tests — all pass; `.venv/bin/pyflakes src tests`.

- [ ] **Step 5: Commit** `git add -A && git commit -m "Empty folders: find them (core)"` (+ attribution line).

### Task 2: Remove them through the Plan and executor (core)

**Files:**
- Modify: `src/mediasweep/core/emptydirs.py` (add `build_plan`, `emptied_recently`)
- Modify: `src/mediasweep/core/plan.py` (`FileMove.action` doc + `validate` branch)
- Modify: `src/mediasweep/core/executor.py` (`apply_plan` branch + `_remove_folder`)
- Modify: `src/mediasweep/core/history.py` (`Batch.folders`)
- Test: `tests/test_emptydirs_apply.py`

**Interfaces:**
- Consumes: Task 1's `EmptyResult`, `EmptyDir`; `plan.make_move`, `Plan`; `fsops.locked_folder`,
  `fsops.READ_ONLY_FOLDER`; `fsnames.family/name_key`; `History`, `Trasher`.
- Produces:
  ```python
  def build_plan(result: EmptyResult) -> Plan   # kind "empty-folders", title f"Remove {n} empty folder(s)";
      # one FileMove(src=dst=folder, action="rmdir", checked=not d.unticked,
      #   info={"dirs": d.inner + [d.path], "leftovers": d.leftovers, "details": ..., "unticked": d.unticked})
      # details: "empty" | "N empty folders inside" | "only desktop.ini, Thumbs.db" (+ " · Changed this week")
  def emptied_recently(history: History, drives: list[Drive], days: int = RECENT_DAYS,
                       now: float | None = None) -> set[str]   # absolute folders that were the source of done
                       # trash/move/copy_move ops in the last `days`, and all their ancestors below the mount point
  Batch.folders: int = 0   # done/restored rmdir ops (new last SELECT column)
  ApplyReport: rmdir rows add to report.removed_dirs (each folder) and report.trashed (each leftover); report.done += 1 per row
  ```
  Skip reason text: `"Something was added since the preview"`.

- [ ] **Step 1: Write the failing tests** in `tests/test_emptydirs_apply.py` (fake drive + `fake_topdirs` Trasher +
  `History` in tmp, as in `tests/test_trash_runner.py`):
  - `test_apply_and_undo_round_trip`: tree `A/` empty, `B/x/y/` + `B/Thumbs.db`, find → build_plan → validate →
    apply_plan → A, B gone, `Thumbs.db` in the drive's Trash, `[o.op for o in history.ops(id)]` ==
    `["rmdir", "trash", "rmdir", "rmdir", "rmdir"]` (A; then B's leftover, B/x/y, B/x, B); `history.batch(id).folders == 4`; then `executor.undo_batch` → the same tree and file bytes
    exist again.
  - `test_file_added_after_preview_skips_row`: after build_plan, write `B/x/new.txt` → apply → B, B/x, B/x/y and
    `Thumbs.db` untouched; `report.failed == [(B, "Something was added since the preview")]`; A still removed.
  - `test_validate_problems`: folder replaced by a symlink → problem; parent read-only →
    `[fsops.READ_ONLY_FOLDER]`; a row with leftovers whose own folder is read-only (desktop.ini + chmod 555) →
    `[fsops.READ_ONLY_FOLDER]`; untouched row → `[]`.
  - `test_leftover_names_case_insensitive_on_recheck`: drive `fstype="ntfs3"`, leftover recorded as `Thumbs.db`,
    renamed on disk to `THUMBS.DB` before apply → still removed (re-check compares with `name_key`).
  - `test_unticked_rows`: an `EmptyDir` with `unticked="Changed this week"` → row `checked is False`.
  - `test_emptied_recently`: a done trash op of `Pics/2019/a.jpg` 2 days ago → `{…/Pics/2019, …/Pics}`; same op 10
    days ago → empty set.

- [ ] **Step 2: Run** `.venv/bin/pytest -q tests/test_emptydirs_apply.py` — expect failures.

- [ ] **Step 3: Implement.** `validate`: an `rmdir` branch placed before the regular-file check (lstat is a real
  folder, not a symlink; parent and — with leftovers — the folder not `locked_folder`; `continue`). `apply_plan`:
  `rmdir` rows bypass `_precheck` and call `_remove_folder(m, history, batch, next_seq, trasher, report)`, which
  re-lists every folder in `info["dirs"]` and allows only recorded leftovers (by `name_key` for the drive's family)
  and recorded inner folders; anything else: write no op, append `(m.src, "Something was added since the preview")`
  to `report.failed`, and return. Then trash leftovers (`trash` ops, same as `_trash`), then `os.rmdir` each folder in
  `info["dirs"]` order, each an `rmdir` op (DONE or FAILED with strerror; stop the row at the first failure).
  `Batch.folders`: extra SELECT column `COALESCE(SUM(CASE WHEN o.status IN ('done','restored') AND o.op='rmdir'
  THEN 1 END), 0)` appended after `freed`.

- [ ] **Step 4: Run** the new tests plus `tests/test_executor.py tests/test_history*.py` — all pass.

- [ ] **Step 5: Commit** `"Empty folders: remove and undo through the executor"`.

### Task 3: The page

**Files:**
- Create: `src/mediasweep/ui/empty_view.py`
- Create: `src/mediasweep/resources/icons/folder-x.svg` (Lucide, ISC, same style as `folder.svg`)
- Modify: `src/mediasweep/ui/workers.py` (`EmptyScanJob`)
- Modify: `src/mediasweep/ui/preview_table.py` (column "After" and tooltip show "Removed" for `rmdir`)
- Modify: `src/mediasweep/ui/history_view.py` (count column shows `f"{b.folders} folders"` for kind "empty-folders")
- Modify: `src/mediasweep/ui/sidebar.py` (`PAGES` gains `("empty", "Empty folders", "folder-x", "Find and remove
  empty folders")` after files)
- Modify: `src/mediasweep/ui/shortcuts.py` (`"Ctrl+1 … Ctrl+8"`, list includes Empty folders)
- Modify: `src/mediasweep/ui/main_window.py` (view + `empty_wizard`, page, drop zone, `_view_stage` titles)
- Test: `tests/test_empty_ui.py`

**Interfaces:**
- Consumes: Task 1 `find_empty_dirs`, Task 2 `build_plan`, `emptied_recently`; `ApplyJob`; `ToolWizard`, `_wire`.
- Produces:
  ```python
  class EmptyFoldersView(QWidget):          # the Review step; .options and .find_btn go on Choose
      stage = Signal(str); progressed = Signal(str, int, int, str); said = Signal(str); applied = Signal()
      def __init__(self, drives_panel, config: Config, parent=None)
      def find(self, roots: list[str] | None = None) -> None   # roots default: drives_panel.selected_roots()
      def apply(self, plan: Plan) -> None                     # confirm, then ApplyJob
      def cancel(self) -> None
      last_report: ApplyReport | None; last_message: str
      options: QWidget  # QCheckBox "Count folders with only Windows/Mac leftovers as empty" (saved to config)
      find_btn: QPushButton  # "Look for empty folders", icon "folder-search" or "scan-search"
  class EmptyScanJob(QRunnable)   # signals: progress(Progress), finished(object EmptyResult), failed(str)
  ```
  Wizard steps `["Choose", "Look", "Review", "Remove", "Done"]`; PreviewTable `apply_label="Remove"`; summary line
  "N empty folders on M drives"; confirmation: "Remove N empty folders? Leftover files (K) go to the Trash. You can
  put everything back from History." (No is default). Done message: "Removed N folders" + " (K leftover files to the
  Trash)" when K. Scan progress title "Looking for empty folders", icon "folder-x", safe text "Nothing on your drives
  changes while this runs."; apply title "Removing empty folders".

- [ ] **Step 1: Write the failing tests** in `tests/test_empty_ui.py` (qtbot, offscreen, `MainWindow` as in
  `tests/test_wizard.py`):
  - `test_page_and_shortcut`: `"empty"` in `mw.pages` and `mw.drop_zones`; sidebar order has it after files; Ctrl+6
    shows it; F1 list text contains "Empty folders".
  - `test_find_review_remove_done_undo`: fake drive with `A/` empty and `B/Thumbs.db`; `view.find([root])`, wait for
    stage "review" → 2 rows, both ticked, column "After" == "Removed"; patch the confirm (`QMessageBox.question` on
    the view's module) to Yes, `view.apply(view.preview.plan)` → stage "done", A and B gone; History lists the batch
    with "2 folders"; Undo from the Done panel (patched Yes) → A and B back.
  - `test_option_saved`: untick the leftovers box → `config.empty_folders_leftovers is False` after a find.
  - `test_accessible_names`: every QAbstractButton/QCheckBox under the page has an accessible name or text.
  - `test_failure_shows_error_dialog`: `find_empty_dirs` patched to raise → `errors.show_failure` called once with
    "looking for empty folders".

- [ ] **Step 2: Run** — expect failures.

- [ ] **Step 3: Implement** following `files_view.MoveView` / `renamer_view` (token for stale results, `_set_plan`,
  `preview.apply_btn` in the bottom bar, `errors.show_failure(tb, "removing empty folders", self)` on apply failure).

- [ ] **Step 4: Run** the new tests and the whole suite (`.venv/bin/pytest -q`), pyflakes, and
  `QT_QPA_PLATFORM=offscreen .venv/bin/python demo/screenshots.py --set wizard --out <scratch>` (still runs).

- [ ] **Step 5: Commit** `"Empty folders: the page"`.

### Task 4: Tidy step and docs

**Files:**
- Modify: `src/mediasweep/ui/main_tidy.py` (`TIDY` gains `("empty", "Empty folders")`; `drive_tool("empty", drive)` →
  show page, `self.empty.find([drive.mountpoint])`; module docstring)
- Modify: `src/mediasweep/ui/main_window.py` (`_view_stage` Done gets `_tidy_action()` for the empty wizard too)
- Modify: `README.md` (section "Empty folders" under Features, the never-offered list in plain words, undo note:
  date/permissions not restored), `CLAUDE.md` (layout lines for emptydirs.py and empty_view.py, Status entry)
- Test: `tests/test_empty_ui.py` (add), existing `tests/test_tidy*.py`

- [ ] **Step 1: Write the failing test** `test_tidy_ends_with_empty_folders`: start Tidy on a fake drive, call
  `tidy_next()` three times → page "empty" shown and a scan started for that drive; the Done step's actions include
  "Finish tidying"; `len(mw.TIDY) == 4`.
- [ ] **Step 2: Run** — expect failure. Update any existing Tidy test that asserts three steps.
- [ ] **Step 3: Implement**, then docs.
- [ ] **Step 4: Run** the whole suite + pyflakes; offscreen start of the app with temp `MEDIASWEEP_*_DIR` for 5 s, no
  errors in the log.
- [ ] **Step 5: Commit** `"Empty folders: last step of Tidy, docs"`.
