# npr.illustration 1.2.0 (bundled optional plugin)

This is the bundled copy of the NPR illustration renderer, shipped inside the
Clapperboard package as an optional plugin at
`plugins/npr.illustration/1.2.0/` (payload) and installed into
`<root>/data/plugins/npr.illustration/versions/1.2.0` by the installer so a fresh
user can use creative cards without a separate plugin install.

Version 1.2.0 consumes the optional `params.creative` block written by
`production/creative_binding.py` (schema `ls5-creative-binding/1`) and applies the
whitelisted look to the existing picture primitives:

| creative field | primitive | effect |
| --- | --- | --- |
| `palette` (text) | `background()` gradient colours | warm tokens shift warm, cool tokens shift cool |
| `kelvin` (int) | per-channel LUT | 5200 K neutral; lower/higher shifts warm/cool |
| `lens_mm` + `framing` | existing `frame()` zoom/crop | wider lens keeps the factory crop |
| `lighting` (text) | none | recorded in the request only |

Without `params.creative` the adapter runs the 1.1.0 code path unchanged (same
frames, same FFmpeg arguments, byte-identical output) and reports the shots it
applied instead of failing on malformed creative data.

Runtime requirements: FFmpeg is resolved from `LS5_FFMPEG`, then `PATH`, then
`<runtime>/ffmpeg/bin/ffmpeg.exe` via `LS5_RUNTIME_DIR`/`LS5_ROOT`; the package ships
its own FFmpeg subset. The plugin uses only the Python standard library and Pillow
(both bundled).

License: GPL-3.0-only (same as Clapperboard); see the package LICENSE. The plugin
executes as a stdin-json/1 subprocess with the permissions declared in
`manifest.json` (filesystem read, no network, subprocess for FFmpeg).
