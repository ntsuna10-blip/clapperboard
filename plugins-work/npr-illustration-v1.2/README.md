# npr.illustration 1.2.0 (staged, creative binding)

Staging copy of the formal `<data-dir>/plugins\npr.illustration` 1.1.0 renderer.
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

Rollback: keep `<data-dir>/plugins\npr.illustration\versions\1.1.0` as the
installed current version (or clear `state.json` current to 1.1.0) and stop
sending `params.creative`; the adapter ignores keys it does not know.

Evidence: `<local-workspace>\creative-ab\ab-report.json` and
`<local-workspace>\creative-ab\CREATIVE-AB-EVIDENCE.md`.
