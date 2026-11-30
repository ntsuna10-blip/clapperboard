# voice.voxcpm2 1.1.1 (staging)

Sample-rate fix on top of 1.1.0. The installed registry is not modified by this
directory; 1.0.0 and 1.1.0 stay available for rollback as
`<internal-root>\\<internal-tools>\\plugins\\voice-voxcpm2-{v1.0,v1.1}` and as the committed
copies in `plugins-work/voice-voxcpm2-v1.0` / `voice-voxcpm2-v1.1`.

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
- Seeding is unchanged from 1.1.0 (stable per-line seed; deterministic algorithms still not
  forced — see `RESULT-voice-determinism.md`).

## Wire compatibility

A 1.0.0 request (`text` / `out_wav` / `device` / `timesteps`) and a 1.1.0 request
(with `seed` / `line_id`) are accepted unchanged. The only new request field is the
optional `sample_rate` override.

## Probe

```
python tools/voice_determinism_probe.py run --spec <staged story_spec.json> --lines 0,1,2,3 \\
    --label pass1 --out <evidence>/pass1.json \\
    --source <internal-root>\\<internal-tools>\\plugins\\voice-voxcpm2-v1.1.1
python tools/voice_determinism_probe.py run --spec <staged story_spec.json> --lines 0,1,2,3 \\
    --label pass2 --out <evidence>/pass2.json \\
    --source <internal-root>\\<internal-tools>\\plugins\\voice-voxcpm2-v1.1.1
python tools/voice_determinism_probe.py compare --first <evidence>/pass1.json \\
    --second <evidence>/pass2.json --out <evidence>/comparison.json
```

The probe installs this staging plugin into a throwaway registry under the evidence
directory and dispatches every line through `production.plugin_dispatch` -> isolated
plugin host -> adapter -> worker; it never calls voxcpm directly and never writes
`<internal-root>\\data`.
