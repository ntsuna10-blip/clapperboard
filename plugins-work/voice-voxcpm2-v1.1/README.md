# voice.voxcpm2 1.1.0 (staging)

Historical deterministic-seed upgrade of the 1.0.0 plugin. Keeping this source
directory does not modify an installed registry. The earlier source remains in
[voice-voxcpm2-v1.0](../voice-voxcpm2-v1.0/).

The later [1.1.1 adapter](../voice-voxcpm2-v1.1.1/README.md) fixes the sample-rate
labeling error in this version. Retaining the old source is not a recommendation
to generate or accept new audio with the old rate behavior.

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
[tools/voice_determinism_probe.py](../../tools/voice_determinism_probe.py).
Repeatability depends on the recorded model, backend and environment; this
documentation change did not rerun the probe.

## Probe

For controlled historical comparison, the existing probe accepts an explicit
`--source plugins-work/voice-voxcpm2-v1.1`, a valid `--spec`, and an isolated
`--out` directory. It installs the selected staging source into a registry under
that output directory and invokes the plugin host. It requires a compatible
model and runtime and produces real files; this is not a dependency-free test.
Use the current sample-rate contract when assessing any output.
