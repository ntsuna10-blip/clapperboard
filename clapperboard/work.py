"""Run a work's own production CLI under Clapperboard: pilot (foreground), render (detached, resumable), status.

The work keeps its own stages and resume rules; Clapperboard supplies tool paths, asset reuse,
the review reel and receipt (via produce), a detached launch that survives the caller, and progress.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import nullcontext
from fractions import Fraction
from pathlib import Path
from uuid import uuid4

from clapperboard import frame_render, integrity, headless, plugins, storyboard_renderer
from clapperboard.produce import FFMPEG, ROOT, ProduceError, Run, check_existing_delivery, digest, sha256, write_json

SPEC_SCHEMA = "clapperboard-production-spec/1"


def manifest_path(work: str) -> Path:
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", work):
        raise ProduceError(f"Invalid work name: {work}")
    tracked = ROOT / "works" / work.replace("-", "_") / "work.json"
    local = local_manifest(work)
    return local if not tracked.exists() and local.is_file() else tracked


def local_manifest(work: str) -> Path:
    return ROOT / "runs" / "works" / work / "source" / "work.json"



def new(work: str, premise: str, duration: str, size: str, fps: int, *, provider=None, local=False, title=None) -> dict:
    from clapperboard import director_providers

    path = manifest_path(work)
    if local:
        if path.exists():
            raise ProduceError(f"Work already exists: {path}")
        path = local_manifest(work)
    match = re.fullmatch(r"([0-9]+)x([0-9]+)", size)
    if not match:
        raise ProduceError("--size 必須使用 WIDTHxHEIGHT 格式")
    width, height = map(int, match.groups())
    if min(width, height) <= 0 or width % 2 or height % 2:
        raise ProduceError("yuv420p 畫幅的寬與高必須為正偶數")
    if not premise.strip() or fps <= 0:
        raise ProduceError("請提供一句話題材與正整數 fps")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", duration):
        raise ProduceError("--duration 必須是十進位秒數")
    frames = Fraction(duration) * fps
    if frames <= 0 or frames.denominator != 1:
        raise ProduceError("片長乘以 fps 必須得到正整數幀數")

    spec = {
        "schema": SPEC_SCHEMA, "operation_id": str(uuid4()),
        "title": title or work.replace("-", " "), "work_id": work, "revision": "draft",
        "premise": premise.strip(), "sources": [],
        "locked": {
            "frames": int(frames), "fps": fps, "width": width, "height": height,
            "video_codec": "h264", "pixel_format": "yuv420p",
            "audio_codec": "aac", "audio_rate": 48000, "audio_channels": 2,
            "cover": {"width": 1600, "height": 1200, "format": "jpeg"},
        },
        "production": {"entry": "production.py"},
        "director": director_providers.initial(provider),
    }
    storyboard = path.with_name("storyboard.json")
    try:
        path.parent.mkdir(parents=True)
    except FileExistsError as exc:
        raise ProduceError(f"作品目錄已存在：{path.parent}") from exc
    try:
        write_json(path, spec)
        write_json(storyboard, {"shots": []})
    except OSError:
        for file in (path, storyboard, path.with_suffix(".json.tmp"), storyboard.with_suffix(".json.tmp")):
            file.unlink(missing_ok=True)
        path.parent.rmdir()
        raise
    return {"work": work, "manifest": str(path), "storyboard": str(storyboard),
            "director": director_providers.public_selection(spec["director"]),
            "director_choices": director_providers.available_names()}


def manifest(work: str) -> dict:
    path = manifest_path(work)
    if not path.is_file():
        raise ProduceError(f"作品尚未登錄：{work}（需要 {path}）")
    spec = json.loads(path.read_text(encoding="utf-8"))
    if spec.get("schema") != SPEC_SCHEMA:
        raise ProduceError(f"Unsupported production spec: {path}")
    return spec


def spec_ref(work: str, spec: dict) -> dict:
    for source in spec["sources"]:
        if source["role"] == "production_spec":
            path = Path(source["path"])
            if (sha256(path) != source["sha256"]
                    or json.loads(path.read_text(encoding="utf-8"))["locked"] != spec["locked"]):
                raise ProduceError(f"Registered production spec differs from pinned source: {path}")
            return {k: source[k] for k in ("path", "sha256")}
    path = manifest_path(work)
    return {"path": str(path), "sha256": sha256(path)}


def tools(work: str) -> dict:
    spec = manifest(work)
    required = list(spec["production"].get("tools", []))
    if renderer_name(spec) == plugins.STORYBOARD and "blender" not in required:
        required.append("blender")
    return configured_tools(required)


def configured_tools(required):
    t = {"python": sys.executable}
    if not required:
        return t
    from clapperboard.tool_paths import blender_path, settings

    config = ROOT / "config" / "tools.json"
    configured = settings(config, ROOT)
    for name in required:
        value = blender_path(config, ROOT) if name == "blender" else configured[name]
        if name in ("python", "blender", "browser", "three"):
            path = ROOT / Path(value)
            if not path.exists():
                raise ProduceError(f"找不到工具 {name}：{path}（請核對 config/tools.json）")
            value = str(path)
        t[name] = value
    return t


def run_dir(work: str, take: str) -> Path:
    production = manifest(work)["production"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", take):
        raise ProduceError(f"Invalid take name: {take}")
    if production.get("legacy_flat_runs"):
        return ROOT / "runs" / f"{work}-{take}"
    return ROOT / "runs" / "works" / work / take / "render"


def output_dir(spec: dict, run: Path, job: dict, name: str) -> Path:
    if spec["production"].get("legacy_flat_runs"):
        return ROOT / "runs" / job["job_id"]
    return run.parent / name


def entry(work: str, run: Path, action: str, t: dict) -> tuple[list[str], Path]:
    production = manifest(work)["production"]
    src = manifest_path(work).parent
    script = src / production["entry"]
    if not script.is_file() or script.resolve().parent != src.resolve():
        raise ProduceError(f"找不到作品的製片入口：{script}")
    if production.get("render_adapter") == "frame_render" and action == "render":
        cmd = [t["python"], "-B", str(ROOT / "clapperboard" / "frame_render.py"),
               "--run", str(run), "--source", str(src)]
    else:
        cmd = [t["python"], "-B", str(script), "--run", str(run), action]
    if action in ("pilot", "render"):
        for key in production.get("tools", []):
            if key != "python":
                cmd.extend((f"--{key}", str(t[key])))
    return cmd, src


def renderer_name(spec: dict) -> str:
    name = spec["production"].get("renderer", plugins.BUILTIN)
    if not isinstance(name, str) or not name.strip():
        raise ProduceError("production.renderer must be a nonempty name")
    return name


def renderer_config(run: Path, spec: dict) -> dict:
    """Read pinned provenance without importing any plugin during review/delivery."""
    primary = run / "render_config.json"
    sidecar = run / "render_config.renderer.json"
    config = json.loads(primary.read_bytes()) if primary.is_file() else {}
    plugin = config.get("plugins")
    if renderer_name(spec) != plugins.BUILTIN:
        if (sidecar.exists() or not plugin or plugin["renderer"]["name"] != renderer_name(spec)
                or config.get("spec_sha256") not in (digest(render_spec(spec)), digest(spec))):
            raise ProduceError("Renderer or manifest changed; use a new take")
        return config
    if plugin:
        raise ProduceError("Renderer changed; use a new take")
    return json.loads(sidecar.read_bytes()) if sidecar.is_file() else {}


def render_spec(spec: dict) -> dict:
    # Switching the active director does not change the already-authored scene.
    return {key: value for key, value in spec.items() if key != "director"}


def director_record(spec: dict) -> dict:
    from clapperboard import director_providers

    return director_providers.provenance(spec)


def external_plan(run: Path, spec: dict, action: str, t: dict, *, work_path: Path,
                  fresh: bool = False, base_cache: Path | None = None, retained: dict | None = None,
                  frame_range=None, prop_constraints=None):
    name = renderer_name(spec)
    stable_spec = render_spec(spec)
    ep = plugins.entry_point(name)
    if name == plugins.STORYBOARD:
        identity = plugins.builtin_identity(Path(storyboard_renderer.__file__), name,
                                            "clapperboard.storyboard_renderer:plan")
        identity["options_sha256"] = digest(spec["production"].get("options", {}))
        previous = None if fresh else renderer_config(run, spec)
        pinned = previous["plugins"]["renderer"] if previous else None
        planner = storyboard_renderer.plan
        try:
            config = storyboard_renderer.configuration(
                stable_spec, work_path, t["blender"], identity,
                pinned=pinned)
            if retained is not None or (pinned and "retained" in pinned):
                if frame_range is not None:
                    raise ProduceError("A retained take uses per-shot source cuts; apply the frame patch to its source take")
                from clapperboard import retained_shots
                retained_shots.bind(config, pinned, retained)
                planner = retained_shots.plan
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise ProduceError(f"Invalid storyboard renderer inputs: {exc}") from exc
        if "director_provenance" in spec:
            config["director_authored"] = spec["director_provenance"]
        if prop_constraints:
            config["prop_constraints"] = prop_constraints
        output = renderer_work_dir(run)
        try:
            cache_only = storyboard_renderer.full_cache(action, output, config, base_cache, frame_range)
        except (OSError, ValueError) as exc:
            raise ProduceError(f"Invalid storyboard cache: {exc}") from exc
        if fresh:
            initialize_external(run, spec, config)
        elif previous != config:
            reset_external_review(run)
            write_json(run / "render_config.json", config)
        settings = t | {"work_dir": str(work_path), "ffmpeg": str(FFMPEG),
                        "config_sha256": sha256(run / "render_config.json")}
        if base_cache is not None:
            settings["base_cache"] = str(base_cache)
        if frame_range is not None:
            settings["frame_range"] = frame_range
        plan = plugins.plan(planner, stable_spec, output, action, settings)
        if cache_only:
            args = plan.cmd[plan.cmd.index("--"):]
            plan = plugins.Plan([sys.executable, "-B", str(Path(storyboard_renderer.__file__)),
                                 *args, "--cache-only"], plan.cwd, plan.env, plan.progress_spec)
        return config, plan
    planner, identity = plugins.load(ep)
    identity["options_sha256"] = digest(spec["production"].get("options", {}))
    config = {"plugins": {"renderer": identity}, "spec_sha256": digest(stable_spec)}
    if fresh:
        initialize_external(run, spec, config)
    elif renderer_config(run, spec) != config:
        raise ProduceError("Renderer distribution or module changed; use a new take")
    return config, plugins.plan(planner, stable_spec, renderer_work_dir(run), action, t)


def external_path(run: Path, relative: str) -> Path:
    path = run / relative
    resolved = path.resolve()
    if not resolved.is_relative_to(run.resolve()) or resolved != run.resolve() / relative:
        raise ProduceError(f"Renderer output escapes take: {path}")
    return path


def renderer_work_dir(run: Path) -> Path:
    return external_path(run, "renderer-work")


def external_frames(run: Path, count: int):
    output = renderer_work_dir(run)
    for n in range(count):
        yield external_path(output, f"frames/{n:04}.png")


def initialize_external(run: Path, spec: dict, config: dict) -> None:
    for name in ("pilot", "frames", "review", "delivery"):
        (renderer_work_dir(run) / name).mkdir(parents=True, exist_ok=True)
    (run / "review").mkdir()
    locked = spec["locked"]
    write_json(run / "timeline.json", {"count": locked["frames"], "fps": locked["fps"],
              "levels": [{"name": "film", "start": 0, "end": locked["frames"]}]})
    reset_external_review(run)
    write_json(run / "render_config.json", config)
    write_json(run / "run.json", {"work": spec["work_id"]})


def reset_external_review(run: Path) -> None:
    write_json(external_path(run, "review/visual_review.json"),
               {"reviewer": "", "status_by_level": {"film": "PENDING"}})


def storyboard_editable(work: str, take: str, run: Path, spec: dict) -> None:
    delivery = output_dir(spec, run, {"job_id": f"{work}-{take}-delivery"}, "delivery")
    if (delivery / "receipt.json").exists():
        raise ProduceError("Storyboard take already delivered; use a new take")
    if render_alive(run):
        raise ProduceError("Storyboard take is rendering")


def storyboard_cache(work: str, run: Path, source_take: str) -> Path:
    base = run_dir(work, source_take)
    if base == run or render_alive(base):
        raise ProduceError("Storyboard cache requires a different, inactive take")
    cache = external_path(renderer_work_dir(base), "cache")
    if not cache.is_dir():
        raise ProduceError(f"No storyboard frame cache in source take: {source_take}")
    return cache


def verify_storyboard(config: dict) -> dict:
    identity = config["plugins"]["renderer"]
    try:
        storyboard_renderer.verify_inputs(identity)
        if "retained" in identity:
            from clapperboard import retained_shots
            retained_shots.verify_inputs(identity)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise ProduceError(f"Storyboard render inputs no longer match: {exc}") from exc
    return config["plugins"]


def cycles_config(t: dict) -> dict:
    return {key: str(Path(t[key]).resolve()) if key in {"blender", "browser", "three"} else t[key]
            for key in ("blender", "browser", "three", "samples", "device")}


def cover_name(spec: dict) -> str:
    cover = spec["locked"]["cover"]
    return f"cover_{cover['width']}x{cover['height']}.jpg"


# -- asset reuse -------------------------------------------------------------
def reuse_assets(work: str, run: Path, assets_from: str | None) -> str | None:
    if manifest(work)["production"].get("asset_reuse") != "hdri-dem":
        if assets_from:
            raise ProduceError("這部作品未設定素材重用")
        return None
    if (run / "assets" / "provenance.json").exists():
        return None
    if assets_from:
        src = run_dir(work, assets_from) / "assets"
    else:
        production = manifest(work)["production"]
        candidates = ((ROOT / "runs").glob(f"{work}-*") if production.get("legacy_flat_runs")
                      else (run.parent.parent).glob("*/render"))
        cands = sorted((p / "assets" for p in candidates
                        if p != run and (p / "assets" / "provenance.json").exists()),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        src = cands[0] if cands else None
    if src is None:
        return None  # the work's own asset stage will fetch and record provenance
    frame_render.verify_hdri_dem(src)
    shutil.copytree(src, run / "assets", dirs_exist_ok=True)
    return str(src)


# -- pilot -------------------------------------------------------------------
def still_key(p: Path, order=()):
    kind, _, frame = p.stem.partition("_")
    return (int(frame) if frame.isdigit() else 0, order.index(kind) if kind in order else len(order), p.stem)


def contact_sheet(stills: list[Path], out: Path, log: Path) -> None:
    if not stills:
        raise ProduceError("找不到試拍 PNG")
    cols = 3
    rows = -(-len(stills) // cols)
    ins, parts = [], []
    font = "C\\:/Windows/Fonts/arial.ttf"
    for i, p in enumerate(stills):
        ins += ["-i", str(p)]
        parts.append(f"[{i}:v]scale=640:360,drawtext=fontfile='{font}':text='{p.stem}':x=8:y=8:fontsize=26:"
                     f"fontcolor=red:box=1:boxcolor=black@0.4[v{i}]")
    n = len(stills)
    graph = ";".join(parts) + ";" + "".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0,tile={cols}x{rows}[out]"
    tmp = out.with_name(out.stem + ".part.jpg")
    from clapperboard.produce import run as run_cmd
    run_cmd([FFMPEG, "-hide_banner", "-y", *ins, "-filter_complex", graph, "-map", "[out]",
             "-frames:v", "1", "-q:v", "3", tmp], log)
    tmp.replace(out)


def _render_uses_gpu(spec, config, tools, executable, *, pilot=False):
    renderer = renderer_name(spec)
    if renderer == plugins.STORYBOARD:
        identity = config["plugins"]["renderer"]
        if retained := identity.get("retained"):
            if pilot and all(shot["id"] in retained["shots"] for shot in identity["shots"]):
                return False
            from clapperboard import retained_shots

            return retained_shots.needs_gpu(identity)
        quality = identity.get("render_quality", {})
        return quality.get("effective_device") != "CPU"
    if renderer == plugins.BUILTIN:
        return ("blender" in spec["production"].get("tools", ())
                and str(tools.get("device", "AUTO")).upper() != "CPU")
    return headless.is_blender(executable, tools.get("blender")) or "blender" in spec["production"].get("tools", ())


def storyboard_frame_counts(log):
    # Count the latest attempt only. Multiple earlier retries share the log.
    frames = {"reused": 0, "rendered": 0}
    with log.open("rb") as handle:
        for line in handle:
            if line.strip() == b"RENDER START":
                frames = dict.fromkeys(frames, 0)
            elif line.startswith((b"STAGE reused ", b"STAGE rendered ")):
                frames[line.split()[1].decode("ascii")] += 1
    return frames


def pilot(work: str, take: str, assets_from: str | None = None,
          visual_receipt: Path | None = None, visual_receipt_sha256: str | None = None, *,
          retain_from: str | None = None, retain_shots=()) -> dict:
    from clapperboard import art_direction, theater_semantics
    from clapperboard.gpu import gpu_lease
    from clapperboard.visual import adopted_reference

    run = run_dir(work, take)
    if (run.parent / "image-first" / "request.json").is_file():
        raise ProduceError("Use pilot --image-first to resume this take")
    if (run / "image-first.receipt.json").is_file():
        raise ProduceError("This generated take already has a representative frame; use shot-review")
    spec = manifest(work)
    props = theater_semantics.generation_props(work, spec=spec)
    direction = director_record(spec)
    art = art_direction.active(spec) if visual_receipt or (run / "render_config.visual.json").exists() else None
    procedural_formal = bool(art and art.get("procedural_formal"))
    external = renderer_name(spec) != plugins.BUILTIN
    storyboard = renderer_name(spec) == plugins.STORYBOARD
    retained = None
    if retain_from is not None or retain_shots:
        if not storyboard:
            raise ProduceError("Retaining individual shots requires a storyboard renderer")
        from clapperboard import retained_shots
        retained = retained_shots.prepare(work, run, retain_from, retain_shots, spec)
    if storyboard:
        storyboard_editable(work, take, run, spec)
    output = renderer_work_dir(run) if external else run
    log = run / "pilot-console.log"
    reference_config = run / "render_config.visual.json"
    reference = None
    if reference_config.exists():
        pinned = json.loads(reference_config.read_text(encoding="utf-8"))
        reference = adopted_reference(visual_receipt or Path(pinned["path"]),
                                      visual_receipt_sha256 or pinned["sha256"], procedural_formal=procedural_formal)
        if reference != {"purpose": reference["purpose"], **pinned}:
            raise ProduceError("視覺參考已變更，請另開 take")
    elif visual_receipt:
        if (run / "pilot-reel.job.json").exists() or any((output / "pilot").glob("*.png")):
            raise ProduceError("試拍已開始，請另開 take 綁定視覺參考")
        reference = adopted_reference(visual_receipt, visual_receipt_sha256, procedural_formal=procedural_formal)
    elif visual_receipt_sha256 is not None:
        raise ProduceError("--visual-receipt-sha256 需要 --visual-receipt")

    spec_input = spec_ref(work, spec)
    t = tools(work)
    fresh = not (run / "run.json").exists()
    if fresh and run.exists() and any(run.iterdir()):
        raise ProduceError(f"目錄已存在且不是此作品的 run: {run}")
    if external:
        if spec["production"].get("audio"):
            raise ProduceError("Plugin renderer API v1 supports silent works only")
        if assets_from and not storyboard:
            raise ProduceError("--assets-from is not supported for plugin renderers")
        base_cache = storyboard_cache(work, run, assets_from) if assets_from else None
        config, plan = external_plan(run, spec, "pilot", t, fresh=fresh, prop_constraints=props,
                                     work_path=manifest_path(work).parent.resolve(), base_cache=base_cache,
                                     retained=retained)
        external_path(output, "pilot")
        reused = assets_from
    else:
        if "renderer" in spec["production"]:
            plugins.entry_point(plugins.BUILTIN)
        config = renderer_config(run, spec)
        if fresh:
            cmd, cwd = entry(work, run, "init", t)
            subprocess.run(cmd, cwd=cwd, check=True, capture_output=True,
                           env=headless.environment(), **headless.options())
            config = {"plugins": {"renderer": plugins.builtin_identity(Path(__file__))}}
            write_json(run / "render_config.renderer.json", config)
        reused = reuse_assets(work, run, assets_from)
        plan = plugins.Plan(*entry(work, run, "pilot", t))
    if reference is not None and not reference_config.exists():
        write_json(reference_config, reference)
    cache_only = storyboard and plan.cmd[0] == sys.executable and plan.cmd[-1] == "--cache-only"
    uses_gpu = not cache_only and _render_uses_gpu(spec, config, t, plan.cmd[0], pilot=True)
    metrics = {}
    started = time.monotonic()
    with gpu_lease("blender", metrics=metrics) if uses_gpu else nullcontext() as lease, open(log, "ab") as f:
        f.write(f"\nHEADLESS {headless.method()}\nRENDER START\n".encode("ascii"))
        f.flush()
        command = headless.command(plan.cmd, blender=t.get("blender"))
        options = dict(cwd=plan.cwd, env=headless.environment(plan.env), stdin=subprocess.DEVNULL,
                       stdout=f, stderr=subprocess.STDOUT, **headless.options())
        code = lease.popen(command, **options).wait() if lease else subprocess.run(command, **options).returncode
    metrics.setdefault("gpu_seconds", 0 if not uses_gpu else None)
    metrics.setdefault("peak_vram_mib", 0 if not uses_gpu else None)
    metrics.update(elapsed_seconds=round(time.monotonic() - started, 3), tokens=0, retries=0)
    if storyboard:
        metrics["frames"] = storyboard_frame_counts(log)
    write_json(run / "pilot.resources.json", metrics)
    if code:
        raise ProduceError(f"試拍失敗 exit {code}，見 {log}")
    order = spec["production"].get("pilot_still_order", [])
    stills = sorted((output / "pilot").glob("*.png"), key=lambda p: still_key(p, order))
    if external:
        stills = [external_path(output, p.relative_to(output).as_posix()) for p in stills]
        if any(not re.fullmatch(r"[A-Za-z0-9_-]+", p.stem) or not p.is_file() for p in stills):
            raise ProduceError("Invalid pilot PNG filename or file")
    contact_sheet(stills, run / "pilot_contact.jpg", run / "contact.log")
    job = {
        "schema": "clapperboard-job/1", "job_id": f"{work}-{take}-pilot-reel", "work": work,
        "operation_id": spec["operation_id"],
        "scope": f"pilot review reel of {run.name}: {len(stills)} stills, 2 s each, silent; for human review, not the film",
        "production_spec": spec_input,
        "frames": {"files": [str(p) for p in stills], "hold": 2 * spec["locked"]["fps"]},
        "outputs": {"video": f"{run.name}_pilot_reel.mp4"},
    }
    if reference is not None:
        job["visual_reference"] = reference
    if "plugins" in config:
        job["plugins"] = config["plugins"]
    job["director"] = direction
    reel = "pilot-reel"
    if storyboard:
        revision = digest(config)[:16]
        reel = f"{reel}-{revision}"
        job["job_id"] += f"-{revision}"
    job_path = run / "pilot-reel.job.json"
    prepared = run / f"{reel}.job.json" if storyboard else job_path
    write_json(prepared, job)
    receipt = Run(prepared, output_dir(spec, run, job, reel)).produce()
    if storyboard:
        write_json(job_path, job)
    return {"run": str(run), "assets_reused_from": reused, "stills": len(stills),
            "contact_sheet": str(run / "pilot_contact.jpg"), "reel_receipt": str(receipt), "resources": metrics}


# -- detached render + status ------------------------------------------------
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)


def process_started(pid: int) -> float | None:
    """Creation time (epoch s) of a live process, else None."""
    h = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        code = ctypes.c_ulong()
        if not _k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
            return None
        ft = [ctypes.c_ulonglong() for _ in range(4)]
        if not _k32.GetProcessTimes(h, *(ctypes.byref(x) for x in ft)):
            return None
        return ft[0].value / 1e7 - 11644473600
    finally:
        _k32.CloseHandle(h)


def render_alive(run: Path) -> dict | None:
    p = run / "render.launch.json"
    if not p.exists():
        return None
    launch = json.loads(p.read_text(encoding="utf-8"))
    return _live_launch(launch)


def _live_launch(launch: dict) -> dict | None:
    if not launch:
        return None
    try:
        pid, epoch = int(launch["pid"]), float(launch["started_epoch"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ProduceError(f"render.launch.json unreadable: {exc}") from exc
    started = process_started(pid)
    return launch if started and abs(started - epoch) < 10 else None


def _frame_range(frames, count):
    match = re.fullmatch(r"([0-9]+)-([0-9]+)", frames)
    if not match:
        raise ProduceError("--frames requires an inclusive range a-b")
    start, end = map(int, match.groups())
    if not 0 <= start <= end < count:
        raise ProduceError(f"Frame range must be within 0-{count - 1}")
    return start, end


def prepare_frame_patch(work: str, take: str, base_take: str, frames: str, t: dict) -> None:
    spec = manifest(work)
    if spec["production"].get("render_adapter") != "frame_render":
        raise ProduceError("這部作品未設定局部幀重算")
    run, base = run_dir(work, take), run_dir(work, base_take)
    if run.exists():
        raise ProduceError("Frame patch requires a new take. Resume it with render and --take only.")
    if render_alive(base):
        raise ProduceError("Source take is still rendering")
    timeline = json.loads((base / "timeline.json").read_text(encoding="utf8"))
    start, end = _frame_range(frames, timeline["count"])
    names = {f"{n:04}.png" for n in range(timeline["count"])}
    if any(not (base / "frames" / name).is_file() for name in names):
        raise ProduceError("Source take must contain every final frame")
    cfg = json.loads((base / "render_config.json").read_text(encoding="utf8"))
    if cfg != cycles_config(t):
        raise ProduceError("Source take render configuration differs from current tools")

    # Prepare off to the side so a failed copy never leaves an initialized destination.
    with tempfile.TemporaryDirectory(prefix=".frame-patch-", dir=run.parent) as tmp:
        new = Path(tmp) / "take"
        cmd, cwd = entry(work, new, "init", t)
        subprocess.run(cmd, cwd=cwd, check=True, capture_output=True,
                       env=headless.environment(), **headless.options())
        if sha256(new / "timeline.json") != sha256(base / "timeline.json"):
            raise ProduceError("Frame patches require the same timeline as the source take")
        frame_render.copy_patch_inputs(base, new, timeline, start, end)
        write_json(new / "render_config.renderer.json",
                   {"plugins": {"renderer": plugins.builtin_identity(Path(__file__))}})
        for directory in ("delivery", "review", "pilot"):
            (new / directory).mkdir()
        shutil.copy2(base / "delivery" / cover_name(spec), new / "delivery")
        for sheet in (base / "review").glob("*.jpg"):
            shutil.copy2(sheet, new / "review")
        write_json(new / "frame_patch.json", {"base_take": base_take, "start": start, "end": end})
        new.rename(run)


def render(work: str, take: str, base_take: str | None = None, frames: str | None = None) -> dict:
    from clapperboard import image_first, theater_semantics

    if (image_first.batch_directory(work, take) / "request.json").is_file():
        if base_take or frames:
            raise ProduceError("Image-first render uses the locked storyboard timing")
        return image_first.render_batch(work, take)
    spec = manifest(work)
    props = theater_semantics.generation_props(work, spec=spec)
    direction = director_record(spec)
    storyboard = renderer_name(spec) == plugins.STORYBOARD
    if not storyboard and (base_take is None) != (frames is None):
        raise ProduceError("--frames and --from-take must be provided together")
    t = tools(work)
    run = run_dir(work, take)
    if (run / "image-first.receipt.json").is_file():
        raise ProduceError("This generated take already has motion frames; use shot-review or assemble")
    external = renderer_name(spec) != plugins.BUILTIN
    base_cache = None
    frame_range = None
    patch = None
    if storyboard:
        storyboard_editable(work, take, run, spec)
        patch_path = external_path(run, "storyboard-frame-patch.json")
        if patch_path.is_file():
            patch = json.loads(patch_path.read_bytes())
            if base_take not in (None, patch["from_take"]) or frames not in (None, patch["frames"]):
                raise ProduceError("This take already owns a storyboard frame patch; use a new take")
            base_take, frames = patch["from_take"], patch["frames"]
        if frames is not None:
            if base_take is None:
                raise ProduceError("Storyboard --frames requires --from-take")
            frame_range = _frame_range(frames, spec["locked"]["frames"])
        if base_take is not None:
            base_cache = storyboard_cache(work, run, base_take)
    if not storyboard and base_take is not None and frames is not None:
        if external:
            raise ProduceError("--frames is not supported for plugin renderers")
        prepare_frame_patch(work, take, base_take, frames, t)
    output = renderer_work_dir(run) if external else run
    if not (output / "pilot").is_dir():
        raise ProduceError(f"{run.name} 尚無試拍；完整渲染前須先試拍並經使用者採納")
    if render_alive(run):
        raise ProduceError(f"{run.name} 已有渲染程序執行中（見 status）")
    extra = {"director": direction, "headless": headless.method(group=True)}
    if external:
        if not (run / "pilot-reel.job.json").is_file():
            raise ProduceError("Run pilot successfully before render")
        if storyboard:
            from clapperboard import pilot_visibility

            pinned = renderer_config(run, spec)
            verify_storyboard(pinned)
            verdicts = pilot_visibility.require(work, take, run, pinned, spec, t["blender"])
            if verdicts:
                extra["pilot_visibility"] = verdicts
        config, plan = external_plan(run, spec, "render", t, prop_constraints=props,
                                     work_path=manifest_path(work).parent.resolve(), base_cache=base_cache,
                                     frame_range=frame_range)
        if storyboard and base_take is not None and frame_range is None and base_take != take:
            # Reuse every frame whose authoritative state did not change; see storyboard_renderer.
            try:
                base_config = json.loads((run_dir(work, base_take) / "render_config.json").read_bytes())
            except (OSError, ValueError):
                base_config = None
            span = storyboard_renderer.dirty_frame_span(base_config, config)
            total = max(row["end_frame"] for row in config["plugins"]["renderer"]["shots"]) + 1
            if span is not None and span != (0, total - 1):
                frame_range, frames = span, f"{span[0]}-{span[1]}"
                config, plan = external_plan(run, spec, "render", t, prop_constraints=props,
                                             work_path=manifest_path(work).parent.resolve(), base_cache=base_cache,
                                             frame_range=frame_range)
        if storyboard and verdicts and config != pinned:
            raise ProduceError("Render configuration changed since verified pilot visibility; rerun pilot")
        if frame_range is not None and patch is None:
            write_json(patch_path, {"from_take": base_take, "frames": frames})
        for directory in ("frames", "delivery", "review"):
            external_path(output, directory)
        extra.update(input_digest=digest(config), progress_spec=plan.progress_spec)
    else:
        if "renderer" in spec["production"]:
            plugins.entry_point(plugins.BUILTIN)
        config = renderer_config(run, spec)
        extra["renderer"] = spec["production"].get("render_adapter", renderer_name(spec))
        plan = plugins.Plan(*entry(work, run, "render", t))
    cmd = render_cmd = headless.command(plan.cmd, blender=t.get("blender"))
    cache_only = storyboard and plan.cmd[0] == sys.executable and plan.cmd[-1] == "--cache-only"
    uses_gpu = not cache_only and _render_uses_gpu(spec, config, t, plan.cmd[0])
    if external or uses_gpu:
        result = f"render.result-{uuid4().hex}.json"
        bootstrap = ("import sys; sys.path.insert(0, sys.argv.pop(1)); "
                     "from clapperboard.plugins import supervise; "
                     "supervise(*sys.argv[2:], gpu=sys.argv[1] == '1')")
        cmd = [sys.executable, "-I", "-c", bootstrap, str(Path(__file__).resolve().parent.parent),
               "1" if uses_gpu else "0",
               str(run / result), str(plan.cwd), *render_cmd]
        extra["result"] = result
    log = run / "render-console.log"
    with open(log, "ab") as f:
        f.write(b"\nRENDER START\n")
        f.flush()
        proc = subprocess.Popen(cmd, cwd=plan.cwd, env=headless.environment(plan.env), stdin=subprocess.DEVNULL,
                                stdout=f, stderr=subprocess.STDOUT, close_fds=True, **headless.options(group=True))
    started = process_started(proc.pid) or time.time()
    launch = {"pid": proc.pid, "started_epoch": started, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
              "cmd": render_cmd, "log": str(log), **extra}
    write_json(run / "render.launch.json", launch)
    return launch


def _count(d: Path) -> list[Path]:
    return [p for p in d.glob("*.png") if ".part" not in p.name and p.is_file()] if d.is_dir() else []


def status(work: str, take: str, *, storyboard_config: dict | None = None) -> dict:
    run = run_dir(work, take)
    batch = run.parent / "image-first"
    if not run.exists() and (batch / "request.json").is_file():
        run = batch
    return run_status(run, spec=manifest(work), storyboard_config=storyboard_config)


def _record(run: Path, name: str) -> dict:
    path = external_path(run, name)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_bytes())
    except ValueError as exc:
        raise ProduceError(f"{path.name} unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise ProduceError(f"Expected a JSON object in {path.name}")
    return data


def _workflow_checks(run: Path, receipt: dict):
    expected = receipt["binding"]["count"]
    entries = receipt.get("outputs")
    if type(expected) is not int or expected <= 0:
        raise ProduceError("Workflow binding has an invalid output count")
    if not isinstance(entries, list):
        entries = []
    checks = integrity.check_entries(run, entries)
    error = "Workflow output count differs from receipt" if len(entries) != expected else None
    return checks, expected, error


def workflow_output_status(run: Path, receipt: dict) -> dict:
    return integrity.output_status(*_workflow_checks(run, receipt))


def latest_delivery_failure(run: Path, *, qc=None) -> dict | None:
    if qc is None:
        qc = _record(run, "technical_qc.json")
    if qc.get("pass") is not False:
        return None
    failed = [key for key, ok in qc.get("checks", {}).items() if not ok]
    return {"state": "FAILED", "renderer": "ffmpeg", "last_stage": "technical_qc",
            "first_error": qc.get("error") or f"Failed QC checks: {failed}",
            "progress": _record(run, "state.json").get("stages", {})}


def _receipt_status(run):
    qc = _record(run, "technical_qc.json")
    workflows = []
    for path in sorted(run.glob("*receipt.json")):
        receipt = _record(run, path.name)
        if receipt.get("kind") in {"comfy-workflow-run", "h3-workflow-run"}:
            workflows.append(receipt)
        elif path.name == "receipt.json" and receipt.get("schema") == "clapperboard-receipt/1":
            result = integrity.delivery_status(run, receipt)
            if result["state"] != "COMPLETED" or qc.get("pass") is not False:
                return {**result, "renderer": "ffmpeg", "last_stage": "technical_qc"}
    if failure := latest_delivery_failure(run, qc=qc):
        return failure
    if workflows:
        total = 0
        error = None
        checks = []
        for record in workflows:
            rows, expected, problem = _workflow_checks(run, record)
            total += expected
            checks.extend(rows)
            error = error or problem
        result = integrity.output_status(checks, total, error)
        targets = sorted({r["binding"]["target"] for r in workflows})
        return {**result, "renderer": "comfyui", "targets": targets, "last_stage": "outputs"}
    request = _record(run, "request.json")
    renderer = request.get("config", {}).get("plugins", {}).get("renderer", {})
    if renderer.get("shots") and "anchors" in request:
        pilot = _record(run, "pilot.json")
        return {"renderer": renderer["name"], "state": "PILOT_READY" if pilot else "INCOMPLETE",
                "last_stage": "pilot", "first_error": None,
                "progress": {"shots": [len(pilot.get("shots", [])), len(renderer["shots"])]}}
    binding = _record(run, "binding.json")
    if binding.get("target") in ("local", "cloud") and "count" in binding:
        local = _record(run, "local-state.json")
        cloud = _record(run, "cloud-intent.json")
        state = local.get("state") or cloud.get("status", "NOT_STARTED").upper()
        return {"renderer": "comfyui", "targets": [binding["target"]], "state": state,
                "last_stage": "workflow", "first_error": local.get("error") or cloud.get("error"),
                "progress": {"outputs": [0, binding["count"]]}}
    stages = _record(run, "state.json").get("stages")
    if isinstance(stages, dict):
        return {"renderer": "ffmpeg", "state": "INCOMPLETE", "last_stage": next(reversed(stages), None),
                "progress": stages, "first_error": None}
    return None


def run_status(run: Path, *, spec=None, storyboard_config=None) -> dict:
    run = run.resolve()
    if not run.is_dir():
        raise ProduceError(f"找不到 run 目錄：{run}")
    if not (run / "timeline.json").is_file():
        receipt = _receipt_status(run)
        if receipt:
            return {"run": str(run), "pid": None, **receipt}
        raise ProduceError(f"找不到可辨識的 run 收據：{run}")
    T = _record(run, "timeline.json")
    attempt_record = _record(run, "render.launch.json")
    config = storyboard_config if storyboard_config is not None else _record(run, "render_config.json")
    renderer = config.get("plugins", {}).get("renderer", {}).get("name")
    external = renderer is not None and renderer != plugins.BUILTIN
    identity = _record(run, "run.json")
    if spec is None:
        for name in ("pilot-reel.job.json", "delivery.job.json", "run.json"):
            work_id = (identity if name == "run.json" else _record(run, name)).get("work")
            if isinstance(work_id, str) and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", work_id):
                if manifest_path(work_id).is_file():
                    spec = manifest(work_id)
                    break
    if not external:
        renderer = attempt_record.get("renderer") or renderer
        # Archived run formats predate the renderer field on launch receipts.
        production = spec["production"] if spec else {}
        if not renderer and identity.get("schema") and identity["schema"] == production.get("run_schema"):
            renderer = production.get("render_adapter")
        sidecar = _record(run, "render_config.renderer.json")
        renderer = renderer or sidecar.get("plugins", {}).get("renderer", {}).get("name")
        if renderer is None and spec is not None:
            renderer = renderer_name(spec)
    output = renderer_work_dir(run) if external else run
    progress = {
        "frames": [len(_count(output / "frames")), T["count"]],
        "audio": (run / "audio_qc.json").exists(),
        "review_contacts": len(list((output / "review").glob("*.jpg"))),
    }
    extra = {}
    launch = run / "render.launch.json"
    alive = _live_launch(attempt_record)
    if renderer == "frame_render":
        extra = frame_render.progress(run, T, float(attempt_record.get("started_epoch", 0)))
        progress.update(extra.pop("progress"))
    log = run / "render-console.log"
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.exists() else []
    attempt = max((i for i, line in enumerate(lines) if line == "RENDER START"), default=-1)
    lines = lines[attempt + 1:]
    stage = next((l for l in reversed(lines) if l.startswith(("STAGE", "REVIEW REQUIRED"))), None)
    tb = next((i for i, l in enumerate(lines) if l.startswith("Traceback")), None)
    error = None if tb is None else next(
        (line for line in lines[tb:] if re.match(r"(?:[\w.]*Error|[\w.]*Exception|SystemExit|KeyboardInterrupt)\b", line)),
        lines[tb],
    )
    cancelled = run / "render.cancel.json"
    was_cancelled = (not alive and cancelled.exists() and launch.exists()
                     and cancelled.stat().st_mtime >= launch.stat().st_mtime)
    if was_cancelled:
        lines = lines + ["CANCELLED"]
    state = ("RUNNING" if alive else
             "CANCELLED" if lines and lines[-1] == "CANCELLED" else
             "FAILED" if error else
             "REVIEW_REQUIRED" if any(l.startswith("REVIEW REQUIRED") for l in lines) else
             "STOPPED" if lines or attempt_record else "NOT_STARTED")
    if "image_first" in config and external:
        stage = "image-first"
        if config["image_first"]:
            from clapperboard.image_first import published_integrity

            count, result = published_integrity(run, config)
            progress["frames"][0] = count
            error = result["first_error"]
            extra["integrity_errors"] = result["integrity_errors"]
            state = result["state"] if error else "REVIEW_REQUIRED" if count == T["count"] else "PARTIAL"
        elif not _record(run, "image-first.receipt.json"):
            state = "INCOMPLETE"
        elif all(path.is_file() for path in external_frames(run, T["count"])):
            state = "REVIEW_REQUIRED"
        else:
            state = "PARTIAL"
    elif external:
        if not launch.exists():
            state = "NOT_STARTED"
        else:
            attempt = attempt_record
            progress_spec = attempt.get("progress_spec") or {}
            prefix = progress_spec.get("stage_prefix", "STAGE")
            stage = next((line for line in reversed(lines) if line.startswith(prefix)), None)
            if was_cancelled:
                state = "CANCELLED"
            elif not alive:
                cover = cover_name({"locked": config["settings"]} if "settings" in config else spec)
                result = external_path(run, attempt["result"])
                outcome = json.loads(result.read_bytes()) if result.is_file() else {}
                missing = None
                if attempt["input_digest"] != digest(config):
                    error = "Renderer configuration differs from the launch"
                elif outcome.get("exit_code") != 0:
                    error = error or outcome.get("error") or f"Renderer exit: {outcome.get('exit_code', 'unknown')}"
                else:
                    required = external_frames(run, T["count"])
                    missing = next((path for path in required if not path.is_file()), None)
                    if missing is None:
                        media = (external_path(output, name) for name in ("review/film.jpg", f"delivery/{cover}"))
                        missing = next((path for path in media if not path.is_file()), None)
                    error = f"MISSING {missing}" if missing else None
                state = "MISSING" if missing is not None else "FAILED" if error else "REVIEW_REQUIRED"
    if attempt_record.get("result") and not was_cancelled:
        outcome = _record(run, attempt_record["result"])
        if outcome.get("state") == "QUEUED" and (alive or outcome.get("error")):
            state, error = "QUEUED", None
            extra["queue"] = outcome.get("resources", {})
        elif not external and not alive and outcome.get("exit_code", 0) != 0:
            state, error = "FAILED", f"Renderer exit: {outcome['exit_code']}"
        elif not external and outcome.get("error"):
            state, error = "FAILED", outcome["error"]
    return {"run": str(run), "state": state, "pid": alive["pid"] if alive else None, "last_stage": stage,
            "first_error": error, "progress": progress, "renderer": renderer, "log": str(log),
            "launch_pid": attempt_record.get("pid"),
            "log_stage": next((l for l in reversed(lines) if l.startswith("STAGE")), None),
            "last_line": lines[-1] if lines else None, **extra}


def cancel(work: str, take: str) -> dict:
    """Stop a detached render and its whole process tree; resume later with `render`."""
    run = run_dir(work, take)
    alive = render_alive(run)
    if not alive:
        raise ProduceError(f"{run.name} 沒有執行中的渲染")
    r = subprocess.run(["taskkill", "/PID", str(alive["pid"]), "/T", "/F"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", **headless.options())
    stopped = process_started(alive["pid"]) is None
    rec = {"pid": alive["pid"], "cancelled_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "taskkill_exit": r.returncode, "stopped": stopped, "resume": f"python -m clapperboard render {work} --take {take}"}
    write_json(run / "render.cancel.json", rec)
    if not stopped:
        raise ProduceError(f"程序 {alive['pid']} 仍在執行（taskkill exit {r.returncode}）")
    return rec


def review(work: str, take: str) -> dict:
    """List the finished take's contact sheets for AI pre-review."""
    run = run_dir(work, take)
    if render_alive(run):
        raise ProduceError(f"{run.name} 仍在渲染，完成後再準備審片")
    timeline = json.loads((run / "timeline.json").read_text(encoding="utf-8"))
    spec = manifest(work)
    external = renderer_name(spec) != plugins.BUILTIN
    if external:
        renderer_config(run, spec)
        render_status = status(work, take)
        if render_status["state"] != "REVIEW_REQUIRED":
            raise ProduceError(f"Renderer has not completed successfully: {render_status['first_error'] or render_status['state']}")
    output = renderer_work_dir(run) if external else run
    levels = []
    seen = set()
    next_frame = 0
    for level in timeline["levels"]:
        name, start, end = level["name"], level["start"], level["end"]
        if not re.fullmatch(r"[a-z0-9_]+", name) or name in seen:
            raise ProduceError(f"{run.name} 的時間線有無效或重複的級別名稱: {name}")
        if start != next_frame or end <= start:
            raise ProduceError(f"{run.name} 的 {name} 幀範圍不連續或為空")
        sheet = output / "review" / f"{name}.jpg"
        if not sheet.is_file():
            raise ProduceError(f"缺少 {name} 接觸表: {sheet}")
        levels.append({"name": name, "start_frame": start, "end_frame_exclusive": end,
                       "contact_sheet": str(sheet), "sha256": sha256(sheet)})
        seen.add(name)
        next_frame = end
    if not levels or next_frame != timeline["count"]:
        raise ProduceError(f"{run.name} 的審片範圍未涵蓋完整時間線")
    result = {"schema": "clapperboard.review-inputs.v1", "work": work, "take": take,
              "fps": timeline["fps"], "levels": levels}
    if renderer_name(spec) == plugins.STORYBOARD:
        result["plugins"] = verify_storyboard(renderer_config(run, spec))
    return result


