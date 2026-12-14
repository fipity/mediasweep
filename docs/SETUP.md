# Setup

## Requirements

- Ubuntu 26.04 (other recent Linux distributions should work)
- Python 3.12+ (Ubuntu 26.04 ships 3.14)
- `lsblk` (part of `util-linux`, always installed)

Later phases add:

| Package | Needed from | Why |
|---|---|---|
| `libimage-exiftool-perl` | Phase 6 | dates, GPS and camera info from photos, RAW and videos |
| `ffmpeg` (optional) | Phase 6b | video thumbnails |

```bash
sudo apt install libimage-exiftool-perl ffmpeg
```

Python packages (PySide6, Pillow, numpy, guessit, ...) are installed by pip
below. For iPhone HEIC photos in *Similar photos*, also install the optional
`pillow-heif` package: `.venv/bin/pip install pillow-heif`.

## Development install

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/mediasweep          # or: .venv/bin/python -m mediasweep
```

## Running the tests

```bash
.venv/bin/pytest
```

Tests on real FAT32, exFAT and NTFS filesystems are opt-in because they briefly
mount small image files on your desktop (via `udisksctl`, no password needed):

```bash
.venv/bin/pytest -m fs
```

UI tests run offscreen (`QT_QPA_PLATFORM=offscreen` is set in `tests/conftest.py`).
Tests never touch your real config or cache: they redirect
`MEDIASWEEP_CONFIG_DIR`, `MEDIASWEEP_CACHE_DIR` and `MEDIASWEEP_DATA_DIR`
to temporary folders.

## Where mediasweep keeps its files

| What | Where |
|---|---|
| Settings (incl. TMDB key), mode 0600 | `~/.config/mediasweep/config.toml` |
| Hash cache, thumbnails, TMDB responses | `~/.cache/mediasweep/` |
| History / undo database (`history.db`) and plain-text logs (`logs/`) | `~/.local/share/mediasweep/` |
| Trashed files (home drive) | `~/.local/share/Trash/` (the normal desktop Trash) |
| Trashed files (USB / external drive) | `<drive>/.Trash-<your uid>/` on that drive |

Note: Ubuntu 26.04 mounts USB drives under `/run/media/<user>/`. mediasweep
doesn't depend on the mount path; it identifies drives by UUID.

Nothing is ever written to a drive being scanned.

## Getting a TMDB API key

1. Create a free account at themoviedb.org.
2. Go to Settings → API and request a developer key.
3. Paste the "API Key (v3 auth)" (or the longer "API Read Access Token") into
   mediasweep's **File → Settings**, and click **Test key**. Or put
   `TMDB_API_KEY=...` in a `.env` file in the project folder for development:
   a key from the environment or `.env` is used but never copied into
   `config.toml`.
4. In **Settings → Library folders**, choose a library folder on each drive
   that holds movies or TV. `Movies/` and `TV Shows/` are created inside it.

Tests never contact TMDB: `tests/fake_tmdb.py` stands in for it.

## Building the .deb

```bash
packaging/build-deb.sh --check
sudo apt install ./dist/mediasweep_0.1.0_amd64.deb
```

The script downloads wheels for mediasweep and its dependencies from PyPI into
the package (`/opt/mediasweep/wheels`). On install, `postinst` creates
`/opt/mediasweep/venv` from those wheels without network access; `prerm`
removes it. Build on the Ubuntu release you install on, with its system
`python3`, so the wheels match. `--check` extracts the package, installs it
offline into a temp folder and starts the app headless.
