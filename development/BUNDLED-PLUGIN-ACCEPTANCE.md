# BUNDLED-PLUGIN ACCEPTANCE — Clapperboard 拍板 2.1.3 (build 2.1.3-release-20261201j)

Acceptance window: 2026-11-30 05:49–06:00 Asia/Taipei (2026-11-29T21:49Z–21:59Z).
Verdict: **PASS** for both bundled plugins as shipped, with one documented residual
(engine-path override). This is an isolated acceptance run; no formal data, release
build, published repository or app/pipeline logic was modified.

## 摘要（繁中）

- 發行包已從 ZIP 隔離安裝至 `<local-workspace>\release-accept-213\install`（非 %LOCALAPPDATA%、非 <data-dir>），2,098 檔逐檔 SHA-256 驗證通過。
- Studio 2.1.3 啟動於 `http://127.0.0.1:18720`；`/api/plugins` 列出 **npr.illustration 1.2.0** 與 **blender.npr-scene 0.4.0**，兩者 enabled；`install.json -> bundled_plugins` 同為這兩版。
- **npr.illustration 1.2.0：PASS** — 經安裝版 Studio 的插件登錄／隔離宿主真實渲染 96 幀 360×640／24fps H.264，兩次逐位元相同（sha256 `89c1a63e…`），解碼 0 錯誤。
- **blender.npr-scene 0.4.0：PASS** — 以插件設定 API 設定 workbench／540×960／samples 8，經宿主真實呼叫 Blender 5.3 渲染 96 幀（96 張唯一 PNG、cloned_frames=0）並編碼 540×960／24fps H.264（bt709 primaries、tv range），兩次逐位元相同（sha256 `445638f1…`），解碼 0 錯誤；render_s≈5.3–5.4 秒。
- **無引擎路徑 fail-closed：PASS** — 以故障注入（僅把出貨插件的 `DEFAULT_BLENDER` 常數指向不存在路徑的臨時複本）驗證：`ok=false / failure=not_configured / error="Blender not found (set LS5_BLENDER)"`，無任何 mp4、out_dir 未建立；出貨插件檔案 SHA-256 前後一致。
- **殘留（Residual）**：出貨插件宿主以白名單環境啟動 adapter，`LS5_BLENDER`／`BLENDER`／`LS5_RUNTIME_DIR`／`LS5_ROOT` 不會傳入 adapter；因此插件 README 所述「以 `LS5_BLENDER` 指定引擎」在安裝版宿主路徑中無效（本機因 Blender 位於標準路徑而成功）。同理 FFmpeg 依賴啟動器的 PATH 注入。另有 `/api/plugins/run` 對 adapter 分類失敗仍回 HTTP 200（失敗在 `result.ok=false`）等觀察，詳見文末。
- 證據鏡像：`<internal-docs>\bundled-accept-213\`（49 檔、2.18 MB、含 SHA256SUMS.txt）；完整原始證據在 `<local-workspace>\release-accept-213\evidence\`。

## 1. Baseline and install

| item | value |
| --- | --- |
| Release ZIP | `<build-root>\2.1.3-release-20261201j\clapperboard-2.1.3-release-20261201j.zip` |
| ZIP size | 114,342,316 bytes (2,099 entries) |
| ZIP SHA-256 | `093a60776fa7f8eb0c8ff095864bb2d67d9b00b48c694fdab79f377e2d73c7eb` (matches expected `093a6077…`) |
| Extracted to | `<local-workspace>\release-accept-213\package\clapperboard-2.1.3-release-20261201j` (2.4 s) |
| Install command | `<package>\Install.cmd <local-workspace>\release-accept-213\install` (real entry point, positional root) |
| Install result | exit 0, 15.2 s, **2,098 files verified**, layout `copy` (per-user, no admin, `registry_writes: 0`) |
| install.json | product 2.1.3 / build `2.1.3-release-20261201j` / data_dir `<root>\data` / elevated false |
| bundled_plugins | `["blender.npr-scene@0.4.0", "npr.illustration@1.2.0"]` |
| runtime | CPython 3.14.10; FFmpeg/ffprobe `n9.0.2-49-gc179411bbb-20261111`; runtime manifest sha256 `ae88dc8eb711eb2900a5a7c7a8e1b80be82b88ff1e9cdf5f306aabcc24136ce4` |
| post-test verify | `{"checked": 2098, "missing": [], "changed": [], "ok": true}` |
| install receipt | `<root>\receipts\install-2.1.3-release-20261201j.json` |

Bundled plugin bootstrap landed in `<root>\data\plugins`:

```
data/plugins/blender.npr-scene/versions/0.4.0/{adapter.py,manifest.json,motion.py,scene.py,README.md}
data/plugins/npr.illustration/versions/1.2.0/{adapter.py,manifest.json,picture.py,README.md}
data/plugins/state.json
```

All five blender files and all four npr files match `BUILD.json.bundled_plugins[*].files[*].sha256`
exactly (payload `plugins/` dir vs installed `data/plugins/` dir; see `install-studio-evidence.json`).
Example: blender `adapter.py` = `38c6e9ab3955d82721b7f4f9b7736d3a467a0f0fe18e57486dfdbde23ded84be`;
npr `adapter.py` = `7b5cb9046ffe30e17bf18a036c6c97a3121ebddd4b898904762aa73ba14e28ef`.

## 2. Studio start and plugin list

Start (background job; browser disabled, own data dir):

```powershell
$env:LS5_NO_BROWSER='1'
$env:LS5_DATA_DIR='<local-workspace>\release-accept-213\install\data'
& '<local-workspace>\release-accept-213\install\Start.cmd' --port 18720
```

- Origin `http://127.0.0.1:18720`, studio PID 11032, started_at `2026-11-29T21:52:05+00:00`.
- `GET /api/about` → `{"name":"拍板","version":"2.1.3","author":"林宏達","license":"GPL-3.0","links":{}}`
- `GET /api/plugins` (schema `ls5-plugins/1`):
  - `blender.npr-scene 0.4.0` — enabled true, capability-adapter, GPL-3.0-only,
    capabilities `["gen.blender_animation"]`, settings schema
    `engine(enum workbench)/resolution(enum 540x960)/samples(integer)`, installed_at `2026-11-29T21:51:50+00:00`.
  - `npr.illustration 1.2.0` — enabled true, capability-adapter, GPL-3.0-only,
    capabilities `["gen.npr_illustration"]`, settings schema `fps(integer)/shots(string)`.
