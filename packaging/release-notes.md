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
