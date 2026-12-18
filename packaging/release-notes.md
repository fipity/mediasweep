## What's new in @VERSION@

This is the first release since 0.3.7, so it includes 0.4 and 0.5, which were never published on their own.

**New look.** The same engine and the same safety rules underneath:

- A sidebar with Home, the three tools, Files, History and Settings. Home shows each drive's space,
  duplicates and what you could free, and **Tidy this drive** walks through all three tools.
- Every tool goes Choose → Scan → Review → Apply → Done, with Pause/Cancel, time left and Undo.
- Duplicates as cards with Keep/Trash on each copy; Movies & TV as one row per title with its poster;
  photo events as cards with a photo grid; **Before & after** trees for any change.
- **Quick Look** (Space), right-click menus, keyboard shortcuts (F1), drop folders on any page, Ctrl+Z
  to undo the last change.
- Light and dark themes following Ubuntu's setting, and names for screen readers on every control.

**Similar videos.** Duplicates › Also look for › *Similar videos* finds the same clip re-encoded or
resized (a phone's original and the copy sent through a chat app). Needs `ffmpeg`. Off by default: the
first scan of many videos takes a while, later scans reuse what was learned. Nothing is ticked until
you look, and the last copy is always kept.

**Import from phone.** Photos & Videos › *Import from phone…* copies new photos and videos off an
Android phone connected by USB (file transfer mode), sorted into events. The phone itself is never
changed, and what was imported before is skipped. This is new: if your phone doesn't show up or
something looks wrong, please open an issue.

**When something goes wrong.** Unexpected errors now show a plain message with *Copy details* and
*Open log folder*, and are kept in `~/.local/share/mediasweep/errors/`. Your home folder, user name and
any keys are hidden in the log, so it's safe to attach to an issue. If the app ever closes suddenly,
it says so the next time it starts.

## Install (Ubuntu 26.04, 64-bit PC)

Download `mediasweep_@VERSION@_amd64.deb` below, then:

```bash
sudo apt install ./mediasweep_@VERSION@_amd64.deb
```

It installs to `/opt/mediasweep` and starts from the app menu or with `mediasweep`.
`ffmpeg` is recommended (video thumbnails, subtitles). The package is built for
Ubuntu 26.04's Python 3.14; on other releases build it yourself with
`packaging/build-deb.sh` (see the README).

Check the download: `sha256sum -c SHA256SUMS`.

## What's in it

The app (MIT) plus its Python dependencies as unmodified wheels from PyPI, each
under its own licence (see `/usr/share/doc/mediasweep/copyright`), among them
PySide6/Qt (LGPLv3) and pillow-heif, whose wheel bundles libheif and libde265
(LGPLv3) and x265 (GPLv2+). Their source code is available from each project's
PyPI page and repository (pillow-heif: https://github.com/bigcat88/pillow_heif,
libheif: https://github.com/strukturag/libheif, libde265:
https://github.com/strukturag/libde265, x265: https://bitbucket.org/multicoreware/x265_git).
This release's own source is the tagged commit of this repository.