- UI check (Playwright + local Chrome): plugin centre dialog shows 2 installed cards, both
  「已啟用」; the Blender settings panel shows engine `workbench`, resolution `540x960`,
  samples `8` — screenshots `ui-plugin-centre.png`, `ui-plugin-centre-blender-settings.png`.
- Studio was stopped after the tests (`taskkill /PID 11032 /T /F`); ports 18720 and 18721 had
  no listeners and `/api/about` was down.

## 3. npr.illustration 1.2.0 — real render through installed plugin host — PASS

Requested through the installed Studio's public plugin API (studio.py →
`production/plugin_registry.run` → `production/plugin_host` isolated subprocess → plugin
`stdin-json/1` adapter), using the package's own runtime:

```json
{"id": "npr.illustration",
 "request": {"out_dir": "…\\evidence\\renders\\npr-run1", "fps": 24,
             "shots": [{"shot": 1, "start_frame": 0, "end_frame": 96}]}}
```

| run | HTTP | host reply | file sha256 | bytes | resolution | frames | fps | decode |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| npr-run1 | 200 in 0.512 s | ok=true, elapsed_s 0.51 | `89c1a63e6afccfa29e00566b64a337aa8489c9a7ad51a6a266ea915b2f17f45c` | 43,315 | 360×640 | 96 | 24/1 | exit 0 |
| npr-run2 | 200 in 0.528 s | ok=true | `89c1a63e6afccfa29e00566b64a337aa8489c9a7ad51a6a266ea915b2f17f45c` | 43,315 | 360×640 | 96 | 24/1 | exit 0 |

- **Deterministic repeat: PASS** — two independent requests produced byte-identical MP4
  (`deterministic_sha256_equal: true`); the adapter's own reply sha256 also equals the file sha256.
