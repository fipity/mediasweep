# Setup

## Requirements

- Ubuntu 26.04 (other recent Linux distributions should work)
- Python 3.12+ (Ubuntu 26.04 ships 3.14)
- `lsblk` (part of `util-linux`, always installed)

Later phases add:

| Package | Needed from | Why |
|---|---|---|
| `libimage-exiftool-perl` | Phase 6 | dates, GPS and camera info from photos, RAW and videos |
| `ffmpeg` (optional) | Phase 6 | video thumbnails |

```bash
sudo apt install libimage-exiftool-perl ffmpeg
```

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

UI tests run offscreen (`QT_QPA_PLATFORM=offscreen` is set in `tests/conftest.py`).
Tests never touch your real config or cache: they redirect
`MEDIASWEEP_CONFIG_DIR`, `MEDIASWEEP_CACHE_DIR` and `MEDIASWEEP_DATA_DIR`
to temporary folders.

## Where mediasweep keeps its files

| What | Where |
|---|---|
| Settings (incl. TMDB key), mode 0600 | `~/.config/mediasweep/config.toml` |
| Hash cache, thumbnails, TMDB responses | `~/.cache/mediasweep/` |
| History / undo log, place-name data | `~/.local/share/mediasweep/` |

Nothing is ever written to a drive being scanned.

## Getting a TMDB API key (from Phase 4)

1. Create a free account at themoviedb.org.
2. Go to Settings → API and request a developer key.
3. Paste the "API Key (v3 auth)" into mediasweep's Settings, or put
   `TMDB_API_KEY=...` in a `.env` file in the project folder for development.