# -- human approval + delivery -------------------------------------------------
def approve(work: str, take: str) -> dict:
    """Bind the human level review to the exact frames and cover (the work's own approve)."""
    t = tools(work)
    run = run_dir(work, take)
    if render_alive(run):
        raise ProduceError(f"{run.name} 仍在渲染，完成後再審核")
    spec = manifest(work)
    if renderer_name(spec) != plugins.BUILTIN:
        review(work, take)
        path = external_path(run, "review/visual_review.json")
        decision = json.loads(path.read_bytes())
        if not decision.get("reviewer", "").strip() or decision.get("status_by_level") != {"film": "PASS"}:
            raise ProduceError(f"請在 {path} 填寫 film PASS 並署名 reviewer")
        frames = hashlib.sha256()
        for n, path_frame in enumerate(external_frames(run, spec["locked"]["frames"])):
            frames.update(f"{n:04}:{sha256(path_frame)}".encode())
        decision.update(frame_manifest_sha256=frames.hexdigest(),
                        cover_sha256=sha256(external_path(renderer_work_dir(run), f"delivery/{cover_name(spec)}")))
        if renderer_name(spec) == plugins.STORYBOARD:
            decision["render_config_sha256"] = sha256(run / "render_config.json")
        write_json(path, decision)
    else:
        cmd, cwd = entry(work, run, "approve", t)
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=headless.environment(), **headless.options())
        if p.returncode:
            last = next((l for l in reversed(p.stderr.splitlines()) if l.strip()), "")
            raise ProduceError(f"approve 未通過：{last}（請在 {run / 'review' / 'visual_review.json'} 逐級填 PASS 並署名 reviewer）")
        decision = json.loads((run / "review" / "visual_review.json").read_text(encoding="utf-8"))
    return {"approved": True, "reviewer": decision["reviewer"], "status_by_level": decision["status_by_level"],
            "frame_manifest_sha256": decision["frame_manifest_sha256"], "cover_sha256": decision["cover_sha256"]}


