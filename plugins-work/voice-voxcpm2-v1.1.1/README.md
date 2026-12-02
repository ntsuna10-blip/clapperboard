# voice.voxcpm2 1.1.1 (staging)

Sample-rate fix on top of 1.1.0. This source directory does not modify an installed
registry. Earlier versions remain in [v1.0](../voice-voxcpm2-v1.0/) and
[v1.1](../voice-voxcpm2-v1.1/) for historical comparison; their old rate behavior
is not valid evidence for newly accepted output.

## What changed

- **WAV sample rate.** `worker.py` wrote `getattr(model, "sample_rate", 0) or 16000`.
  The `voxcpm.VoxCPM` wrapper has no rate attribute, while VoxCPM2 decodes at 48 kHz
  (`audio_vae_config.sample_rate=16000` is the encoder rate, `out_sample_rate=48000` the
  decode rate; `VoxCPM2Model.sample_rate` is 48000). Every 48 kHz waveform was therefore
  tagged 16 kHz: playback was 3x slow/low and local ASR could not transcribe it. The
  waveform itself was never resampled — only mislabelled.
- **Rate resolution order** (`resolve_sample_rate`): explicit request/settings
  `sample_rate` -> `model.tts_model.sample_rate` -> `model.sample_rate` -> VoxCPM2
  default 48000. There is no 16 kHz fallback for this model. The generated waveform is
  written as-is (no resampling).
- **Reply.** `rate` / `sample_rate` / `sample_rate_source` are echoed, so a take is
  self-describing (`tts_model` for VoxCPM2, `model`, `request`, or `default`).
- **Adapter.** Forwards an optional, validated `sample_rate` (request or settings) to the
  worker; when absent the worker payload is byte-identical to 1.1.0. Invalid overrides fail
  closed with `protocol_error` instead of silently changing speech.
- **Manifest.** 1.1.1, adds the optional integer `sample_rate` setting (no default, so a
  1.0.0/1.1.0 request gets exactly the previous effective settings) and documents the
  48 kHz output in `i18n.purpose`.
- Seeding is unchanged from 1.1.0 (stable per-line seed; deterministic algorithms are
  still not forced). See the [probe](../../tools/voice_determinism_probe.py).

## Wire compatibility

A 1.0.0 request (`text` / `out_wav` / `device` / `timesteps`) and a 1.1.0 request
(with `seed` / `line_id`) are accepted unchanged. The only new request field is the
optional `sample_rate` override.

## Probe

```text
python tools/voice_determinism_probe.py run --spec ./story-spec.json --label pass1 --out ./probe-output/pass1.json --source plugins-work/voice-voxcpm2-v1.1.1
python tools/voice_determinism_probe.py run --spec ./story-spec.json --label pass2 --out ./probe-output/pass2.json --source plugins-work/voice-voxcpm2-v1.1.1
python tools/voice_determinism_probe.py compare --first ./probe-output/pass1.json --second ./probe-output/pass2.json --out ./probe-output/comparison.json
```

The probe installs this staging plugin into a throwaway registry under the evidence
directory and dispatches selected lines through `production.plugin_dispatch`,
the plugin host, adapter and worker. Supply a valid story spec, compatible model
and runtime; use a disposable output directory. This documentation change did
not execute these commands. Rate correctness, repeatability and accepted vocal
performance require separate evidence.
