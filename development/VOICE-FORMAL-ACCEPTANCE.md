# VOICE-FORMAL-ACCEPTANCE — voice.voxcpm2 1.1.0 in formal data

Date: 2026-11-30 (Asia/Taipei), acceptance window 07:50–08:05 local.
Owner: voice formal acceptance agent, authorized by the Clapperboard maintainer.
Scope: formal data `<data-dir>` plugin upgrade + two formal new-work takes.
Baseline worktree: `<integrated-worktree>` @ `f2e39fd`
(clean at start; both runs recorded `head f2e39fd, dirty: false`).

**Verdict: PASS.** `voice.voxcpm2` 1.1.0 is installed and enabled in formal data with
1.0.0 retained for rollback. Two independent formal new-work runs of the same 2-shot story
produced **bit-identical per-line TTS WAVs** and **identical shot plan/timeline**;
both delivery verdicts are PASS. Video bytes differ and are not claimed deterministic.

---

## 1. Plugin install (formal data, existing registry — no new installer)

Command (existing CLI, run from the host worktree; no code change, no new installer):

```powershell
cd <integrated-worktree>
python -X utf8 -B -m production.plugin_registry `
  --data-dir <data-dir> install `
  --source <internal-docs>\plugins\voice-voxcpm2-v1.1
```

Result (captured): `{"ok": true, "plugin": "voice.voxcpm2", "version": "1.1.0",
"previous": "1.0.0", "enabled": true}`.

| item | before | after |
| --- | --- | --- |
| `plugins/state.json` revision | 46 | **47** |
| `plugins/state.json` sha256 | `dcc888cde539e1b525a033f4fd4fd1b421d480e79bc1e850cd47d41d3afc540b` | `2b1c38ce3984b4fe523c6c71b113bb16e201937cd56f1a6aa55251d4a3e53f56` |
| voice current / previous | 1.0.0 / — | **1.1.0 / 1.0.0** |
| voice enabled | true | true |
| installed_at | 2026-11-29T10:11:06+00:00 | 2026-11-29T23:52:52+00:00 |
| installed version dirs | 1.0.0 | **1.0.0 + 1.1.0** |
| `/api/plugins` voice row | version 1.0.0, previous null, enabled true | version **1.1.0**, previous **1.0.0**, enabled true |
| settings_effective | device cuda, timesteps 10 | unchanged (cuda, 10); new optional `seed` has no default |

The live formal Studio (`python -m studio --data-dir <data-dir>
--port 18646`, PID 19832) was not restarted and served the new state on the next
`GET /api/plugins`. Data-root fingerprint `fc91e855…af6a` confirms it reads `<data-dir>`.

### File SHAs (state record + version dirs; verified byte-equal)

| file | 1.0.0 (retained, unchanged) | 1.1.0 (installed) | staging v1.1 |
| --- | --- | --- | --- |
| `adapter.py` | `dad3da856c22f5414867d0c8df11f3533e7d8c07b0e862ec4ac9b7faf19ae6f0` | `20d11db7ff7538433233b803648d9c87abc5d5fa1b8b3d6a3c5a647f53ca49d4` | same |
| `manifest.json` | `3d32764066154942c335b7fa3a418cf877153e555d4ed7305d1638a6073e4adf` | `6e78a7fa06cacb5cd8f02efe3000b15f451a26da435c6247751cad343a509912` | same |
| `worker.py` | `76b3bada14ec0f8e4a00660ff5d6d616f86f0ce38e2a35a003bdbe66ff21b183` | `9a0e19db69a5b7cb73bd865fd560b91295f8886b4c68def4b111c5a8042515b0` | same |

Record `sha256` is `null` because the source is a directory (registry only stores an
archive digest for ZIP installs). `check_compatibility()` returns
`{"ok": true, "reasons": []}`; `select_plugin(<data-dir>, "voice.voxcpm2_local")`
selects 1.1.0. No `.install.lock`, `.stage-*` directory, or extra file was left behind.
The registry writes no separate `install.json`/install receipt file (state.json is the
install record); the install command output is kept at
`logs/install-1.1.0.json`.

## 2. Two formal runs, same story spec

Story spec reused from the accepted alu-extra-bowl work (no new authoring):
`<local-workspace>\new-work-acceptance\quality-freeze-20261130-0424\inputs\story_spec.json`,
sha256 `bd939f8313efe3109ee441e66645140281dbeca134728619cfff8fba8a263530`
(2 shots, 4 dialogue lines). Runs were written to fresh temp run dirs; accepted runs and
masters were only read.

```powershell
cd <integrated-worktree>
# stage twice (identical inputs: director_plan sha aa160bcc…, creative sha 17375698…)
python -X utf8 -B tools\new_work_production.py story `
  --run-dir <voice-workdir>-formal-accept\run1 --spec <spec> `
  --plugins-from <data-dir>/plugins
# formal stage machine, installed plugins only
python -X utf8 -B tools\new_work_production.py run `
  --run-dir <voice-workdir>-formal-accept\run1 --plugins-from <data-dir>/plugins
