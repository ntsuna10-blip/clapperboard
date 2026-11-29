# Written offer — corresponding source for the bundled binaries

This document covers third-party binaries redistributed in the **Clapperboard
2.1.0 release package** (the ZIP published as a GitHub Release asset). It is not
a license of Clapperboard itself; that is GPL-3.0-only, see LICENSE. The source
repository you are reading is the Corresponding Source of the application tree;
it does not contain the bundled binaries, so the offer below applies only to
release packages that convey them.

## 1. FFmpeg subset (GPL-3.0-or-later build)

- Redistributed files (inside the release ZIP): runtime/ffmpeg/bin/ffmpeg.exe,
  ffprobe.exe, avcodec-63.dll, avdevice-63.dll, avfilter-12.dll,
  avformat-63.dll, avutil-61.dll, swresample-7.dll, swscale-10.dll.
- Build identification (recorded in the package runtime/manifest.json):
  FFmpeg version n9.0.2-49-gc179411bbb, configured with --enable-gpl
  --enable-version3, Win64 shared build.
- Corresponding source: the complete FFmpeg source tree at commit c179411bbb,
  published by the FFmpeg project at <https://github.com/FFmpeg/FFmpeg> and
  <https://ffmpeg.org/download.html>. The Windows build scripts and packaging
  are published by the BtbN/FFmpeg-Builds project at
  <https://github.com/BtbN/FFmpeg-Builds>.
- Written offer: for at least three years from the date the package was
  conveyed, the distributor will provide, to any third party who asks, a
  complete machine-readable copy of the Corresponding Source of the FFmpeg
  binaries on a medium customarily used for software interchange, at no charge
  beyond the cost of physically performing the source distribution. Contact the
  maintainer (see COPYRIGHT and ATTRIBUTION.md) and identify the package build
  id recorded in the package version.json.

## 2. CPython 3.14.10 embeddable runtime

- Redistributed files (inside the release ZIP): runtime/python/, 37 files from
  the official PSF archive python-3.14.10-embed-amd64.zip (archive SHA-256
  recorded in runtime/manifest.json).
- Source: CPython 3.14.10 source is published by the Python Software Foundation
  at <https://www.python.org/downloads/release/python-31410/>.
- License: PSF-2.0 plus incorporated notices; full text in
  LICENSES/PSF-2.0.txt and in the package runtime/python/LICENSE.txt.

## 3. Python wheels

- Redistributed files (inside the release ZIP): the 31 pinned Python
  distributions unpacked under runtime/python/Lib/site-packages/.
- Identity: runtime/manifest.json records the exact wheel filename, version,
  source URL, license expression and SHA-256; license texts ship in the
  package LICENSES/wheels/.
- Corresponding source: each project publishes its source from the project URL
  recorded in runtime/manifest.json; the exact versions are pinned in
  requirements-lock.txt.

## 4. Clapperboard's own Corresponding Source

The maintainer's original code is this public repository (application modules,
web UI resources and data files at the repository root). The release package's
application tree is this source. The source is published together with the
release, so no separate offer is required for the GPL-3.0-only part. If you
received a modified release package, its corresponding source must be
available under GPLv3 section 6 through whoever conveyed that modification.