- ffprobe (full JSON in `renders/npr-run1-ffprobe.json`): H.264 High, `yuv420p`, 360×640,
  `r_frame_rate=24/1`, `nb_frames=96`, `duration=4.000000`, bit_rate 84,184,
  `format_name=mov,mp4,…`; container carries no explicit color tags (all color fields null) —
  decode verified anyway.
- Full decode check: `ffmpeg -v error -xerror -i shot-1.mp4 -f null -` exit 0, empty stderr.

## 4. blender.npr-scene 0.4.0 — real Blender 5.3 render through installed plugin host — PASS

### 4.1 Engine/plugin settings configured through the shipped settings API

```http
POST /api/plugins/action
{"action":"configure","id":"blender.npr-scene",
 "values":{"engine":"workbench","resolution":"540x960","samples":8}}
→ 200 {"ok":true,"plugin":"blender.npr-scene","settings":{...}}
```

`GET /api/plugins` then reported `settings = settings_effective = {"engine":"workbench","resolution":"540x960","samples":8}`.
The registry merged those stored settings into the stage request; the adapter's reply reports
`settings.requested = {engine:workbench, resolution:540x960, samples:8}` and
`settings.applied = {…, render_aa:"8"}`.

Engine path: Blender **5.3.0** (build 2026-11-10) is installed at
`<Blender install>\blender.exe`, which is the plugin's
standard-path candidate; the adapter's `find_blender()` probe resolves that path (probe output in
`accept-run.log`). Real-Blender proof: the render created `__pycache__/motion.cpython-313.pyc`
inside the installed plugin directory — CPython 3.13 bytecode from Blender 5.3's embedded
interpreter (bundled runtime is CPython 3.14, magic `2b0e0d0a` vs Blender pyc `f30d0d0a`); the
cache was preserved as evidence and then removed, after which the installed plugin files again
match the payload exactly.

### 4.2 Render request / results

Request: `{"out_dir":"…\\renders\\blender-run1","fps":24,"shots":[{"shot":1,"start_frame":0,"end_frame":96}]}`
(stored settings applied by the registry).

| run | HTTP | render_s | adapter elapsed | MP4 sha256 | bytes | PNG frames | rendered/cloned | fps | decode |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| blender-run1 | 200 in 5.853 s | 5.38 | 5.851 s | `445638f17c82e7421c907eeba98678090d8688dd51b822f237c778fe5d7fef20` | 330,676 | 96 | 96 / 0 | 24 | exit 0 |
| blender-run2 | 200 in 6.817 s | 5.33 | 6.814 s | `445638f17c82e7421c907eeba98678090d8688dd51b822f237c778fe5d7fef20` | 330,676 | 96 | 96 / 0 | 24 | exit 0 |

- **Deterministic repeat: PASS** — byte-identical MP4 across two independent Blender invocations;
  96 unique frame sha256 per run (`renders/blender-run{1,2}-frames-sha256.json`); frame content is
  real (non-blank): frame-0001.png 540×960 RGBA, mean RGB ≈ (65.3, 65.8, 68.3), stddev ≈ (19.9, 16.4, 17.9);
  sample frames and full per-frame hashes are in the evidence mirror.
- ffprobe (`renders/blender-run1-ffprobe.json`): H.264 High, `yuv420p`, **540×960**,
  `r_frame_rate=24/1`, `nb_frames=96`, duration 4.000000, bit_rate 657,306,
  `color_primaries=bt709`, `color_transfer=iec61966-2-1` (sRGB), `color_range=tv`,
  `color_space` unset. **BT.709 primaries + clean decode** verified.
- Blender scene evidence: `blender-result.json` (schema `ls5-blender-scene/1`) reports shot-1,
  96 frames, 540×960, 24 fps, factory camera start/end and lens 42 mm.

## 5. Fail-closed without a configured Blender engine — PASS

