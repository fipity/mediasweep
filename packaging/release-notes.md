## What's new in @VERSION@

A fix release: files in **read-only folders** no longer make moving to the Trash fail part-way.

- On drives formatted for Windows (NTFS), Windows marks folders it has customised (their own icon, or a
  Pictures or Music view) as read-only. Windows ignores that, but Linux won't move anything out of them.
  mediasweep now checks first: those files stay where they are, and the confirmation names the folders and
  says how to clear the flag (`chmod u+w` on the folder, or `attrib -r` on it in Windows).
- Fixed: one file in such a folder could make mediasweep refuse a whole drive's trashing.
- Renaming, sorting and moving flag files in (or going into) a read-only folder in the preview.

Coming from 0.6.1: 0.6.2 and 0.6.3 made the similar-videos scan several times faster.

New in 0.6.0, if you're coming from 0.3.7: the new look, **similar videos**, **import from phone** and the
error dialog. See the 0.6.0 release for details.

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