# (same two commands for run2)
```

Both runs bootstrapped an exact read-only copy of the **formal** registry into the run dir:
`source_root = <data-dir>/plugins`, `source_state_sha256 = copied_state_sha256 =
2b1c38ce…53f56`, `state_revision = 47`, `files = 50` (same in both receipts).
Stage plugins selected: `voice.voxcpm2 1.1.0`, `npr.illustration 1.2.0`,
`blender.npr-scene 0.4.0` (all `ok: true`, manifests `6e78a7fa…`/`b4deecdd…`/`81dcc25b…`).

| | run1 | run2 |
| --- | --- | --- |
| run dir | `<voice-workdir>-formal-accept\run1` | `…\run2` |
| job id | `nw-20261129-235314-20fe21` | `nw-20261129-235724-95d1bb` |
| job status | COMPLETED / DONE | COMPLETED / DONE |
| receipt `ok` | true | true |
| `formal_completed_verification` | PASS | PASS |
| delivery verdict | `ls5-delivery-verdict/1` **ok true** (9/9 checks PASS) | **ok true** (9/9 PASS) |
| run elapsed | 174.67 s | 174.50 s |
| git head recorded | `f2e39fd` dirty false | `f2e39fd` dirty false |

## 3. Comparison — TTS and shot timing identical

Machine: RTX 5070 12 GB, GPU 0 % before run, torch 2.11.0+cu130, voxcpm python 3.11.18,
model `<models-dir>/VoxCPM2`, device cuda, timesteps 10.
Seed contract (recorded in both receipts): `sha256(story_spec_sha256 + NUL + line_index +
NUL + text) mod 2**31`, story spec sha `bd939f83…3530`, `seed_supported: true`,
`seeds_applied: 4/4`, `seed_source: request`.

### Per-line TTS WAV (recorded sha re-verified against the WAV on disk in both runs)

| line | seed | run1 wav sha256 | run2 wav sha256 | samples | raw ms | speech ms | identical |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | 1723217525 | `8f8915afcedeeb01005170df94a9bf9945b7f42c1b6798d551da91b6043f15a5` | identical | 84480 | 5280 | 5182 | yes |
| 1 | 1601609616 | `f14b9dd635e5c7061e8b6c0dbde8444f342dbf292c2a26c72b172f2261ca4629` | identical | 161280 | 10080 | 9687 | yes |
| 2 | 1872095873 | `b4ea300133917f6bbf48ea91828a84b75cc50793fe0d1cfeec7b10449008a2fb` | identical | 130560 | 8160 | 7892 | yes |
| 3 | 22250820 | `5e96cb2f900385bcd244fca04419809d13b447bc8627c89cd151dcb52f2701df` | identical | 69120 | 4320 | 3890 | yes |

`AUDIO_PREP.voice_seeds = [1723217525, 1601609616, 1872095873, 22250820]` in both runs;
`quality.measurements.tts` carries the same sha256/seed/seed_applied rows.

### Shot plan, audio windows and total duration

| measurement | run1 | run2 |
| --- | --- | --- |
| shot 1 planned / dialogue frames | 5730 ms / 138 planned → **378 frames** | same |
| shot 1 duration (basis dialogue-window) | **15750 ms** | same |
| shot 2 planned / dialogue frames | 4830 ms / 116 planned → **306 frames** | same |
| shot 2 duration | **12750 ms** | same |
| dialogue window shot 1 | raw 15360 / speech 14869 / tail 491 ms (2 lines) | same |
| dialogue window shot 2 | raw 12480 / speech 11782 / tail 698 ms (2 lines) | same |
| timeline total frames | **684** (`AUDIO_PREP.timeline_total_frames`) | same |
| total duration | **28.5 s** (quality.measurements + master ffprobe 28.500000) | same |
| master frames / fps | 684 / 24 | 684 / 24 |

Checks from `comparison.json`: all required checks true —
`tts_lines_identical, shot_plan_identical, shot_frames_identical, shots_identical,
dialogue_windows_identical, timeline_total_frames_equal, duration_s_identical,
master_duration_identical, master_frames_identical, seed_algorithm_equal,
audio_stage_seeds_equal, audio_stage_seeds_applied_both, story_spec_sha_equal,
bootstrap_state_sha_equal, voice_plugin_version_is_1_1_0, receipt_ok_both,
job_completed_both, formal_completed_verification_pass_both, delivery_verdict_ok_both`.

### Video bytes (reported, not claimed)

| | run1 | run2 |
| --- | --- | --- |
| master MP4 sha256 | `6b9dd3c9c9a5daf59a7c90875e90941aa1c708b727eba78402c0b4273d757d80` | `87101059ab8c88fe955864ff7c3cdd7ff894b7d4aa7ae8f7792a7abecf73b755` |
| master bytes | 5,223,855 | 5,224,384 |
| clip shot 1 / shot 2 sha | `017dca93…` / `599dcaab…` | `98b2a359…` / `599dcaab…` (shot 2 identical) |

Video render/mux bytes differ (KEYFRAMES/CLIPS/ASSEMBLE are outside the voice change), so
MP4 byte equality is **not** claimed. Frames, fps, duration and all delivery-verdict checks
are identical.

## 4. Formal data integrity

Metadata+content snapshot of `<data-dir>` before install and after both runs
(74,803 → 74,806 files):

- **added (exactly expected):** `plugins/voice.voxcpm2/versions/1.1.0/adapter.py`,
  `…/manifest.json`, `…/worker.py` (sha256 match staging).
- **changed (exactly expected):** `plugins/state.json` (revision 46→47, sha above).
- **no removals**; 1.0.0 tree byte-identical to the pre-install snapshot; no other plugin
  version changed.
- `auto_production.sqlite3-shm` mtime changes are the live Studio's SQLite shared-memory
  sidecar: content sha256 identical before/after, and it keeps changing with identical
  content every ~60 s while idle (proven by an idle observation), while
  `auto_production.sqlite3` (content sha `0aec2c4a…`) and the 0-byte WAL are unchanged.
  This is not a content write from the pipeline; the runner uses its own
  `<run>/formal-queue-absent.sqlite3`.
- The formal registry state sha was still `2b1c38ce…` after both runs
  (runs only mutate their read-only copies, which record plugin `last_outcome` locally).
- Accepted work dirs under `<local-workspace>\new-work-acceptance\*` were read-only: newest
  mtime in any of them is 2026-11-30 04:32 local, before this acceptance started.
  No accepted master/approved run was overwritten.

## 5. Verdict and rollback

**PASS** — voice.voxcpm2 1.1.0 stays installed in formal data (current 1.1.0, enabled,
previous 1.0.0 retained). Two same-spec formal takes produced identical TTS WAVs, identical
dialogue windows, identical shot frames and total timeline (684 frames / 28.5 s), and both
delivery verdicts PASS. 1.0.0 remains byte-identical on disk for immediate rollback.

Rollback command (existing registry; flips current back to 1.0.0, keeps 1.1.0 files;
state revision becomes 48):

```powershell
cd <integrated-worktree>
python -X utf8 -B -m production.plugin_registry `
  --data-dir <data-dir> rollback --id voice.voxcpm2
# then verify: GET http://127.0.0.1:18646/api/plugins -> version 1.0.0
```