Because this machine has Blender at the hard-coded standard path, “Blender absent” cannot be
produced without touching the shared installation. Fault injection was used instead, transparently
and without modifying any released file: the released payload plugin
(`versions/…/app/plugins/blender.npr-scene/0.4.0`) was copied to a temporary source, **only** the
`DEFAULT_BLENDER` constant was redirected to a nonexistent path
(`<nonexistent-blender>\blender.exe`), and that copy was installed through the shipped
`POST /api/plugins/deploy` into a throw-away data dir served by a second Studio on port 18721.
`LS5_BLENDER` was exported to the real Blender path on purpose, to exercise the documented
environment override.

- Released/installed `adapter.py` sha256 `38c6e9ab…` before and after; installed plugin tree
  unchanged; patched copy sha256 `659a0014c493a8633004b03b6f4e3c8e02bc75dd33d95a927389db542302f510`.
- `POST /api/plugins/run` → HTTP 200, body
  `{"ok":true,"plugin":"blender.npr-scene","result":{"ok":false,"failure":"not_configured","error":"Blender not found (set LS5_BLENDER)","elapsed_s":0.087}}`.
- **No silent success / no partial output**: `out_dir` was never created, no MP4/partial file,
  wire time 0.092 s; `fail_closed=true`, `actionable_error=true`.
- The second Studio was stopped; nothing left listening.

## 6. Settings API negative checks (no silent acceptance) — PASS

| attempt | result |
| --- | --- |
| configure `blender.npr-scene` with `engine_path` (not a shipped setting) | HTTP 422 `unknown settings: ['engine_path']` |
| configure `blender.npr-scene` with `engine: "eevee"` (outside manifest enum) | HTTP 422 `setting engine must be one of ['workbench']` |
| stored settings after both refusals | unchanged `{engine: workbench, resolution: 540x960, samples: 8}` |

## 7. Evidence index