def take_cost(run):
    """Read the measured stages of a take from its existing resource records."""
    measured = {}
    pilot = run / "pilot.resources.json"
    if pilot.is_file():
        measured["pilot"] = json.loads(pilot.read_bytes())
    launch = run / "render.launch.json"
    if launch.is_file() and (name := json.loads(launch.read_bytes()).get("result")):
        result = external_path(run, name)
        if result.is_file():
            record = json.loads(result.read_bytes())
            if record.get("exit_code") == 0 and isinstance(record.get("resources"), dict):
                measured["render"] = record["resources"]
    return measured


def deliver(work: str, take: str) -> dict:
    """Encode the approved film through the single production entry: MP4 + cover + receipt."""
    run = run_dir(work, take)
    if render_alive(run):
        raise ProduceError(f"{run.name} 仍在渲染")
    spec = manifest(work)
    config = renderer_config(run, spec)
    external = renderer_name(spec) != plugins.BUILTIN
    output = renderer_work_dir(run) if external else run
    if external:
        render_status = status(work, take)
        if render_status["state"] != "REVIEW_REQUIRED":
            raise ProduceError(f"Renderer has not completed successfully: {render_status['first_error'] or render_status['state']}")
        external_path(run, "review/visual_review.json")
    locked = spec["locked"]
    timeline = json.loads((run / "timeline.json").read_text(encoding="utf-8"))
    if timeline["count"] != locked["frames"] or timeline["fps"] != locked["fps"]:
        raise ProduceError("時間線幀數或 fps 與作品規格不符")
    review = json.loads((run / "review" / "visual_review.json").read_text(encoding="utf-8"))
    if renderer_name(spec) == plugins.STORYBOARD:
        verify_storyboard(config)
        if review.get("render_config_sha256") != sha256(run / "render_config.json"):
            raise ProduceError("Approve the current storyboard render configuration before delivery")
    statuses = review["status_by_level"]
    if (not review.get("frame_manifest_sha256") or not review.get("cover_sha256")
            or not review.get("reviewer", "").strip() or not statuses
            or statuses != {level["name"]: "PASS" for level in timeline["levels"]}):
        raise ProduceError("尚未核准交付。請逐級填寫 PASS、署名，再執行 approve。")
    video = spec["work_id"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", video):
        raise ProduceError(f"Invalid work_id: {video}")
    cover = cover_name(spec)
    job = {
        "schema": "clapperboard-job/1", "job_id": f"{work}-{take}-delivery", "work": work,
        "operation_id": spec["operation_id"], "final": True,
        "scope": f"final film from {run.name}, approved by {review['reviewer']}",
        "production_spec": spec_ref(work, spec),
        "frames": {"dir": str(output / "frames"), "pattern": "{:04d}.png", "start": 0, "end": timeline["count"]},
    }
    if audio_name := spec["production"].get("audio"):
        audio_qc = json.loads((run / "audio_qc.json").read_text(encoding="utf-8"))
        if audio_qc.get("status") != "PASS":
            raise ProduceError("音訊 QC 未通過")
        audio = run / audio_name
        job["audio"] = {"path": str(audio), "sha256": sha256(audio), "start_frame": 0}
    launch = run / "render.launch.json"
    scheduled = json.loads(launch.read_bytes()).get("director") if launch.is_file() else None
    job["director"] = scheduled or director_record(spec)
    job.update({
        "cover": {"file": str(output / "delivery" / cover), "passthrough": True},
        "approval": {k: review[k] for k in ("reviewer", "status_by_level", "frame_manifest_sha256", "cover_sha256")}
                    | {"notes": review.get("notes", ""), "review_file": str(run / "review" / "visual_review.json")},
        "outputs": {"video": f"{video}.mp4", "cover": cover},
    })
    if "plugins" in config:
        job["plugins"] = config["plugins"]
    job_path = run / "delivery.job.json"
    destination = output_dir(spec, run, job, "delivery")
    check_existing_delivery(destination)
    write_json(job_path, job)
    encoder = Run(job_path, destination)
    encoder.upstream_cost = take_cost(run)
    receipt = encoder.produce()
    rec = json.loads(receipt.read_text(encoding="utf-8"))
    Run._index_delivery(receipt, take=run)
    return {"receipt": str(receipt), "outputs": rec["outputs"], "technical_qc": rec["technical_qc"]["pass"],
            "art_review": rec["art_review"], "user_acceptance": rec["user_acceptance"]}
