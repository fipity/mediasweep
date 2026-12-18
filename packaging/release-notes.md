## What's new in @VERSION@

A speed release: the first scan for **similar videos** (Duplicates › Also look for) is about 3× faster.

- Each video is decoded with one thread, which is much quicker for a single frame, and up to 8 at once instead of 3.
- Only videos of about the same length *and* shape are compared (an upright clip can't be a copy of a wide one).
- The middle frame is looked at first; the other four are read only when that frame could match.

The same copies are found as before; later scans reuse what was learned, as in 0.6.1.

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
