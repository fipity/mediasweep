## What's new in @VERSION@

A fix release: problems the app used to work around without a word are now recorded.

- If the app can't finish checking a change that a crash or power cut interrupted, it now says so (once),
  instead of carrying on silently. Look in History to see where that change stands.
- Other worked-around problems go to the error log (`~/.local/share/mediasweep/errors/`) as warnings:
  a video with subtitles added that couldn't keep the original's date, Undo that couldn't put a folder back,
  HEIC support failing to load, thumbnails or Compare pictures that couldn't be made, and settings files
  that couldn't be read or saved. As before, your home folder, user name and keys are hidden in the log.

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
