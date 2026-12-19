# mediasweep

[![Tests](https://github.com/fipity/mediasweep/actions/workflows/tests.yml/badge.svg)](https://github.com/fipity/mediasweep/actions/workflows/tests.yml)

A Linux desktop app (Ubuntu, PySide6) that tidies your media across your laptop
and USB/external drives, safely:

1. **Duplicate finder**: exact duplicates across drives, similar photos and
   videos, and the same movie in different qualities. Selected copies go to the Trash, never
   deleted permanently.
2. **Movie & TV renamer**: looks titles up on TMDB and files them in the
   Plex/Jellyfin naming scheme.
3. **Photo & video sorter**: sorts your own photos and videos into
   `Year/YYYY-MM-DD Place/` event folders, splitting events by **time and GPS
   location**, with place names worked out offline. It can also import straight
   from an Android phone connected by USB.

Every change is shown in a preview first, and every batch can be undone.
Scans only ever read files.

![mediasweep: Tidy this drive, from duplicates to movies to photos](docs/demo.gif)

| | |
|---|---|
| ![Home: your drives at a glance, what you could free, and Tidy this drive](docs/screenshots/home.png) | ![Home in the dark theme (follows Ubuntu's setting)](docs/screenshots/home-dark.png) |
| ![Exact duplicates as cards: Keep or Trash on each copy](docs/screenshots/exact-duplicates.png) | ![Similar photos, the best one marked](docs/screenshots/similar-photos.png) |
| ![Same movie, different quality](docs/screenshots/movie-versions.png) | ![Quick Look: Space shows any file big](docs/screenshots/quick-look.png) |
| ![Movies & TV: one row per title with its TMDB match](docs/screenshots/movies-tv.png) | ![Before & after: where every file goes](docs/screenshots/movies-before-after.png) |
| ![Photos & Videos: events split by time and place](docs/screenshots/photos.png) | ![Map: nearby events merged into one dot, split apart as you zoom](docs/screenshots/photos-map-all.png) |

All screenshots use the made-up demo folder (see *Try it with demo files*).

## Status

| Phase | What | State |
|---|---|---|
| 1 | Drive detection, scanning, exact duplicates | ✅ done |
| 2 | Safe trashing (per-drive Trash, last-copy guard, log, restore) | ✅ done |
| 3 | Shared preview / apply / undo engine | ✅ done |
| 4 | Movie & TV detection + TMDB + renaming | ✅ done |
| 5 | Subtitles, folders, junk clean-up | ✅ done |
| 6a | Photo & video sorter: dates, pairing, events, offline places, sliders | ✅ done |
| 6b | Photo sorter: map, edit/merge/split events, duplicate check first | ✅ done |
| 7 | Similar photos, same movie in different quality | ✅ done |
| 8 | .deb packaging, screenshots, demo | ✅ done |
| 0.5 | New look: sidebar, step-by-step tools, cards, Quick Look, light/dark | ✅ done |

## Using it

- A **sidebar** with Home, Duplicates, Movies & TV, Photos & Videos, Files, Empty folders, Space, History
  and Settings (Ctrl+1 … Ctrl+9). It shrinks to icons on small screens (Ctrl+B).
- **Home** shows each drive: used space, duplicates and free space, what you could free, and the last
  change with an Undo button. **Tidy this drive** walks through Duplicates, Movies & TV, Photos and
  Empty folders for that drive, one preview at a time.
- Every tool goes **Choose → Scan → Review → Apply → Done**, with a progress card (Pause, Cancel, time
  left) and a Done card with Undo.
- **Review** the way that suits you: duplicate groups as cards with Keep/Trash on each copy (or the
  classic list), one row per movie or show with its poster and match, photo events as cards with a
  photo grid, and **Before & after** folder trees for any change.
- **Quick Look**: Space shows the selected file big; arrows step through. Right-click any file for Open,
  Show in folder and Copy path.
- **Drop folders** on any page to start that tool on them. **Ctrl+Z** undoes the last change (after
  asking). **F1** lists every shortcut.
- Follows Ubuntu's **light/dark** setting live (or pick one in Settings), turns animations off when
  the desktop does, and every control has a name for screen readers.

## Features so far

- Lists mounted drives (internal, USB, external) with label, size, free space
  and filesystem (ext4, NTFS, exFAT, FAT32). Drives are tracked by UUID, so a
  stick that mounts at a different path is still recognised.
- Tick drives or folders to scan; skip folders by path or by name.
- Background scan with live progress, **Pause** and **Cancel**. The window never
  freezes.
- **Time left**: long steps show an estimate, e.g. *about 12 min left · done
  around 14:32*. This covers comparing files, similar photos, renaming, sorting,
  downloads, embedding subtitles and moving to the Trash. It follows the speed of
  the last 20 seconds (cached files fly, a slow USB drive crawls), leaves paused
  time out, and appears after a few seconds. Finding files has no total yet, so
  that step shows none. The duplicate search first quick-checks every candidate
  (with a count), then reads the matching ones in full (with a byte count).
- Exact duplicates via size → quick hash (xxh3) → full hash (BLAKE3), including
  copies on different drives, each labelled with its drive.
- Hard links and symlinks are never treated as duplicates; symlinks are never
  followed.
- Hash cache in SQLite (`~/.cache/mediasweep/cache.db`) makes rescans fast.
- Pulling a drive out mid-scan doesn't crash anything: its results are greyed
  out as out of date and can't be selected.
- Wasted space per group and in total; "keep one" rules (newest, oldest,
  shortest path, copy on a chosen drive) with manual overrides. You can never
  tick every copy in a group.
- Thumbnails, file details, **Open file** and **Open folder**. Videos get a frame from `ffmpeg` and
  RAW photos show the preview the camera stored in them (made in the background, cached in
  `~/.cache/mediasweep/thumbs`; the files themselves are only read).
- When a lower-quality version of a movie goes to the Trash, its own subtitles go with it (and come
  back with it on undo). Subtitles of the copy you keep are never touched.
- **Move to Trash**, never permanent deletion, following the freedesktop.org
  Trash spec. Files on USB/external drives go to that drive's own hidden
  `.Trash-1000` folder, so nothing is copied onto the laptop. If a drive has no
  usable Trash (e.g. it's read-only), its files are left alone.
- A confirmation lists every file, with the count, space freed and Trash
  location for each drive.
- Just before each file moves, mediasweep re-checks that a kept copy still
  exists unchanged and that the file hasn't changed since the scan. Anything
  that doesn't check out is left alone and reported.
- Hard links to the same data are trashed together, and the space freed is
  counted honestly (zero if another hard link elsewhere keeps the data).
- **History** page: every batch, every file and what happened to it, a plain-text
  log, and **Restore** (whole batch or selected files) that never overwrites
  anything. Works even if a USB stick mounts at a different path.
- If the app is interrupted mid-batch, the next start works out what actually
  happened to each file.
- **Similar photos** (tick *Also look for: similar photos*): the same picture
  resized, re-saved, lightly edited or shot twice in a row. Each photo gets a
  fingerprint of its shapes (a 64-bit difference hash) and of its colours; both
  must match. Shows each photo's size in pixels; *Keep the best quality* keeps
  the largest. Nothing is ticked until you ask, and these aren't identical
  copies, so look first.
- **Similar videos** (tick *Also look for: similar videos*; needs ffmpeg): the
  same clip re-encoded or resized, such as a phone's original and the copy sent
  through a chat app. Videos of about the same length are compared at five
  moments with the same fingerprints as photos. Trimmed or edited clips aren't
  found. Only videos of about the same length and shape are decoded, the middle
  frame first and the rest only if it could match. Off by default: the first
  scan of many videos still takes a while, later scans reuse what was learned.
  *Keep the best quality* keeps the most pixels.
- **Compare…** (or double-click a photo) shows a group's photos side by side.
  The mouse wheel zooms and dragging moves, and every photo follows, so the same
  spot (eyes, focus, noise) is shown in each, even when their sizes differ.
  *Fit* and *100%* reset the view. Each photo shows its size in pixels, file
  size, date and drive, with *Sharpest* and *Most pixels* badges. Tick *Move to
  Trash* or click *Keep only this one*; the last-copy guard still applies.
  *Next ›* (or the arrow keys) goes through the groups. Works on exact duplicates too.
- **Same movie, different quality** (tick *movie versions*): e.g. a 720p WEB
  copy next to a 2160p Blu-ray, or an episode twice. Grouped by what the names
  say (title + year, or show + season + episode). Quality comes from the name
  and, with exiftool, from the file itself (picture height, length). Groups are
  left for you to decide, never auto-ticked, when the versions look like
  different cuts (Extended, Director's Cut, or lengths minutes apart) or when a
  version's quality is unknown. Hard links (as made by download managers) and
  multi-part movies (CD1/CD2) are never treated as versions; extras folders are
  skipped.
- Both (and the compare window) use the same Trash, last-copy guard, History and Undo as exact duplicates.

### Preview, apply and undo (shared by every tool)

- Every rename or move is shown first in a preview table: where each file is
  now, what it will become, the details, and any problem. Tick or untick rows;
  rows with problems are left alone. Nothing changes until **Apply**.
- **Never overwrites**: renames are atomic and refuse an existing name, even one
  that appears after the preview was made.
- **Names that suit the drive**: on FAT32, exFAT and NTFS, characters like
  `: ? * " < > |`, trailing dots and spaces, and reserved names (CON, NUL, …)
  are fixed, e.g. `Show: Pilot?` becomes `Show - Pilot`. Name length limits and
  case-insensitive clashes (`IMG_0002.jpg` vs `img_0002.JPG`) are checked, and
  files over 4 GB are refused for FAT32.
- **Moving to another drive**: copy, then re-read and compare with BLAKE3, and
  only then move the original to its drive's Trash. Free space is checked first.
- **Undo** any batch, or selected files, from History. Undo runs newest first,
  never overwrites, skips files you've changed since, and removes empty
  folders it created.
- **Files** page: move a folder's files to another folder or drive, with Before & after trees, the full
  preview and undo.

### Movies & TV renamer

- **Find movies && TV** looks through the ticked drives and folders, works out
  what each video is from its name (and its folder's name) with guessit, and
  looks it up on TMDB. Phone and camera videos (`VID_…`, `PXL_…`, `GOPR…`,
  dated names) are left alone for the photo sorter; sample clips are skipped.
- Each file gets a poster and a match score. Good matches are ticked; unsure
  ones (two similar candidates, a different year) are left unticked for you to
  check. **Change match…** (or double-click) searches TMDB yourself; for TV, the
  pick applies to every episode of that show.
- Plex/Jellyfin names:
  - `Movies/The Matrix (1999)/The Matrix (1999).mkv` (multi-part: `… - pt1.mkv`)
  - `TV Shows/Breaking Bad (2008)/Season 01/Breaking Bad (2008) - S01E01 - Pilot.mkv`
  - multi-episode `S02E01-E02 - The Dundies & Sexual Harassment`, specials in `Season 00`.
- Files move into the **library folder chosen for their own drive** (File →
  Settings → Library folders), so a rename never copies between drives. Names
  are fixed for FAT32/exFAT/NTFS (`Mission: Impossible` → `Mission - Impossible`).
- **Subtitles move with their video** and get matching names:
  `The Matrix (1999).en.srt`, `.en.forced.srt`, `.en.sdh.srt`, a second English
  track as `.2.en.srt`; `.idx`/`.sub` pairs stay together. They're found next
  to the video (`Movie.eng.srt`), in `Subs/` (`Subs/2_English.srt`), and in
  season-pack folders (`Subs/Show.S01E02/2_English.srt`).
- **Folders left empty** after a move (the old release folder, its `Subs/` and
  `Sample/`) are removed. Only completely empty folders, never your scan
  folder, home, Downloads, Videos or a drive's root. Undo puts them back.
- **Junk clean-up (off by default)**: `.nfo`, `.url`, `.exe`, `.sfv`, tracker adverts
  like `RARBG.txt` (never other `.txt` files),
  `Thumbs.db` and sample clips go to the drive's Trash, but only inside a
  folder that holds nothing but the movie or show being moved, and only if that
  video is being moved too. Your own notes elsewhere are never touched.
- Apply, then undo from History, like every other change.
- **Add subtitles…** (Movies & TV options, the Files page or the ☰ menu) embeds subtitles *into* the
  video files, for every movie and episode in the ticked folders that doesn't
  already carry your languages (Settings → Subtitles, e.g. `en, fr`):
  - a subtitle file you already have next to the video (`Movie.en.srt`) is used
    first; otherwise the best match on [OpenSubtitles.com](https://www.opensubtitles.com)
    is downloaded: the one made for that exact file (matched by its fingerprint)
    when there is one, then the same movie by TMDB id, then by title and year.
    Title-only matches are left unticked for you to check.
  - The preview shows what each video gets. Nothing is downloaded until you
    click **Embed subtitles** (only ticked rows count against your daily limit).
  - ffmpeg copies the picture and sound as they are (no re-encoding) into a
    new file with the extra track(s), checks it (same tracks, same length), and
    only then moves the original to the drive's Trash. `.mkv` stays `.mkv`,
    `.mp4` stays `.mp4` (MP4 text subtitles), `.avi` and others become `.mkv`.
    The file keeps its date. Undo in History puts the original back.
  - Until you empty the Trash, each video takes its space twice; the preview
    checks there's room.
  - Needs ffmpeg, a free OpenSubtitles account and an API key from
    [opensubtitles.com/consumers](https://www.opensubtitles.com/consumers),
    entered in Settings → Subtitles (free accounts: about 20 downloads a day).
    Your own subtitle files are embedded without an account.
- TMDB answers and posters are cached in `~/.cache/mediasweep/`, so a second
  look-up of the same folder is instant and works offline.

### Photos & videos sorter

- **Find photos & videos** picks up photos, RAW files and phone/camera videos
  from the ticked drives and folders. Movie/TV files, code projects, app data
  and your photo library itself are left alone.
- Files are sorted into **Sort into…** as
  `2024/2024-01-05 Lisbon/2024-01-05_10-11-12.jpg`. Photos taken in the same
  second get `_01`, `_02`.
- **Dates**: the camera's date (EXIF), then a video's creation date (UTC
  converted to local time), then a date in the file name, then the file's
  modified time. The last two are marked *guessed*; files dated only by their
  modified time are left unticked.
- **Events** end after a time gap (default 6 h) **or** when you moved further
  than a distance (default 5 km) from where the event was. Both are sliders and
  the preview updates as you move them. Obviously wrong GPS fixes are ignored;
  photos without GPS take their event's place.
- **Home area** (Settings): away from home, consecutive days at the same place
  become one event (a weekend away); at home every day stays separate.
- **Pairs stay together**: RAW+JPEG, `.xmp`/`.aae` sidecars, Live Photos.
- **Place names are offline**: a one-time download of ABS suburbs (Australia)
  and GeoNames towns (elsewhere). Your photos' locations never leave the
  computer. An event is named after the place where most of its photos were
  taken; when a second place has a fair share too (at least 2 photos and a
  fifth of them), both are used in the order you visited them, e.g.
  `2025-04-12 Sintra & Cascais`.
- **Your own area names** (Settings › Area names): names are suburb or town
  level. To get an island, park or region name instead, make an area (e.g.
  "Sintra hills") and add the places that belong to it from the offline place
  list. Photos taken in any of them get the area's name, so a trip across those
  places becomes one event with one name.
- **Fix the grouping by hand**: rename an event (double-click it), select two
  or more events and **Merge**, or pick a photo and **Split here**. Your edits
  stick when you move the sliders.
- **Exact copies are left alone**: a photo that is byte-for-byte the same as
  one already in your library (or another one in the same batch) is shown but
  not moved. Untick *Leave exact copies alone* to sort them anyway.
- **Import from phone…** copies new photos and videos off an Android phone
  connected by USB (unlock it and pick *File transfer* in its USB notification;
  cameras in PTP mode work too). It reads `DCIM`, `Pictures` and `Movies` and
  shows the same events, map and preview as above. Each file is **copied** into
  the library and checked against the phone's file; nothing on the phone is ever
  changed or deleted (a phone has no Trash). Photos already in your library are
  skipped, and so are ones you imported before and have since deleted from the
  library (tick them to bring them back). Undo puts the copies in the Trash.
- **Map** tab: each event is a dot; click one to select it. Events that would
  sit on top of each other merge into one bigger dot with a number, labelled
  e.g. *Sintra + 3 more* (hover to see them all). They split apart as you zoom
  in, and clicking a merged dot zooms in just far enough to separate them (or
  lists them, if they're at the very same spot). Labels never overlap: a
  smaller event's label is hidden until there's room. The mouse wheel, touchpad
  and double-click zoom smoothly around the pointer, and *Fit* and picking an
  event glide there. The map is a plain offline grid unless you turn on *Online map tiles*. Then OpenStreetMap
  pictures are downloaded (asked first, off by default): the tile server can
  see which area you're looking at, but never your photos or their GPS data.

### Empty folders

Years of copying, sorting and deleting leave drives full of empty folders. The
*Empty folders* page finds them and, after you've looked at the list, removes
them. One row per empty folder, even when it holds more empty folders inside.

- **Leftovers count as empty** (can be turned off): `desktop.ini`, `Thumbs.db`,
  `.DS_Store` and small `._` files that Windows and Macs leave behind. They go to
  the Trash with their folder; the folders themselves are simply removed.
- **Never offered**, even when empty: the top of a drive, the folders you chose
  to look in, your home folder and its Desktop, Downloads, Pictures and the like
  (in your language too), your movie, TV and photo libraries, hidden folders,
  code projects, folders you excluded and mediasweep's own folders.
- **Start unticked**: folders changed in the last week (unless mediasweep
  emptied them) and Windows folders with their own icon.
- If anything appears in a folder between the preview and *Remove* (or a
  small leftover file grows into a real one), that folder is left alone.
  Folders inside a read-only folder are left alone too, with the reason. Undo (History) brings the folders and leftovers back;
  the folders get today's date and the usual permissions.
- It's the last step of *Tidy this drive*, since the other tools leave folders
  empty.

### Space

The *Space* page (or the drive icon on a Home drive card) shows what takes the
space on a drive: a block map of the open folder, each block sized by the space
it uses and coloured by what it mostly holds, with **Biggest folders** and
**Biggest files** lists under it. Double-click a block or a row to go into it.

- **Tick whole folders or single files** in the map or either list; the footer
  says how much the ticked things use and how much free space the drive would
  have once the Trash is emptied. A folder goes to the Trash in one piece.
- **Can't be ticked as a whole**: the top of a drive, the folders you chose,
  your home folder and its Desktop, Downloads and the like, your libraries,
  folders with another drive mounted inside, and the insides of code projects
  (the project folder itself can go). Open them to pick what's inside. Hidden
  and excluded folders are counted but not offered, except whole `.cache`,
  `node_modules` and `.venv` folders, which programs build again.
- **Copies**: if you've run a duplicate scan, files show *Also on Backup* or
  *Only copy*, and the confirmation says in bold how much of what you ticked has
  no copy found (and in which scan). Unlike the Duplicates page, Space lets you
  trash a last copy, so read that line.
- Just before moving, each folder is checked again; if anything in it changed
  since the look, it's left alone. Undo (History) puts everything back.

### After moving files to the Trash

Trashed files still use space until the Trash is emptied, so the confirmation
shows each drive's free space now and once emptied. Afterwards a summary lists,
per drive, what moved, how much its Trash holds (including anything trashed
earlier) and the free space you'll have once it's emptied, with an *Open Trash*
button. mediasweep never empties the Trash itself: until you do, everything can
be put back from History.

Files in a **read-only folder** can't be moved out of it, so they're left where
they are and the confirmation names the folders. On drives formatted for Windows
(NTFS) this is usually a folder Windows has customised (its own icon, or a
Pictures or Music view): Windows marks those read-only but ignores the mark,
while Linux obeys it. To allow it, run `chmod u+w` on the folder (or `attrib -r`
on it in Windows). Renames and moves flag such files in the preview too.

## Install (Ubuntu .deb)

**Ubuntu 26.04:** download the `.deb` from the
[latest release](https://github.com/fipity/mediasweep/releases/latest) and run
`sudo apt install ./mediasweep_<version>_amd64.deb`.

**Other Ubuntu releases**, or to build it yourself:

```bash
packaging/build-deb.sh            # makes dist/mediasweep_0.8.0_amd64.deb (needs internet for PyPI)
sudo apt install ./dist/mediasweep_0.8.0_amd64.deb
```

The package installs to `/opt/mediasweep` with its own Python environment
(built on install from the wheels inside the package, no internet needed),
adds **mediasweep** to the app menu, and pulls in `exiftool`. `ffmpeg` is
recommended. Build it on the Ubuntu release you install it on: the bundled
wheels match that release's Python. `packaging/build-deb.sh --check` also
tests an offline install in a temp folder.

Releases are built by GitHub Actions: pushing a tag `vX.Y.Z` that matches the
version in `src/mediasweep/__init__.py` runs the tests, builds the `.deb` in an
Ubuntu 26.04 container, test-installs it offline and attaches it (with
`SHA256SUMS`) to a GitHub Release. Every push runs the tests on Python 3.12 and 3.14.

Remove with `sudo apt remove mediasweep`. Your settings, caches and History
stay in `~/.config`, `~/.cache` and `~/.local/share/mediasweep`.

## Try it with demo files

```bash
.venv/bin/python demo/make_demo.py ~/mediasweep-demo
```

makes a folder of made-up files: photos with dates and GPS (a home in Lisbon,
a weekend in Sintra, a day in Porto), exact and similar copies, a movie in two
qualities, and badly named movies and episodes. Add the folder in mediasweep,
tick it, and try each page. Set the home area to Lisbon to see the Sintra
weekend become one event. `demo/screenshots.py` regenerates the screenshots
from it.

## Install (development)

```bash
git clone https://github.com/fipity/mediasweep.git
cd mediasweep
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/mediasweep
```

See [docs/SETUP.md](docs/SETUP.md) for system packages and configuration.

## Configuration

Settings live in `~/.config/mediasweep/config.toml` (readable only by you).
The TMDB API key goes there via **Settings** (with a Test button), or in
a `.env` file for development (see `.env.example`). Never commit a real key.

## Privacy

- Everything runs locally. The only network calls are to TMDB (movie and TV
  lookups: a title and year, or a TMDB id, and posters), to OpenSubtitles.com
  when you use **Add subtitles…** (the languages, a title and year or TMDB id,
  season/episode, and the file's OpenSubtitles fingerprint: its size and a sum
  of its first and last 64 KB; never paths or folder names), and, only if you
  turn them on, OpenStreetMap map tiles (a request names only a map square, like
  `14/15086/10241.png`; tiles are cached in `~/.cache/mediasweep/tiles`).
- Your OpenSubtitles login is kept in `~/.config/mediasweep/config.toml`
  (readable only by you); the 24-hour login token in `~/.cache/mediasweep/`.
- Photo GPS coordinates are never sent anywhere. Place names are worked out
  offline.

## Licence

MIT. See [LICENSE](LICENSE). The .deb also contains third-party packages under
their own licences (listed in `/usr/share/doc/mediasweep/copyright`), among them
pillow-heif for HEIC photos, which bundles libheif and libde265 (LGPLv3) and x265 (GPLv2+).
Icons: [Lucide](https://lucide.dev) (ISC; parts from Feather, MIT).

This product uses the TMDB API but is not endorsed or certified by TMDB.

Place names: Suburbs and Localities 2021 © Australian Bureau of Statistics,
and [GeoNames](https://www.geonames.org/), both CC BY 4.0. Online map tiles ©
[OpenStreetMap](https://www.openstreetmap.org/copyright) contributors.
Movie and TV information and posters come from
[The Movie Database (TMDB)](https://www.themoviedb.org/). Downloaded subtitles
come from [OpenSubtitles.com](https://www.opensubtitles.com/).
