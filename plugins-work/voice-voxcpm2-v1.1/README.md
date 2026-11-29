# voice.voxcpm2 1.1.0 (staging)

Deterministic-seed upgrade of the installed 1.0.0 plugin. The installed registry
(`<data-dir>/plugins`) is not modified by this directory; 1.0.0 stays available for
rollback as `<internal-docs>\plugins\voice-voxcpm2` and as the committed
copy in `plugins-work/voice-voxcpm2-v1.0`.

## What changed

- `worker.py` reseeds `random`, `numpy.random`, `torch` CPU and every CUDA device from a
  stable seed immediately before `model.generate` (model construction and its warm-up
  generate run first, so weight loading cannot shift the generator state). VoxCPM2 draws a
  fresh `torch.randn` latent per autoregressive patch inside the flow-matching decoder,
  which is why identical text used to stop at different lengths.
- Seed source, in order: `request["seed"]` -> optional `settings.seed` (manifest setting)
  -> `sha256(line_id + NUL + text) mod 2**31`. The result echoes `seed` / `seed_source`.
- `adapter.py` forwards the resolved seed and `line_id` to the worker. The outer wire
  format is unchanged: 1.0.0 requests (text / out_wav / device / timesteps) are still
  accepted and receive the derived stable seed.
- `manifest.json` is 1.1.0, adds the optional integer `seed` setting (no default, so a
  1.0.0 request gets exactly the 1.0.0 effective settings) and documents seeding in
  `i18n.purpose`.

## Deterministic algorithms are not forced

The pinned runtime runs the model through `torch.compile(mode="reduce-overhead")`
(CUDA graphs + Triton kernels); `torch.use_deterministic_algorithms(True)` has no
deterministic implementation for every op used there and would abort generation. Seeding
removes the dominant stochastic term; residual kernel-level variance is measured with
`tools/voice_determinism_probe.py` and reported in `RESULT-voice-determinism.md`, not
claimed away.

## Probe

```
python tools/voice_determinism_probe.py run --spec <staged story_spec.json> --label pass1 ^
    --out <evidence>/pass1.json --source <internal-docs>\plugins\voice-voxcpm2-v1.1
python tools/voice_determinism_probe.py run --spec <staged story_spec.json> --label pass2 ^
    --out <evidence>/pass2.json --source <internal-docs>\plugins\voice-voxcpm2-v1.1
python tools/voice_determinism_probe.py compare --first <evidence>/pass1.json ^
    --second <evidence>/pass2.json --out <evidence>/comparison.json
```

The probe installs this staging plugin into a throwaway registry under the evidence
directory and dispatches every line through `production.plugin_dispatch` -> isolated
plugin host -> adapter -> worker; it never calls voxcpm directly and never writes
`<data-dir>`.
