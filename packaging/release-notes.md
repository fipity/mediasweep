## What's new in @VERSION@

A new page: **Empty folders**. Years of copying, sorting and deleting leave drives full of folders with
nothing in them; this finds them and, once you've looked at the list, removes them.

- One row per empty folder, even when it holds more empty folders inside. Folders with only Windows or Mac
  leftovers (`desktop.ini`, `Thumbs.db`, `.DS_Store`, small `._` files) count as empty too, unless you turn
  that off. The leftovers go to the Trash.
- **Never offered**, even when empty: the top of a drive, the folders you chose, your home folder and its
  Desktop, Downloads, Pictures and the like (in your language too), your movie, TV and photo libraries,
  hidden folders, code projects, excluded folders, and phones.
- Folders changed in the last week, and Windows folders with their own icon, start unticked.
- If anything appears in a folder between the preview and *Remove*, it's left alone. Everything can be put
  back from History.
- **Tidy this drive** now ends with Empty folders. The page is Ctrl+6; History and Settings move to Ctrl+7
  and Ctrl+8.

Coming from 0.6.3 or earlier: 0.6.4 leaves files in read-only folders (on NTFS usually folders Windows
customised) where they are instead of failing part-way through moving them to the Trash.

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
