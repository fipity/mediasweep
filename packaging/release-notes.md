## What's new in @VERSION@

A new page: **Space**. See what takes the room on a drive, biggest first, and move whole folders or single
files to the Trash.

- A **block map** of the open folder: each block is sized by the space it uses and coloured by what it mostly
  holds (videos, photos, music, …). Under it, **Biggest folders** and **Biggest files** lists. Double-click a
  block or a row to go into it.
- **Tick folders or files** in the map or either list. The footer says how much they use and how much free
  space the drive would have once the Trash is emptied. A folder goes to the Trash in one piece; if anything
  in it changed since the look, it's left alone. Everything can be put back from History.
- **Can't be ticked as a whole**: the top of a drive, the folders you chose, your home folder and its
  Desktop, Downloads and the like, your libraries, folders with another drive mounted inside, and the
  insides of code projects. Open them to pick what's inside. Hidden files and folders are counted but not
  offered, except whole `node_modules`, `.venv` and `.cache` folders (not the `~/.cache` that holds
  mediasweep's own cache).
- **Copies**: after a duplicate scan, files show *Also on Backup* or *Only copy*, and the confirmation says in
  bold how much of what you ticked has no copy found. Unlike the Duplicates page, Space lets you trash a last
  copy, so read that line.
- On a Home drive card, the drive button opens it for that drive. The page is Ctrl+7; History and Settings
  move to Ctrl+8 and Ctrl+9.

Also: *Empty folders* now counts every folder it removed (as History does), explains folders left alone
because they sit in a read-only folder, and leaves a folder alone if a small leftover file grew since the
preview.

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
