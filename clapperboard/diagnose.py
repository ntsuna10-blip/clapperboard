"""Read-only diagnostics: render/GPU advice plus the install self-check (`clapperboard doctor`).

Never modifies a render: no writes under runs/, no process signals, read-only opens only.
Every probe degrades to {"available": false, "reason": ...} instead of raising.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
from importlib.util import find_spec
from pathlib import Path

from clapperboard import __version__, git_commit, headless, tool_paths


def _project_root() -> Path:
    package_root = Path(__file__).resolve().parent.parent
    for candidate in (package_root, Path.cwd()):
        if (candidate / "config" / "tools.json").is_file() or (candidate / "knowledge" / "INDEX.md").is_file():
            return candidate
    return package_root


ROOT = _project_root()
TOOLS = ROOT / "config" / "tools.json"
FFMPEG_DIR = ROOT / tool_paths.FFMPEG_BIN_RELATIVE
RUNS = ROOT / "runs"
KNOWLEDGE_INDEX = ROOT / "knowledge" / "INDEX.md"
FFMPEG_DIR_ENV = tool_paths.FFMPEG_DIR_ENV
ENDPOINT_ENV = "CLAPPERBOARD_MODEL_ENDPOINT"
DOCTOR_REQUIRED = ("ffmpeg", "blender", "runs", "knowledge")


def _unavailable(reason: str, **extra) -> dict:
    return {"available": False, "reason": reason, **extra}


def _read_json(p: Path) -> dict:
    with open(p, "r", encoding="utf-8") as f:  # read-only
        return json.load(f)


# -- blender -------------------------------------------------------------------
def probe_blender(tools: Path = TOOLS) -> dict:
    try:
        exe = tool_paths.blender_path(tools, ROOT)
    except Exception as e:
        return _unavailable(f"cannot read blender path from {tools}: {e}")
    if not exe.is_file():
        return _unavailable(f"blender not found: {exe}", path=str(exe))
    t0 = time.perf_counter()
    try:
        r = subprocess.run([str(exe), "--background", "--factory-startup", "--version"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60, stdin=subprocess.DEVNULL,
                           **headless.options())
    except Exception as e:
        return _unavailable(f"launch failed: {e}", path=str(exe))
    secs = round(time.perf_counter() - t0, 2)
    line = next((l.strip() for l in r.stdout.splitlines() if l.strip().startswith("Blender")), None)
    if r.returncode != 0 or not line:
        return _unavailable(f"exit {r.returncode}, no version line", path=str(exe), launch_s=secs)
    return {"available": True, "path": str(exe), "version": line, "launch_s": secs}


# -- install doctor (read-only) --------------------------------------------------
def _version(exe: Path | str, *args: str) -> tuple[bool, str | None, str | None]:
    """Run a read-only version query; return (ok, first_stdout_line, error)."""
    try:
        r = subprocess.run([str(exe), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=15, stdin=subprocess.DEVNULL,
                           **headless.options())
    except Exception as e:
        return False, None, str(e)
    line = next((l.strip() for l in r.stdout.splitlines() if l.strip()), None)
    if r.returncode != 0 or not line:
        return False, None, f"exit {r.returncode}, no version line"
    return True, line, None


def _binary(directory: Path, name: str) -> Path:
    return directory / (f"{name}.exe" if sys.platform == "win32" else name)


def probe_ffmpeg(ffmpeg_dir: Path | None = None) -> dict:
    """Check ffmpeg/ffprobe under CLAPPERBOARD_FFMPEG_DIR or runtime/ffmpeg/bin."""
    raw = ffmpeg_dir or os.environ.get(FFMPEG_DIR_ENV) or FFMPEG_DIR
    d = Path(raw)
    out: dict = {"dir": str(d)}
    missing = []
    for name in ("ffmpeg", "ffprobe"):
        p = _binary(d, name)
        out[name] = str(p)
        if not p.is_file():
            missing.append(name)
    if missing:
        return _unavailable(f"missing {', '.join(missing)} in {d}", missing=missing, **out)
    for name in ("ffmpeg", "ffprobe"):
        ok, version, err = _version(out[name], "-version")
        out[f"{name}_version"] = version
        if not ok:
            return _unavailable(f"{name} did not start: {err}", missing=[name], **out)
    return {"available": True, **out}


def probe_git(git_exe: str | Path | None = None) -> dict:
    exe = git_exe or shutil.which("git")
    if not exe:
        return _unavailable("git not on PATH")
    p = Path(exe)
    if not p.is_file():
        return _unavailable(f"git not found: {p}", path=str(p))
    ok, version, err = _version(p, "--version")
    if not ok:
        return _unavailable(f"git did not start: {err}", path=str(p))
    return {"available": True, "path": str(p), "version": version}


def probe_runs(runs: Path | None = None) -> dict:
    """Writable check without creating the directory: a missing runs/ is fine if its parent is writable."""
    d = Path(runs or RUNS)
    out: dict = {"path": str(d)}
    if d.is_dir():
        if os.access(d, os.W_OK):
            return {"available": True, "exists": True, **out}
        return _unavailable(f"runs dir is not writable: {d}", exists=True, **out)
    parent = d.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if parent.is_dir() and os.access(parent, os.W_OK):
        return {"available": True, "exists": False, "note": "created on first render", **out}
    return _unavailable(f"runs dir missing and parent not writable: {d}", exists=False, **out)


def probe_knowledge(index: Path | None = None) -> dict:
    p = Path(index or KNOWLEDGE_INDEX)
    if p.is_file():
        return {"available": True, "path": str(p)}
    return _unavailable(f"knowledge index missing: {p}", path=str(p))


def probe_comfyui() -> dict:
    from clapperboard import visual

    files = {"main": visual.RUNTIME / "main.py", "python": visual.DEFAULT_PYTHON}
    missing = [str(path) for path in files.values() if not path.is_file()]
    return {"available": not missing, "runtime": str(visual.RUNTIME), "missing": missing,
            **{name: str(path) for name, path in files.items()}}


def _weight(path: Path, verify_hash: bool, expected_sha256=None, expected_size=None) -> dict:
    from clapperboard.produce import sha256

    out = {"path": str(path), "exists": False, "sha256": None, "expected_sha256": expected_sha256}
    try:
        if not path.is_file():
            return {**out, "available": False, "sha256_status": "missing"}
        out["exists"] = True
        size = path.stat().st_size
        actual = sha256(path) if verify_hash else None
    except OSError as exc:
        return _unavailable(str(exc), **out, sha256_status="unreadable")
    if not verify_hash:
        status = "not_checked"
    elif expected_sha256 is None:
        status = "computed_unpinned"
    else:
        status = "verified" if actual == expected_sha256 else "mismatch"
    return {**out, "size_bytes": size, "expected_size_bytes": expected_size,
            "available": size > 0 and expected_size in (None, size) and status != "mismatch",
            "sha256": actual, "sha256_status": status}


def probe_models(tools: Path = TOOLS, *, verify_hash: bool = False, hw: dict | None = None) -> dict:
    from clapperboard import ai_review, dependencies

    root = tool_paths.models_root(tools, ROOT)
    roots = dependencies.model_search_roots(root)
    measured = dependencies.hardware() if hw is None else hw
    basalt = ai_review.MODEL_RELATIVE_PATH.as_posix()
    legacy = {
        "basalt": ("director_llm", "basalt-qwen4-35b"),
        "krea2": ("keyframe_render", "krea2-turbo"),
        "flux_klein": ("image_edit", "flux2-klein-4b"),
        "wan_i2v": ("video_i2v", "wan2.2-5b"),
        "wan_first_last": ("video_flf", "wan2.2-14b-flf"),
    }
    cap_by_id = dependencies.capability_candidates()
    registry = {candidate["id"]: candidate for group in dependencies.CAPABILITIES.values() for candidate in group}
    resolved_by_key = {}
    weight_cache = {}
    profiles, weights = {}, {}

    def resolve_cached(cap: str, cid: str) -> dict:
        key = (cap, cid)
        if key not in resolved_by_key:
            resolved_by_key[key] = dependencies.resolve(
                cap, preferred=cid, hw=measured, _roots=roots, _check_sources=False,
            )
        return resolved_by_key[key]

    def cached_weight(path: Path, expected_sha256=None, expected_size=None) -> dict:
        key = (str(path), verify_hash, expected_sha256, expected_size)
        if key not in weight_cache:
            weight_cache[key] = _weight(path, verify_hash, expected_sha256, expected_size)
        return dict(weight_cache[key])

    targets = [
        (name, cap, cid) for name, (cap, cid) in legacy.items() if cid in registry
    ] + [
        (cid, cap_by_id[cid], cid) for cid in registry if cid not in legacy
    ]
    for name, cap, cid in targets:
        candidate = registry[cid]
        resolved = resolve_cached(cap, cid)
        slots = dependencies.candidate_slots(candidate)
        required = []
        missing = []
        hash_invalid = []
        for slot, alternatives in slots.items():
            if all(alt.get("optional") for alt in alternatives):
                continue
            if slot in resolved["files"]:
                path = Path(resolved["files"][slot])
                relative = resolved["model_names"][slot]
                artifact = resolved["model_artifacts"].get(slot, {})
                source = artifact.get("source", "local")
                if source == "local_variant":
                    matched = next(
                        (
                            alt for alt in alternatives
                            if alt["path"] == relative and alt.get("local_only")
                            and alt.get("size", artifact.get("size")) == artifact.get("size")
                        ),
                        alternatives[-1],
                    )
                    expected_sha256 = None
                    expected_size = matched.get("size")
                else:
                    matched = next(
                        (alt for alt in alternatives if alt["path"] == relative and not alt.get("local_only")),
                        alternatives[0],
                    )
                    expected_sha256 = (
                        ai_review.DEFAULT_MODEL_SHA256 if relative == basalt
                        else artifact.get("expected_sha256") or matched.get("sha256")
                    )
                    expected_size = matched.get("size")
                entry = {**cached_weight(path, expected_sha256, expected_size), "source": source}
                if "license_status" in artifact:
                    entry["license_status"] = artifact["license_status"]
                if not entry["available"]:
                    hash_invalid.append(relative)
            else:
                option = alternatives[0]
                relative = resolved["missing"].get(slot, option["path"])
                slot_roots = [Path(option["root"])] if "root" in option else roots
                expected_sha256 = ai_review.DEFAULT_MODEL_SHA256 if relative == basalt else option.get("sha256")
                entry = cached_weight(slot_roots[0] / relative, expected_sha256, option.get("size"))

            existing = weights.get(relative)
            if (
                existing is None
                or (not existing["available"] and entry["available"])
                or (
                    existing["available"] == entry["available"]
                    and existing.get("expected_sha256") is None
                    and entry.get("expected_sha256") is not None
                )
            ):
                weights[relative] = entry
            required.append(relative)
            if not entry["available"]:
                missing.append(relative)
        blockers = list(resolved["blockers"])
        if hash_invalid:
            blockers.append(dependencies.with_setup_hint({"code": "weight_hash_mismatch", "weights": hash_invalid}))
        available = bool(resolved["ready"]) and not missing
        profiles[name] = {
            "available": available,
            "status": "READY" if available else "BLOCKED",
            "capability": cap,
            "candidate": cid,
            "weights": required,
            "missing_or_invalid": missing,
            "blockers": blockers,
            "next_steps": list(dict.fromkeys(
                [item["next_step"] for item in blockers]
                + ([dependencies.setup_hint({"code": "model_missing"})] if missing else [])
            )),
            "model_artifacts": resolved["model_artifacts"],
        }

    capabilities = {}
    for cap in dependencies.CAPABILITIES:
        row = dependencies.resolve(cap, hw=measured, _roots=roots, _check_sources=False)
        prof = profiles[row["id"]]
        cap_ready = bool(row["ready"]) and not prof["missing_or_invalid"]
        capabilities[cap] = {
            "id": row["id"],
            "status": "READY" if cap_ready else "BLOCKED",
            "ready": cap_ready,
            "missing": row["missing"],
            "blockers": prof["blockers"] if not cap_ready else list(row["blockers"]),
            "next_steps": prof["next_steps"],
            "model_artifacts": row["model_artifacts"],
            "setup_downloads": dependencies.setup_downloads(row),
        }

    return {
        "available": root.is_dir(),
        "root": str(root),
        "basalt_weight": weights[basalt]["path"],
        "profiles": profiles,
        "capabilities": capabilities,
        "weights": weights,
    }


def probe_observed(*, verify_weights=False) -> dict:
    from clapperboard import dependencies, observed_worker, visual

    python, model_root = dependencies.observed_runtime(visual.RUNTIME)
    missing = [] if python.is_file() else [str(python)]
    models = {}
    for name in observed_worker.PINS:
        path = model_root / name
        try:
            observed_worker.model_dir(model_root, name, verify_weights=verify_weights)
        except (OSError, TypeError, ValueError, KeyError) as exc:
            models[name] = _unavailable(str(exc), path=str(path))
        else:
            models[name] = {"available": True, "path": str(path)}
    return {"available": not missing and all(model["available"] for model in models.values()),
            "python": str(python), "models": models, "missing": missing,
            "weights_hashed": verify_weights}


def probe_sound(*, verify_weights=False) -> dict:
    from clapperboard import ace_step

    root = ace_step.RUNTIME.resolve()
    checkpoint = ace_step.checkpoint_root()
    missing = [str(root / name) for name in ace_step.RUNTIME_FILES if not (root / name).is_file()]
    weights = {name: _weight(checkpoint / name, verify_weights, checksum)
               for name, checksum in ace_step.WEIGHTS.items()}
    return {"available": not missing and all(weight["available"] for weight in weights.values()),
            "runtime": str(root), "checkpoint_root": str(checkpoint), "missing": missing, "weights": weights}


def probe_image_analysis() -> dict:
    missing = [name for name in ("numpy", "PIL") if find_spec(name) is None]
    return {"available": not missing, "missing": missing}


def doctor_repairs(checks: dict) -> list[str]:
    hints = []
    if not checks["ffmpeg"]["available"]:
        hints.append("在 Studio 首次引導按「下載 FFmpeg」重試，或執行 clapperboard ffmpeg install；"
                     "同時確認安裝程式安裝時曾勾選 FFmpeg 任務；"
                     "若要沿用既有 FFmpeg，將 ffmpeg.exe 與 ffprobe.exe 放在同一 bin 目錄後執行 "
                     "$env:CLAPPERBOARD_FFMPEG_DIR = 'C:/Tools/ffmpeg/bin'; clapperboard doctor")
    if not checks["blender"]["available"]:
        hints.append("在 Studio 首次引導按「安裝 Blender」（winget，需同意）或到 blender.org 下載；"
                     "亦可指定既有安裝：$env:CLAPPERBOARD_BLENDER = 'C:/Tools/Blender/blender.exe'; clapperboard doctor")
    if not checks["git"]["available"]:
        hints.append("Git 只影響知識索引的歷史 commit 驗證；沒有 Git 時以檔案雜湊驗證，不是必要元件。")
    if not checks["runs"]["available"]:
        hints.append("將 Git checkout 放在目前使用者可寫的位置，再執行 clapperboard doctor。")
    if not checks["knowledge"]["available"]:
        hints.append("確認 Git checkout 包含 knowledge/INDEX.md，再執行 clapperboard doctor。")
    if not checks["comfyui"]["available"]:
        hints.append("如需本機生圖，已安裝 ComfyUI 時執行 clapperboard comfyui locate --save 自動尋找並寫入設定；"
                     "否則依 checks.comfyui.missing 補齊 ComfyUI 與其 Python 環境，再執行 clapperboard doctor。")
    models = checks["models"]
    if not models["available"] or any(group.get("missing_or_invalid") for group in models.get("profiles", {}).values()):
        hints.append("如需本機模型，將已授權的權重按 checks.models.weights 的相對路徑放入模型根目錄，再執行 "
                     "$env:CLAPPERBOARD_MODELS = 'C:/Models'; clapperboard doctor --verify-weights")
    if not checks["observed"]["available"]:
        hints.append("如需 SAM2／GroundingDINO，依 checks.observed 補齊獨立 Python 與已授權的模型，"
                     "再執行 clapperboard doctor --verify-weights。")
    if not checks["sound"]["available"]:
        hints.append("如需 ACE-Step 配樂，依 checks.sound 補齊獨立執行環境與已授權的權重，"
                     "再執行 clapperboard doctor --verify-weights。")
    if not checks["image_analysis"]["available"]:
        hints.append("如需遮罩比對或可見性量測，在拍板的 Python 環境安裝選配套件 "
                     "python -m pip install -e '.[analysis]'。")
    endpoint = checks["model_endpoint"]
    if not endpoint["available"] and endpoint.get("provider") == "local-qwen4-strata":
        hints.append("補齊 Strata 的已驗證執行環境與設定，再執行 clapperboard doctor。")
    elif not endpoint["available"]:
        hints.append("如需本機模型端點，先執行 clapperboard ai-review preflight --verify-model-hash。"
                     "READY 後在 serve_cwd 執行 serve_command，再執行 clapperboard doctor。")
    return hints


def probe_model_endpoint(endpoint: str | None = None, timeout_s: float = 2.0, *,
                         model_path: Path | None = None) -> dict:
    """TCP reachability only; unreachable stays advisory, never a doctor failure."""
    raw = endpoint or os.environ.get(ENDPOINT_ENV) or "http://127.0.0.1:8089"
    parsed = urllib.parse.urlsplit(raw)
    out: dict = {"endpoint": raw}
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return _unavailable(f"invalid endpoint URL: {raw}", reachable=False, **out)
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((parsed.hostname, port), timeout=timeout_s):
            pass
    except (OSError, ValueError) as e:
        if parsed.scheme == "http" and parsed.netloc == "127.0.0.1:8089":
            from clapperboard import ai_review

            kwargs = {"model_path": model_path} if model_path is not None else {}
            startup = ai_review.preflight(basalt_dir=ROOT / "runtime" / "basalt-640211b", **kwargs)
            out["basalt_preflight"] = {"status": startup["status"], "blockers": startup["blockers"]}
            if startup["status"] == "READY":
                out["serve_cwd"] = startup["serve_cwd"]
                out["serve_command"] = startup["serve_command"]
        return _unavailable(f"unreachable: {e}", reachable=False, **out)
    return {"available": True, "reachable": True, **out}


# -- render (read-only) ----------------------------------------------------------
def probe_render(run: Path | None = None) -> dict:
    from clapperboard.work import run_status
    from clapperboard.produce import ProduceError

    if run is None:
        return _unavailable("請用 --run 指定要診斷的 run 目錄")
    try:
        status = run_status(run)
    except (OSError, TypeError, ValueError, KeyError, ProduceError) as exc:
        out = _unavailable(str(exc), run=str(run), status_state="UNKNOWN")
        launch = run / "render.launch.json"
        if launch.is_file():
            try:
                float(_read_json(launch)["started_epoch"])
            except (OSError, ValueError, KeyError, TypeError) as error:
                out.update(pid_reason=f"render.launch.json unreadable: {error}",
                           frames_done={"frames": sum(p.is_file() for p in (run / "frames").glob("*.png"))})
        return out
    progress = status["progress"]
    details = dict(status.get("diagnostics", {}))
    if "integrity_errors" in status:
        details["integrity_errors"] = status["integrity_errors"]
    if "frames" in progress:
        details["frames_done"] = {**details.get("frames_done", {}), "frames": progress["frames"][0]}
    return {"available": True, "run": status["run"], "renderer": status["renderer"],
            "status_state": status["state"], "status_progress": progress, "first_error": status["first_error"],
            "last_stage": status.get("log_stage") or status["last_stage"], "last_line": status.get("last_line"),
            "pid": status.get("launch_pid"), "pid_alive": bool(status["pid"]), **details}


# -- display / session -------------------------------------------------------------
def probe_display() -> dict:
    out: dict = {"session_name": os.environ.get("SESSIONNAME")}
    try:
        k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
        sid = ctypes.c_ulong()
        ok = k32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid))
        out["session_id"] = sid.value if ok else None
        out["console_session_id"] = k32.WTSGetActiveConsoleSessionId()
        out["remote"] = bool(u32.GetSystemMetrics(0x1000))  # SM_REMOTESESSION
        desk = u32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS; fails if desktop locked/absent
        out["input_desktop_reachable"] = bool(desk)
        if desk:
            u32.CloseDesktop(desk)
        out["interactive"] = bool(ok and sid.value != 0 and desk)
        out["ui_visual_probe_possible"] = out["interactive"]
        out["available"] = True
    except Exception as e:
        out.update(_unavailable(f"Win32 session query failed: {e}"))
    return out


def probe_gpu() -> dict:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return _unavailable("nvidia-smi not on PATH")
    q = "name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,clocks.sm,clocks.max.sm"
    try:
        r = subprocess.run([exe, f"--query-gpu={q}", "--format=csv,noheader,nounits"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=20, **headless.options())
        vals = [v.strip() for v in r.stdout.strip().splitlines()[0].split(",")]
        g = dict(zip(q.split(","), vals))
        r2 = subprocess.run([exe, "--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, **headless.options())
        apps = [l.strip() for l in r2.stdout.splitlines() if l.strip()]
        g["gpu_clients"] = len(apps)  # WDDM lists every desktop app using the GPU, not only compute
        g["gpu_clients_non_blender"] = sorted({Path(x.split(",")[1].strip()).name for x in apps
                                               if "blender" not in x.lower()})
        samples = []  # one reading is an instant; Cycles alternates with Blender load between plates
        for _ in range(10):
            time.sleep(0.5)
            r3 = subprocess.run([exe, "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, **headless.options())
            samples.append(int(r3.stdout.split()[0]))
        g["util_samples_5s"] = samples
        g["util_mean_5s"] = round(sum(samples) / len(samples), 1)
        g["available"] = True
        return g
    except Exception as e:
        return _unavailable(f"nvidia-smi query failed: {e}")


# -- advice ----------------------------------------------------------------------
def _num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def advise(b: dict, r: dict, d: dict, g: dict) -> list[dict]:
    a = []
    if not b.get("available"):
        a.append({"action": "Fix config/tools.json 'blender' path before any render/pilot.", "reason": b["reason"]})
    elif (b.get("launch_s") or 0) > 15:
        a.append({"action": "Check antivirus/disk for Blender start-up; measure launch overhead for this renderer.",
                  "reason": f"headless --version took {b['launch_s']} s"})
    if not r.get("available"):
        a.append({"action": "指定有製片收據的 run 目錄以查看渲染狀態。", "reason": r["reason"]})
    else:
        if r.get("pid_alive") is False and r.get("status_state") == "STOPPED":
            a.append({"action": "Render process is not running; resume with `render` (it continues where it stopped).",
                      "reason": f"launch pid {r.get('pid')} not alive with matching creation time"})
    util = _num(g.get("util_mean_5s"))
    if g.get("available") and util is not None and r.get("pid_alive") is True:
        sm, smax = _num(g.get("clocks.sm")), _num(g.get("clocks.max.sm"))
        others = g.get("gpu_clients_non_blender", [])
        busy = sum(1 for x in g.get("util_samples_5s", []) if x >= 50)
        if util >= 85 or busy >= 8:
            a.append({"action": "GPU is saturated: the render is already near hardware limit; only fewer samples or "
                                "denoise/resolution trades will speed it, at the cost of desktop responsiveness.",
                      "reason": f"GPU util {util:.0f}%"})
        else:
            a.append({"action": "Inspect renderer logs and CPU / I/O activity before changing GPU settings.",
                      "reason": f"GPU util mean {util:.0f}% over 5 s ({busy}/10 samples >=50%)"})
        if sm and smax and sm < 0.7 * smax:
            a.append({"action": "Check power plan / thermals: SM clock is well below its maximum.",
                      "reason": f"SM {sm:.0f} MHz vs max {smax:.0f} MHz, temp {g.get('temperature.gpu')} C"})
        if others:
            a.append({"action": "Other GPU compute users share the card; decide good-citizen vs throughput explicitly.",
                      "reason": f"{len(others)} non-Blender GPU clients incl. {', '.join(others[:5])}"})
    if not d.get("ui_visual_probe_possible"):
        a.append({"action": "Run any UI-visual probe from the artist's interactive desktop session, not this shell.",
                  "reason": f"session_id={d.get('session_id')}, input desktop reachable={d.get('input_desktop_reachable')}"})
    return a


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="clapperboard diagnose")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--run", type=Path)
    ap.add_argument("--tools", type=Path, default=TOOLS)
    a = ap.parse_args(argv or [])
    res: dict = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    for key, fn in (("blender", lambda: probe_blender(a.tools)), ("render", lambda: probe_render(a.run)),
                    ("display", probe_display), ("gpu", probe_gpu)):
        try:
            res[key] = fn()
        except Exception as e:  # last-resort guard: never a traceback
            res[key] = _unavailable(f"{type(e).__name__}: {e}")
    res["advice"] = advise(res["blender"], res["render"], res["display"], res["gpu"])
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        for k in ("blender", "render", "display", "gpu"):
            print(f"[{k}] {json.dumps(res[k], ensure_ascii=False)}")
        for x in res["advice"]:
            print(f"- {x['action']}  ({x['reason']})")
    return 0


def _doctor_summary(res: dict) -> str:
    identity = f"v{res['version']}@{res['git_commit']}"
    head = (f"doctor: OK {identity}" if res["ok"] else
            f"doctor: FAIL {identity} — 缺少必要元件: {', '.join(res['missing'])}")
    endpoint = res["checks"]["model_endpoint"]
    tail = (f"；模型端點 {endpoint.get('endpoint')} 可達"
            if endpoint.get("available") else
            f"；模型端點 {endpoint.get('endpoint')} 不可達（可選，不算失敗）")
    return head + tail


def doctor(argv: list[str] | None = None) -> int:
    """Read-only install self-check. Required components missing => exit 1."""
    ap = argparse.ArgumentParser(
        prog="clapperboard doctor",
        description="唯讀檢查必要工具、ComfyUI、本機模型權重與 Basalt 端點。",
        epilog="輸出 JSON 和一行摘要。缺必要元件時退出 1。端點離線時可查 model_endpoint 內的 Basalt 啟動資訊。",
    )
    ap.add_argument("--tools", type=Path, default=TOOLS)
    ap.add_argument("--ffmpeg-dir", type=Path, default=None,
                    help=f"FFmpeg 執行檔目錄（預設取 {FFMPEG_DIR_ENV} 或 runtime/ffmpeg/bin）")
    ap.add_argument("--runs", type=Path, default=None, help="檢查可寫性的 runs 目錄")
    ap.add_argument("--knowledge", type=Path, default=None, help="知識索引檔路徑")
    ap.add_argument("--endpoint", default=None, help=f"模型端點（可用 {ENDPOINT_ENV} 設定，端點可選）")
    ap.add_argument("--timeout", type=float, default=2.0, help="端點請求逾時秒數（預設 %(default)s）")
    ap.add_argument("--verify-weights", action="store_true",
                    help="讀取完整權重以計算 SHA-256（可能耗時數分鐘）")
    a = ap.parse_args(argv or [])
    checks: dict = {}

    def model_endpoint():
        from clapperboard import strata_runtime

        if not (a.endpoint or os.environ.get(ENDPOINT_ENV)) and (
            strata_runtime.selected_provider(tools=a.tools) == strata_runtime.NAME
        ):
            missing = strata_runtime.missing_paths()
            return {"provider": strata_runtime.NAME, "model": strata_runtime.MODEL,
                    "available": not missing, "endpoint": "Strata (managed loopback)",
                    "startup": "on_demand_shared_gpu_queue", "missing": missing}
        model = checks["models"].get("basalt_weight")
        return probe_model_endpoint(a.endpoint, a.timeout, model_path=Path(model) if model else None)

    probes = (
        ("ffmpeg", lambda: probe_ffmpeg(a.ffmpeg_dir)),
        ("blender", lambda: probe_blender(a.tools)),
        ("git", probe_git),
        ("runs", lambda: probe_runs(a.runs)),
        ("knowledge", lambda: probe_knowledge(a.knowledge)),
        ("comfyui", probe_comfyui),
        ("models", lambda: probe_models(a.tools, verify_hash=a.verify_weights)),
        ("model_endpoint", model_endpoint),
        ("observed", lambda: probe_observed(verify_weights=a.verify_weights)),
        ("sound", lambda: probe_sound(verify_weights=a.verify_weights)),
        ("image_analysis", probe_image_analysis),
    )
    for key, fn in probes:
        try:
            checks[key] = fn()
        except Exception as e:  # last-resort guard: never a traceback
            checks[key] = _unavailable(f"{type(e).__name__}: {e}")
    missing = [k for k in DOCTOR_REQUIRED if checks[k].get("available") is not True]
    res = {"schema": "clapperboard-doctor/1", "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "version": __version__, "git_commit": git_commit(ROOT) or "unknown",
           "ok": not missing, "required": list(DOCTOR_REQUIRED), "missing": missing, "checks": checks,
           "repairs": doctor_repairs(checks)}
    print(json.dumps(res, ensure_ascii=False))
    print(_doctor_summary(res))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
