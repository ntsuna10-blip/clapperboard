# blender.npr-scene 0.4.0 (bundled optional plugin)

This package bundles the source of the Blender NPR scene plugin so a new user can
enable the capability without a separate plugin install. The installer installs it
into `<root>/data/plugins/blender.npr-scene/versions/0.4.0`; it is listed by
`/api/plugins` as `blender.npr-scene` 0.4.0, license GPL-3.0-only.

## What it does

- Capability `gen.blender_animation`: builds the built-in NPR shop scene in Blender
  and renders the requested shots. 0.4.0 renders each shot at the requested frame
  count (13-14 s shots, 330-342 frames at 24 fps) instead of cloning the last frame
  of a fixed 96-frame render, and keeps the CLIPS creative mapping plus the
  engine/resolution/samples settings.
- Deterministic output for the same request; encoding uses FFmpeg and the reply is
  `ls5-blender-creative-reply/1` on stdin-json.

## Dependencies

- Blender 5.3 (the adapter accepts `LS5_BLENDER`, `BLENDER`, the standard install path
  or `blender` on PATH). Blender is **not** bundled with Clapperboard.
- FFmpeg: the bundled runtime FFmpeg is used (`LS5_FFMPEG`, `LS5_RUNTIME_DIR` or
  `LS5_ROOT`), falling back to `ffmpeg` on PATH.

## Behaviour when Blender is missing

Installing and listing the plugin does not require Blender. A render request fails
closed with `not_configured` (and the other documented failure classes) instead of
producing partial output. Install Blender 5.3 and set `LS5_BLENDER` to use it.

## License

GPL-3.0-only, the same license as Clapperboard. See the package LICENSE and
THIRD_PARTY_NOTICES.md for the full attribution and source offer.