Manual pre-install restore point: `before/state-before.json` (sha256 above) plus the intact
`versions/1.0.0` directory. Rollback was **not executed** because the acceptance passed.

## 6. Evidence

All under `<voice-workdir>-formal-accept\`:

- `before/state-before.json`, `before/plugin-state-before.json`,
  `before/plugins-api-before.json`, `before/data-snapshot-before.json`
- `logs/install-1.1.0.json`, `after/plugin-state-after-install.json`,
  `after/plugin-integrity.json`, `after/plugins-api-after-install.json`
- `logs/run1-story.log`, `logs/run1.log`, `run1/receipt.json`
- `logs/run2-story.log`, `logs/run2.log`, `run2/receipt.json`
- `comparison.json` (full comparison + checks), `tts_rows`
- `after/final-state.json`, `after/plugins-api-after-runs.json`,
  `after/data-snapshot-after-runs.json`, `after/data-integrity.json`
- `snapshot_data.py`, `compare_runs.py` (read-only evidence scripts)

Related prior evidence: `<voice-workdir>-determinism\RESULT-voice-determinism.md`,
`<voice-workdir>-determinism\probe-20261130\`,
`<voice-workdir>-determinism\takes-20261130\`.

## 7. Notes / limits

- Bit-identical TTS is measured on this machine/config only (RTX 5070, driver 621.40,
  torch 2.11.0+cu130, cuda, timesteps 10, warm torch inductor cache, model
  `<models-dir>/VoxCPM2`). A driver/torch/model change can change kernels; re-run the probe
  before relying on byte equality. Deterministic algorithms are intentionally not forced
  (torch.compile/CUDA-graph path).
- The host worktree advanced from `f2e39fd` to `f4fa241` ("Make plugin recovery staging
  writes restartable", 08:00:47 local) by concurrent integration while this acceptance ran.
  The commit touches only `RESULT-update-recovery-v4.md`, `tools/release/source/installer/
  clapperboard.py` and `tools/release/tests/test_installer_lifecycle.py`; both acceptance
  runs recorded `head f2e39fd, dirty: false`, so the result stands for the stated baseline.
  The report was **not** committed into `development/` (optional) to avoid writing into
  another integrator's in-flight commit; this file in `<internal-docs>` is the
  acceptance record.
- No app/release change, no publish, no paid API, no ComfyUI fallback, no accepted master
  touched.
