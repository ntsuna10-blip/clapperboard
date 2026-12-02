# npr.illustration 1.2.0 (staged, creative binding)

Staging source derived from the 1.1.0 renderer.
Version 1.2.0 only adds an optional consumer for `params.creative`
(schema `ls5-creative-binding/1`, produced by `production/creative_binding.py`).

Mapping (existing `picture.py` primitives only, no new dependencies, no new
settings keys; creative travels in `params`, not in `settings`):

| creative field | primitive | effect |
| --- | --- | --- |
| `palette` (text) | `background()` top/bottom gradient colours | warm tokens shift the gradient warm, cool tokens shift it cool; unknown palette text leaves the factory colours |
| `kelvin` (int) | per-channel LUT (`Image.point`) | 5200 K neutral; the further from neutral, the stronger the warm (low K) / cool (high K) shift |
| `lens_mm` + `framing` | the existing `frame()` zoom/crop | wider lens keeps the factory crop, long lens / close framing widen the crop before the bicubic resize |
| `lighting` (text) | none | recorded in the request only; the NPR picture has no light primitive |

No `params.creative` block: the adapter calls `picture.frame(shot, index, fps)`
exactly like 1.1.0 (null `look`), keeps the same ffmpeg argument list, and does not
add the `creative` reply key, so clips are byte-identical to 1.1.0. Malformed
creative rows are skipped (never fatal) and the reply's
`creative.applied_shots` records what was actually applied.

Use the existing registry rollback operation for an installed plugin; do not
edit registry state by hand. See the [plugin SDK](../../development/PLUGIN_SDK.md).

Historical A/B evidence is scoped to its source version and host. Request
mapping or changed output bytes does not establish artistic improvement.
See [director intent and acceptance](../../docs/development-archive/entries/04-director-intelligence.md)
for the retained findings and limits. This directory is source, not evidence of
installation or a new production acceptance run.