Mirrored bundle (safe to move, 49 files, 2.18 MB, checksummed):
`<internal-docs>\bundled-accept-213\`

| evidence | path |
| --- | --- |
| consolidated install/Studio/plugin-file hashes | `…\bundled-accept-213\install-studio-evidence.json` |
| render evidence (all runs, ffprobe facts, decode, timings) | `…\bundled-accept-213\render-evidence.json` |
| fail-closed evidence + patched copy | `…\bundled-accept-213\noblender\noblender-evidence.json`, `…\noblender\patched-adapter.py` |
| npr settings/FFmpeg-PATH observation | `…\bundled-accept-213\npr-settings-observation\…` |
| requests / replies / ffprobe JSON | `…\bundled-accept-213\renders\` |
| MP4 outputs (npr ×2, blender ×2) | `…\bundled-accept-213\renders\*.shot-1.mp4` |
| Blender 96-frame hash lists + sample frames | `…\bundled-accept-213\renders\blender-run*-frames-sha256.json`, `frame-0001.png`, `frame-0096.png` |
| UI screenshots | `…\bundled-accept-213\ui-plugin-centre*.png` |
| logs (acceptance runs, captures, final verify/status) | `…\bundled-accept-213\logs\` |
| acceptance scripts (stdlib-only, bundled runtime) | `…\bundled-accept-213\accept_bundled_plugins.py`, `noblender_failclosed.py`, `capture_install_evidence.py`, `npr_settings_observation.py`, `ui_screenshot.py` |
| per-file checksums of the mirror | `…\bundled-accept-213\SHA256SUMS.txt` |

Full raw evidence (not truncated; includes both complete 96-frame PNG sets, ≈100 MB):
`<local-workspace>\release-accept-213\evidence\` — install root `…\release-accept-213\install` (264 MB)
and extracted package `…\release-accept-213\package` were kept in place for inspection.

Reproduce:

```powershell
# install (already done)
& '<package>\Install.cmd' '<local-workspace>\release-accept-213\install'
# Studio
$env:LS5_NO_BROWSER='1'; $env:LS5_DATA_DIR='<local-workspace>\release-accept-213\install\data'
& '<local-workspace>\release-accept-213\install\Start.cmd' --port 18720
# renders (npr ×2 + blender ×2) and fail-closed
& '<root>\runtime\python\python.exe' -Es -X utf8 -B '<evidence>\accept_bundled_plugins.py' --base-url http://127.0.0.1:18720 --install-root '<root>' --evidence '<evidence>' --blender-repeat
& '<root>\runtime\python\python.exe' -Es -X utf8 -B '<evidence>\noblender_failclosed.py' --install-root '<root>' --evidence '<evidence>'
```

## 8. Residuals and observations (not blockers for the two bundled plugins)

1. **Engine-path override does not reach adapters through the shipped host (most important).**
   `blender.npr-scene/README.md` and documentation say to set `LS5_BLENDER`. The shipped
   `production/plugin_host.py` builds the adapter child environment from
   `ENV_ALLOWLIST = (PATH, SYSTEMROOT, TEMP, TMP, PYTHONIOENCODING, PYTHONUTF8)`, so
   `LS5_BLENDER`, `BLENDER`, `LS5_RUNTIME_DIR`, `LS5_ROOT` and `LS5_FFMPEG*` are stripped.
   Verified empirically in the fail-closed test: with `LS5_BLENDER` exported to the real engine and
   the standard-path constant redirected, the adapter still reported “Blender not found”. Effective
   engine resolution is therefore the hard-coded standard install path and THEN `PATH` (the adapter
   checks `shutil.which("blender")`). A user whose Blender lives elsewhere cannot point the shipped
   plugin at it through the shipped API; acceptance passed here because Blender 5.3 is at the standard
   path. No `engine_path` manifest setting is shipped either (the UI i18n key exists, the manifest
   schema does not, and the API correctly refuses it as unknown — §6).
2. **FFmpeg resolution has the same shape.** Adapters prefer `LS5_FFMPEG`/`LS5_RUNTIME_DIR`/`LS5_ROOT`,
   but the host strips them; the installed launcher `bin/clapperboard.py start` prepends
   `<root>\runtime\ffmpeg\bin` to `PATH`, which is what makes renders work. Verified: a direct
   `plugin_registry.run` from a plain process without that `PATH` fails closed with
   `protocol_error: ffmpeg unavailable`; with the launcher `PATH` the same request succeeds.
   Supported usage is via `Start.cmd`/Studio, not a bare registry import.
3. **`npr.illustration` settings are store-only.** The manifest exposes `settings.fps`/`settings.shots`,
   but the adapter reads fps/shots from the stage request. Verified: stored `fps=30`, request without
   fps → reply `fps=24` (settings restored to `{}` afterwards). The request is the authoritative
   contract for this adapter.
4. **Adapter-classified failure returns HTTP 200 on `/api/plugins/run`.** The failure is explicit in the
   body (`result.ok=false`, `failure`, `error`), never a silent success, but an HTTP client must inspect
   `result.ok`. `production/auto_producer.py` does (`reply.get("ok") is False` → fall back to the core
   stage), so the production pipeline is not misled; generic API consumers could be.
5. **Launcher origin from append-only log.** Two Studios launched from the same install root wrote
   `logs\studio.json` from the earlier origin line (the second instance bound 18721 while the launcher
   recorded 18720). Normal single-instance use is unaffected; multi-instance or port-change restarts can
   misreport origin. Encountered only in this acceptance harness.
6. **Color metadata.** Blender MP4 carries `bt709` primaries + `tv` range with transfer tagged sRGB
   (`iec61966-2-1`) and no explicit `color_space`; npr MP4 carries no color tags at all. Both decode
   without errors; no claim is made beyond measured ffprobe output.
7. **Determinism scope.** npr and Blender runs are byte-identical on this machine/session (same runtime,
   FFmpeg, Blender 5.3.0); cross-machine byte reproducibility is not claimed. Blender renders are CPU
   Workbench (96 frames 540×960 ≈ 5.3–5.4 s render + encode).
8. **Data/ownership.** Everything ran under `<local-workspace>\release-accept-213` with the installer's default
   data dir inside that root. No write to `<data-dir>`, `%LOCALAPPDATA%\Clapperboard`, formal plugin
   installs, the release build, or the published repository. The only mutation inside the installed plugin
   dir was Blender's own `__pycache__` bytecode (documented above, preserved then removed); the program
   tree verified 2,098/2,098 at the end.
