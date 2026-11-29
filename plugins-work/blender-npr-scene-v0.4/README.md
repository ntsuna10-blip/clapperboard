# blender.npr-scene 0.4.0 (staged)

Blender 5.3 background NPR shop scene, three authored shots. Version 0.4.0 renders each
scene shot for the frames the host requested instead of a fixed 96-frame sequence that the
adapter padded by cloning the last frame. 0.3.0 stays installed as the rollback version.

## Defect fixed (freeze in new-work masters)

0.3.0 always rendered `SHOT_FRAMES = 96` frames per scene shot (4 s at 24 fps) and then
ran `ffmpeg -vf tpad=stop_mode=clone` for every longer shot. A new-work shot is 13-14 s
(330-342 frames at 24 fps), so ~71 % of every clip was a clone of one rendered frame. In
`quality-20261130-0143` the delivered 28 s master had `quality.freeze_ratio 0.7902`
(22,125 ms of `freezedetect` intervals over 672 frames).

0.4.0:

- renders every frame the host asks for: one Blender invocation per needed scene shot, with
  the render length = the longest requested shot that maps onto that scene shot
  (`adapter.scene_frame_plan`), passed to `scene.py` as `LS5_SCENE_FRAMES` ("1:342,2:330");
- re-times the authored 96-frame beats onto the requested length (linear control paths, so
  the beats keep their order but span the whole shot);
- adds deterministic quasi-periodic secondary motion (body sway, arm idle, clock second
  hand, sign sway, `motion.py`) so no stretch of the shot is a still image. Its amplitude
  floor is deliberate: a static frame is the defect being fixed, while the creative
  `performance` token still shapes the arm gesture amplitude;
- encodes exactly the requested frame count; frame cloning remains only as a defensive
  fallback when a renderer produced too few frames, and the reply then reports
  `rendered_frames` / `cloned_frames` per clip (a normal 0.4.0 run reports 0 clones);
- keeps the 96-frame path byte-identical to 0.3.0 (same keyframes, same camera command,
  same ffmpeg command), so short/factory requests and the rollback comparison are unchanged.

No new dependency, no RNG, no network: the scene is built from the same primitive list and
every motion value is a pure function of (frame, shot length, creative look). Repeated
identical requests produce byte-identical clips (measured in `tools/blender_freeze_ab.py`).

## What 0.4.0 consumes (unchanged from 0.3.0)

`params.creative` (schema `ls5-creative-binding/1`, stage `CLIPS`; written by
`production/creative_binding.py`) is mapped onto existing scene primitives only:

| creative field | renderer primitive | vocabulary (ASCII tokens, case-insensitive) |
| --- | --- | --- |
| `camera` | `camera.lens` (\d+mm) + camera start/end keyframes | `locked/static`, `slow-push/push-in/dolly-in`, `pull-back/pull-out/dolly-out`, `pan-left`, `pan-right`; optional `NNmm` |
| `entry` | protagonist root entry keyframes | `from-left`, `from-right` (enter by frame 20), `delayed` (frame 40) |
| `exit` | protagonist root exit keyframes | `exit-left`, `exit-right` (leave after frame 70), `holds/stays` (no exit motion) |
| `performance` | arm rotation amplitude | `subtle/restrained` (x0.6), `exaggerated/emphatic/big` (x1.5) |

Entry/exit/beat frames are expressed in authored 96-frame units and re-timed to the shot
length. `sound` is in the CLIPS whitelist but the renderer has no audio primitive (clips are
encoded `-an`): it is reported in `reply.creative.unsupported_fields`, never mapped.
Unrecognised token values are reported as `ignored_values`; a malformed creative block never
fails a render. Free-form prose is deliberately not parsed.

## request.settings (validated by plugin_registry.run)

| setting | effect |
| --- | --- |
| `engine` | only `workbench` can be rendered; anything else fails closed with `unsupported_setting` |
| `resolution` | only `540x960` (the authored scene); anything else fails closed |
| `samples` | mapped to Workbench `scene.display.render_aa` (1->OFF, 2->FXAA, 5/8/11/16/32) |

## Reply

`reply.clips[]`: `shot`, `mp4`, `sha256`, `bytes`, `frames`, `scene_shot`,
`rendered_frames`, `cloned_frames`. `reply.scene_frames` echoes the render length per scene
shot. `reply.creative` (only when a card is present): `stage`, `applied_shots`, `applied`
(read back from Blender), `unsupported_fields`, `ignored_values`, `shared_scene_shots`.
`reply.settings` echoes requested/applied settings when settings were supplied.

## Limitations (honest)

- One Blender invocation renders each needed scene shot once. Requested shots map to scene
  shots 1..3 cyclically; when two requested shots share a scene shot with different looks
  only the first look is rendered and the pair is listed in `shared_scene_shots` (same as
  0.3.0). A longer shot and a shorter shot sharing one scene shot share the same render; the
  shorter one is trimmed.
- The secondary motion is a deterministic placeholder performance, not acting direction: the
  scene is still the built-in built-in sample scene with no character rig or asset control.
  It guarantees visible motion; it cannot create facial expression or physical correctness.
- Workbench has no light objects, so no kelvin/lighting primitive exists; no colour LUT
  stage is wired, so palette is not a CLIPS creative field.
- Render cost grows linearly with shot length: 672 frames across two scene shots measured
  ~31 s of Blender render on this host vs ~11 s for 0.3.0's 192 fixed frames (see
  `tools/blender_freeze_ab.py` evidence). Still far inside the 1800 s plugin timeout.

## Files / rollback

- `adapter.py` computes per-scene-shot render lengths and encodes requested frame counts.
- `scene.py` renders the requested frames; `motion.py` holds the pure timing helpers.
- `manifest.json` version 0.4.0 (same id/capability/settings shape as 0.3.0).
- Rollback: keep `blender.npr-scene` current at 0.3.0 (untouched, still installed in the
  formal registry); 0.4.0 is staged only under `plugins-work` until it is adopted.
