"""Local ComfyUI Flux3 (0.45.0) & FastH3 (0.46.0) stage executors for auto_producer."""

from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from PIL import Image

import comfy_h3
from development.prepare_episode_keyframes import keyframe_graph
from production.story_runs import keyframe_slots
from story_draft import StoryDraft

import release_env
FLUX_PROTOTYPE = release_env.data("ls5-flux3-quality-v1") / "quality-flux3-1440x2560.api.json"
EP2_FLUX_MODEL_PATHS = release_env.data("workflows") / "model-paths.yaml"
_COMFY_DESKTOP = Path(
    os.environ.get("LS5_COMFY_DESKTOP_DIR")
    or (Path.home() / "AppData" / "Local" / "Comfy-Desktop" / "ComfyUI-Installs" / "ComfyUI" / "ComfyUI")
)
H3_PY = _COMFY_DESKTOP / ".venv" / "Scripts" / "python.exe"
H3_MAIN = _COMFY_DESKTOP / "main.py"
H3_PORT = 18728
FLUX_PY = H3_PY
FLUX_MAIN = release_env.tools("comfyui") / "main.py"
FLUX_PORT = 18727

H3_SESSION = release_env.data("sessions") / "comfy-h3"

def _resolve_ffmpeg() -> Path:
    env_bin = os.environ.get("LS5_FFMPEG")
    if env_bin:
        return Path(env_bin)
    win_default = release_env.ffmpeg_exe()
    if win_default.is_file():
        return win_default
    which_ff = shutil.which("ffmpeg")
    return Path(which_ff) if which_ff else win_default


FFMPEG = _resolve_ffmpeg()


# D04: auto jobs take the same machine-wide GPU admission lease as the formal
# pipeline (reservation sizes mirror the approved keyframe/video approvals).
ADMISSION_KEYFRAME_MIB = 7296
ADMISSION_CLIP_MIB = 9000
ADMISSION_LEASE_SECONDS = 6 * 60 * 60


def _admission_parent(job: dict[str, Any]) -> str:
    raw = str(job.get("job_id") or "")
    try:
        if str(UUID(raw)) == raw:
            return raw
    except ValueError:
        pass
    return str(uuid5(NAMESPACE_URL, f"ls5-auto-job:{raw}"))


@contextmanager
def gpu_admission(job: dict[str, Any], data_dir: Path, requested_mib: int):
    """Hold the shared GPU/host admission lease for one Comfy stage.

    With host admission disabled this is a no-op and only the PID gpu_lock applies.
    """
    from host_admission import configured_host

    host = configured_host()
    if host is None:
        yield None
        return
    from gpu_guard import GPUResourceGuard

    receipt_db = Path(data_dir).resolve() / "receipts.sqlite3"
    receipt_db.parent.mkdir(parents=True, exist_ok=True)
    receipt_db.touch(exist_ok=True)
    host.wait_for_telemetry()
    guard = GPUResourceGuard(receipt_db.as_uri(), host=host)
    operation = str(uuid4())
    with closing(guard.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        claim = guard.reserve(
            db, operation, operation, requested_mib, ADMISSION_LEASE_SECONDS,
            parent=_admission_parent(job),
        )
    if claim != "CLAIMED":
        from production.auto_producer import AutoStageError

        raise AutoStageError(
            "COMFY_SUBMIT_REJECTED",
            f"GPU admission refused ({claim}); finish or clear the active GPU/host lease before retrying",
        )
    outcome = "FAILED"
    try:
        yield operation
        outcome = "COMPLETED"
    finally:
        guard.resolve_terminal(operation, operation, outcome)


def _load_prompt_state(ws: Path) -> dict[str, Any]:
    p = ws / "comfy_prompts.json"
    if not p.is_file():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def _record_prompt_state(
    ws: Path,
    slot: str,
    prompt_id: str,
    status: str,
    *,
    request_sha256: str | None = None,
) -> None:
    p = ws / "comfy_prompts.json"
    data = _load_prompt_state(ws)
    entry: dict[str, Any] = {"prompt_id": prompt_id, "status": status}
    if request_sha256 is not None:
        entry["request_sha256"] = request_sha256
    elif isinstance(data.get(slot), dict) and "request_sha256" in data[slot]:
        entry["request_sha256"] = data[slot]["request_sha256"]
    if isinstance(data.get(slot), dict) and data[slot].get("regenerate_attempt"):
        entry["regenerate_attempt"] = data[slot]["regenerate_attempt"]
    data[slot] = entry
    tmp = ws / ".comfy_prompts.json.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _regen_suffix(ws: Path, slot: str) -> str:
    """Seed suffix for a slot an L1 REGENERATE_SLOT repair reopened; "" otherwise (seed unchanged)."""
    entry = _load_prompt_state(ws).get(slot)
    attempt = int(entry.get("regenerate_attempt") or 0) if isinstance(entry, dict) else 0
    return f"-r{attempt}" if attempt else ""


# ---------------------------------------------------------------------------
# G2: content-addressed keyframe/clip cache (LS5_ARTIFACT_CACHE, default OFF)
# ---------------------------------------------------------------------------
ARTIFACT_CACHE_ENV = "LS5_ARTIFACT_CACHE"
ARTIFACT_CACHE_TABLE = "artifact_cache_v1"
FLUX_ADAPTER_MARKER = "ls5-flux3-keyframe/comfyui-0.45.0/1"
H3_ADAPTER_MARKER = "ls5-fasth3-ref2va/comfyui-0.46.0/1"
_MODEL_INPUT_KEYS = ("ckpt_name", "unet_name", "vae_name", "clip_name", "clip_name1", "clip_name2",
                     "lora_name", "model_name", "control_net_name", "style_model_name")


def _artifact_cache_enabled() -> bool:
    return os.environ.get(ARTIFACT_CACHE_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _artifact_cache_db(data_dir: Path):
    """Open the existing receipts SQLite of this data root and ensure the additive cache table."""
    import sqlite3

    db_path = Path(data_dir).resolve() / "receipts.sqlite3"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {ARTIFACT_CACHE_TABLE} (
            cache_key TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            artifact_path TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            bytes INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            hits INTEGER NOT NULL DEFAULT 0,
            last_hit_at TEXT
        )
        """
    )
    return conn


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def artifact_cache_key(graph: dict[str, Any], *, input_dir: Path, model_paths: Path | None, adapter: str) -> str:
    """sha256 over canonical graph JSON + model identity + staged reference shas + adapter marker.

    Model identity is the sorted set of model files the graph loads plus the sha of the
    model-paths config that resolves them; reference shas are the bytes of every graph
    input that names a file in the Comfy input directory (keyframes, reference stills).
    """
    canonical = json.dumps(graph, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    models: set[str] = set()
    references: dict[str, str] = {}
    for node in graph.values():
        inputs = node.get("inputs") if isinstance(node, dict) else None
        if not isinstance(inputs, dict):
            continue
        for key, value in inputs.items():
            if not isinstance(value, str) or not value:
                continue
            if key in _MODEL_INPUT_KEYS:
                models.add(value)
            candidate = Path(input_dir) / value
            if Path(value).name == value and candidate.is_file():
                references[value] = _file_sha256(candidate)
    model_cfg = _file_sha256(model_paths) if model_paths is not None and Path(model_paths).is_file() else ""
    material = json.dumps({"graph": canonical, "models": sorted(models), "model_paths_sha256": model_cfg,
                           "references": dict(sorted(references.items())), "adapter": adapter},
                          sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def artifact_cache_restore(data_dir: Path, key: str, out_path: Path, validate) -> bool:
    """Copy a cached artifact to out_path only after sha and the stage's own validation pass.

    Any missing source, sha mismatch or validation failure drops the row and returns False
    so the caller submits normally; out_path is never left holding an unverified file.
    """
    from datetime import datetime, timezone

    with closing(_artifact_cache_db(data_dir)) as db, db:
        row = db.execute(f"SELECT * FROM {ARTIFACT_CACHE_TABLE} WHERE cache_key=?", (key,)).fetchone()
    if row is None:
        return False
    source = Path(row["artifact_path"])
    tmp = out_path.with_name(f".cache-{out_path.name}")
    ok = False
    try:
        if source.is_file() and source.stat().st_size == int(row["bytes"]):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, tmp)
            ok = _file_sha256(tmp) == row["sha256"] and bool(validate(tmp))
            if ok:
                os.replace(tmp, out_path)
                ok = _file_sha256(out_path) == row["sha256"]
                if not ok:
                    out_path.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError, ValueError):
        ok = False
    finally:
        tmp.unlink(missing_ok=True)
    with closing(_artifact_cache_db(data_dir)) as db, db:
        if ok:
            db.execute(f"UPDATE {ARTIFACT_CACHE_TABLE} SET hits = hits + 1, last_hit_at=? WHERE cache_key=?",
                       (datetime.now(timezone.utc).isoformat(), key))
        else:
            db.execute(f"DELETE FROM {ARTIFACT_CACHE_TABLE} WHERE cache_key=?", (key,))
    return ok


def artifact_cache_store(data_dir: Path, key: str, kind: str, artifact: Path) -> None:
    """Record a freshly validated artifact under its content key (pointer + sha, no copy)."""
    from datetime import datetime, timezone

    with closing(_artifact_cache_db(data_dir)) as db, db:
        db.execute(
            f"INSERT OR REPLACE INTO {ARTIFACT_CACHE_TABLE} (cache_key, kind, artifact_path, sha256, bytes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (key, kind, str(Path(artifact).resolve()), _file_sha256(artifact), artifact.stat().st_size,
             datetime.now(timezone.utc).isoformat()),
        )


def _cache_probe(ws: Path, data_dir: Path, slot: str, graph: dict[str, Any], out_path: Path, *,
                 input_dir: Path, model_paths: Path | None, adapter: str, validate) -> tuple[str | None, bool]:
    """Return (cache key or None, hit). Flag off => (None, False) with no table access."""
    if not _artifact_cache_enabled():
        return None, False
    prev = _load_prompt_state(ws).get(slot)
    status = prev.get("status") if isinstance(prev, dict) else None
    # An unresolved or unbacked receipt must be reconciled, never papered over by a cache hit.
    if status in ("SUBMITTING", "SUBMITTED", "UNKNOWN") or (slot.startswith("clip-") and status == "COMPLETED"):
        return None, False
    key = artifact_cache_key(graph, input_dir=input_dir, model_paths=model_paths, adapter=adapter)
    if artifact_cache_restore(data_dir, key, out_path, validate):
        graph_sha = hashlib.sha256(json.dumps(graph, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        _record_prompt_state(ws, slot, f"cache:{key}", "COMPLETED", request_sha256=graph_sha)
        return key, True
    return key, False


def _submit_comfy_prompt(ws: Path, port: int, slot: str, graph: dict[str, Any]) -> str:
    from production.auto_producer import AutoStageError

    prev = _load_prompt_state(ws).get(slot)
    status = prev.get("status") if isinstance(prev, dict) else None
    # The clip caller already skips a valid local file. A completed receipt
    # reaching submission means the original artifact needs reconciliation.
    if status in ("SUBMITTING", "SUBMITTED", "UNKNOWN") or (
        slot.startswith("clip-") and status == "COMPLETED"
    ):
        raise AutoStageError(
            "COMFY_UNKNOWN",
            f"{slot} has unresolved state ({prev['status']}, prompt_id={prev.get('prompt_id') or 'unknown'}); reconcile before retry",
        )
    graph_sha = hashlib.sha256(json.dumps(graph, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    _record_prompt_state(ws, slot, "", "SUBMITTING", request_sha256=graph_sha)
    try:
        resp = _http_json(port, "/prompt", payload={"prompt": graph}, timeout=30)
    except HTTPError as exc:
        if 400 <= exc.code < 500:
            _record_prompt_state(ws, slot, "", "FAILED", request_sha256=graph_sha)
            raise RuntimeError(f"{slot} rejected with HTTP {exc.code}") from exc
        _record_prompt_state(ws, slot, "", "UNKNOWN", request_sha256=graph_sha)
        raise AutoStageError("COMFY_UNKNOWN", f"{slot} submit HTTP {exc.code}; response ambiguous") from exc
    except Exception as exc:
        _record_prompt_state(ws, slot, "", "UNKNOWN", request_sha256=graph_sha)
        raise AutoStageError("COMFY_UNKNOWN", f"{slot} submit response lost or ambiguous: {exc}") from exc

    if resp.get("node_errors"):
        _record_prompt_state(ws, slot, "", "FAILED", request_sha256=graph_sha)
        raise RuntimeError(f"{slot} node_errors: {resp['node_errors']}")
    prompt_id = resp.get("prompt_id")
    if not prompt_id:
        _record_prompt_state(ws, slot, "", "UNKNOWN", request_sha256=graph_sha)
        raise AutoStageError("COMFY_UNKNOWN", f"{slot} submit response missing prompt_id")
    _record_prompt_state(ws, slot, str(prompt_id), "SUBMITTED", request_sha256=graph_sha)
    return str(prompt_id)


def _http_json(port: int, path: str, payload: dict | None = None, timeout: int = 30) -> dict:
    url = f"http://127.0.0.1:{port}{path}"
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"} if data is not None else {}
    with urlopen(Request(url, data=data, headers=headers), timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_bytes(port: int, path: str, timeout: int = 60) -> bytes:
    with urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as resp:
        return resp.read()


def _wait_for_comfy(proc: subprocess.Popen, port: int, deadline_s: float = 90.0) -> None:
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise RuntimeError(f"ComfyUI {port} exited early with code {proc.returncode}")
        try:
            if "system" in _http_json(port, "/system_stats", timeout=3):
                return
        except (URLError, HTTPError, TimeoutError, OSError):
            pass
        time.sleep(1.0)
    raise TimeoutError(f"Timed out waiting for ComfyUI {port} /system_stats")


def _is_valid_png(path: Path, width: int = 1440, height: int = 2560) -> bool:
    if not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        with Image.open(path) as im:
            im.verify()
        with Image.open(path) as im:
            return im.size == (width, height)
    except Exception:
        return False


def _valid_video(mp4_path: Path) -> bool:
    if not mp4_path.is_file() or mp4_path.stat().st_size < 1_000:
        return False
    res = subprocess.run([str(FFMPEG), "-v", "error", "-i", str(mp4_path), "-f", "null", "-"], capture_output=True, timeout=60)
    return res.returncode == 0


def _stage_references(refs: dict, src_queue: Path, dst_input_dir: Path) -> None:
    dst_input_dir.mkdir(parents=True, exist_ok=True)
    for slot, info in refs.items():
        sha = info["sha256"]
        dst = dst_input_dir / comfy_h3.image_filename(sha)
        candidates = []
        if "path" in info:
            candidates.append(src_queue / info["path"])
        candidates.append(src_queue / "07-图像资产" / "候选图片" / f"{sha}.png")
        src = next((p for p in candidates if p.is_file()), None)
        if src is None:
            matches = list(src_queue.rglob(f"*{sha}*"))
            if not matches:
                raise FileNotFoundError(f"Missing reference {slot} ({sha}) in {src_queue}")
            src = matches[0]
        actual_sha = hashlib.sha256(src.read_bytes()).hexdigest()
        if actual_sha != sha:
            raise ValueError(f"Reference {slot} SHA-256 mismatch: expected {sha}, got {actual_sha}")
        if dst.exists():
            continue
        with Image.open(src) as im:
            im.convert("RGBA").save(dst, "PNG")


def _resolve_custom_refs(ws: Path, dst_input_dir: Path, references: dict[str, str]) -> dict[str, str]:
    """Stage custom PNG references from `ws/inputs/references/` into Comfy input dir."""
    dst_input_dir.mkdir(parents=True, exist_ok=True)
    refs_dir = ws / "inputs" / "references"
    mapped: dict[str, str] = {}
    for slot, fname in references.items():
        src = refs_dir / fname
        if not src.is_file():
            raise FileNotFoundError(f"Missing custom reference {slot}: {src}")
        raw = src.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        comfy_name = comfy_h3.image_filename(sha)
        dst = dst_input_dir / comfy_name
        if not dst.exists():
            with Image.open(src) as im:
                im.convert("RGBA").save(dst, "PNG")
        mapped[slot] = comfy_name
    return mapped


def _load_story_source(ws: Path) -> tuple[str, dict[str, Any]]:
    req_path = ws / "inputs" / "story_request.json"
    if req_path.is_file():
        return "queue", json.loads(req_path.read_text(encoding="utf-8"))["recipe"]["recipe"]
    spec_path = ws / "inputs" / "story_spec.json"
    if spec_path.is_file():
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        if spec.get("mode") == "custom_story":
            return "custom", spec
    return "none", {}


def ensure_keyframes(job: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    ws = Path(job["workspace_dir"])
    clips_dir = ws / "clips"
    kf_dir = ws / "keyframes"
    kind, story = _load_story_source(ws)
    if kind == "none":
        if all(_valid_video(clips_dir / f"shot-{n:02d}.mp4") for n in range(1, 9)) or all(
            _is_valid_png(kf_dir / f"shot-{n:02d}-start.png") for n in range(1, 9)
        ):
            return {"reused_keyframes": True}
        from production.auto_producer import AutoStageError
        raise AutoStageError("ASSET_QA_FAILED", "Missing story_request.json / custom story_spec.json and no valid keyframes found")

    num_shots = len(story["shots"]) if kind == "custom" else len(story["draft"]["shots"])
    if all(_valid_video(clips_dir / f"shot-{n:02d}.mp4") for n in range(1, num_shots + 1)):
        return {"reused_keyframes": True}
    if all(_is_valid_png(kf_dir / f"shot-{n:02d}-start.png") for n in range(1, num_shots + 1)):
        return {"reused_keyframes": True}

    wid = str(job.get("source_work_id") or job["job_id"])
    session = ws / "comfy-flux3"
    for sub in ("input", "output", "temp", "user"):
        (session / sub).mkdir(parents=True, exist_ok=True)
    if not (session / "model-paths.yaml").exists():
        shutil.copy2(EP2_FLUX_MODEL_PATHS, session / "model-paths.yaml")

    if kind == "custom":
        ref_files = _resolve_custom_refs(ws, session / "input", story.get("references", {}))
    else:
        src_queue = release_env.data("story-queue") / wid
        refs = story["references"]
        _stage_references(refs, src_queue, session / "input")
        draft = StoryDraft.model_validate_json(json.dumps(story["draft"]))

    prototype = json.loads(FLUX_PROTOTYPE.read_text(encoding="utf-8"))
    tag = f"ap-{wid[:8]}"

    cmd = [
        str(FLUX_PY), str(FLUX_MAIN),
        "--listen", "127.0.0.1", "--port", str(FLUX_PORT),
        "--base-directory", str(session),
        "--input-directory", str(session / "input"),
        "--output-directory", str(session / "output"),
        "--temp-directory", str(session / "temp"),
        "--user-directory", str(session / "user"),
        "--extra-model-paths-config", str(session / "model-paths.yaml"),
        "--database-url", f"sqlite:///{(session / 'comfy.sqlite3').as_posix()}",
        "--disable-auto-launch", "--disable-assets", "--disable-all-custom-nodes",
        "--offline", "--vram-headroom", "1.0",
    ]
    from production.auto_producer import gpu_lock
    with gpu_admission(job, data_dir, ADMISSION_KEYFRAME_MIB), gpu_lock(data_dir), (session / "comfy-18727.log").open("w", encoding="utf-8") as log_file:
        proc = subprocess.Popen(cmd, cwd=str(FLUX_MAIN.parent), stdout=log_file, stderr=subprocess.STDOUT)
        try:
            _wait_for_comfy(proc, FLUX_PORT)
            for shot_num in range(1, num_shots + 1):
                slot = f"shot-{shot_num:02d}-start"
                out_png = kf_dir / f"{slot}.png"
                if _is_valid_png(out_png):
                    continue
                seed = int(hashlib.sha256(f"{tag}-{slot}{_regen_suffix(ws, slot)}".encode()).hexdigest()[:12], 16) % (2**53)
                if kind == "custom":
                    shot_cfg = story["shots"][shot_num - 1]
                    slots = list(shot_cfg.get("ref_slots") or [])[:5]
                    prompt_text = shot_cfg["keyframe_prompt"]
                    placeholders = {f"__BIND_APPROVED_COMFY_{s}__": ref_files[s] for s in slots}
                else:
                    shot = draft.shots[shot_num - 1]
                    slots = keyframe_slots(shot)
                    prompt_text = story["keyframes"][slot]
                    placeholders = {f"__BIND_APPROVED_COMFY_{s}__": comfy_h3.image_filename(refs[s]["sha256"]) for s in slots}
                graph = keyframe_graph(prototype, slots, prompt_text, seed, f"{tag}_{slot}")
                for node in graph.values():
                    if node.get("class_type") in {"LoadImage", "LoadImageMask"}:
                        ph = node["inputs"].get("image")
                        if ph in placeholders:
                            node["inputs"]["image"] = placeholders[ph]
                out_node = next(k for k, n in graph.items() if n["class_type"] == "SaveImage")
                cache_key, cache_hit = _cache_probe(
                    ws, data_dir, slot, graph, out_png, input_dir=session / "input",
                    model_paths=session / "model-paths.yaml", adapter=FLUX_ADAPTER_MARKER, validate=_is_valid_png,
                )
                if cache_hit:
                    continue
                prompt_id = _submit_comfy_prompt(ws, FLUX_PORT, slot, graph)
                t0 = time.monotonic()
                hist_entry = None
                while time.monotonic() - t0 < 540.0:
                    if proc.poll() is not None:
                        _record_prompt_state(ws, slot, prompt_id, "UNKNOWN")
                        from production.auto_producer import AutoStageError
                        raise AutoStageError("COMFY_UNKNOWN", f"ComfyUI Flux3 crashed during {slot} (prompt_id={prompt_id})")
                    hist = _http_json(FLUX_PORT, f"/history/{prompt_id}", timeout=15)
                    if prompt_id in hist:
                        hist_entry = hist[prompt_id]
                        break
                    time.sleep(2.0)
                if hist_entry is None:
                    _record_prompt_state(ws, slot, prompt_id, "UNKNOWN")
                    from production.auto_producer import AutoStageError
                    raise AutoStageError("COMFY_UNKNOWN", f"{slot} timed out (prompt_id={prompt_id})")
                if hist_entry.get("status", {}).get("status_str") == "error":
                    _record_prompt_state(ws, slot, prompt_id, "FAILED")
                    raise RuntimeError(f"{slot} failed")
                # D02: history success is not a result; record COMPLETED only after
                # the PNG exists and re-validates on disk.
                try:
                    img_meta = hist_entry["outputs"][out_node]["images"][0]
                    raw_png = _http_bytes(FLUX_PORT, "/view?" + urlencode({"filename": img_meta["filename"], "subfolder": img_meta.get("subfolder", ""), "type": img_meta.get("type", "output")}), timeout=30)
                    with Image.open(BytesIO(raw_png)) as im:
                        if im.size != (1440, 2560):
                            raise ValueError(f"{slot} unexpected size {im.size}")
                    out_png.write_bytes(raw_png)
                    if not _is_valid_png(out_png):
                        raise ValueError(f"{slot} artifact failed validation after write: {out_png}")
                except Exception:
                    _record_prompt_state(ws, slot, prompt_id, "UNKNOWN")
                    raise
                _record_prompt_state(ws, slot, prompt_id, "COMPLETED")
                if cache_key:
                    artifact_cache_store(data_dir, cache_key, "keyframe", out_png)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
    return {"reused_keyframes": False}


def ensure_clips(job: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    ws = Path(job["workspace_dir"])
    clips_dir = ws / "clips"
    kind, story = _load_story_source(ws)
    if kind == "none":
        if all(_valid_video(clips_dir / f"shot-{n:02d}.mp4") for n in range(1, 9)):
            return {"reused_clips": True}
        from production.auto_producer import AutoStageError
        raise AutoStageError("ASSET_QA_FAILED", "Missing story_request.json / custom story_spec.json and no valid clips found")

    num_shots = len(story["shots"]) if kind == "custom" else len(story["draft"]["shots"])
    if all(_valid_video(clips_dir / f"shot-{n:02d}.mp4") for n in range(1, num_shots + 1)):
        return {"reused_clips": True}

    timeline = json.loads((ws / "inputs" / "timeline.json").read_text(encoding="utf-8"))
    shot_frames = timeline["shot_frames"]
    wid = str(job.get("source_work_id") or job["job_id"])
    if kind == "custom":
        ref_files = _resolve_custom_refs(ws, H3_SESSION / "input", story.get("references", {}))
    else:
        src_queue = release_env.data("story-queue") / wid
        refs = story["references"]
        _stage_references(refs, src_queue, H3_SESSION / "input")
        shots = story["draft"]["shots"]
        vroutes = story["video_routes"]
    tag = f"ap-{wid[:8]}"

    cmd = [
        str(H3_PY), str(H3_MAIN),
        "--listen", "127.0.0.1", "--port", str(H3_PORT),
        "--base-directory", str(H3_SESSION),
        "--input-directory", str(H3_SESSION / "input"),
        "--output-directory", str(H3_SESSION / "output"),
        "--temp-directory", str(H3_SESSION / "temp"),
        "--user-directory", str(H3_SESSION / "user"),
        "--extra-model-paths-config", str(H3_SESSION / "model-paths.yaml"),
        "--database-url", f"sqlite:///{(H3_SESSION / 'comfy.sqlite3').as_posix()}",
        "--disable-auto-launch", "--disable-assets", "--disable-all-custom-nodes",
        "--offline", "--lowvram", "--disable-mmap", "--vram-headroom", "1.0",
    ]
    from production.auto_producer import gpu_lock
    with gpu_admission(job, data_dir, ADMISSION_CLIP_MIB), gpu_lock(data_dir), (H3_SESSION / f"comfy-18728-{tag}.log").open("w", encoding="utf-8") as log_file:
        proc = subprocess.Popen(cmd, cwd=str(H3_MAIN.parent), stdout=log_file, stderr=subprocess.STDOUT)
        try:
            _wait_for_comfy(proc, H3_PORT)
            for num in range(1, num_shots + 1):
                out_mp4 = clips_dir / f"shot-{num:02d}.mp4"
                if _valid_video(out_mp4):
                    continue
                if kind == "custom":
                    shot_cfg = story["shots"][num - 1]
                    ref_slots = list(shot_cfg.get("ref_slots") or [])
                    ref_imgs = [ref_files[s] for s in ref_slots]
                    v_prompt = shot_cfg["video_prompt"]
                else:
                    shot = shots[num - 1]
                    vr = vroutes[str(num)]
                    ref_slots = vr.get("reference_assets") or sorted(shot["assets"].keys())
                    ref_imgs = [comfy_h3.image_filename(refs[s]["sha256"]) for s in ref_slots]
                    v_prompt = vr["prompt"]
                kf_raw = (ws / "keyframes" / f"shot-{num:02d}-start.png").read_bytes()
                kf_name = comfy_h3.image_filename(hashlib.sha256(kf_raw).hexdigest())
                kf_dst = H3_SESSION / "input" / kf_name
                if not kf_dst.exists():
                    kf_dst.write_bytes(kf_raw)
                native_frames = comfy_h3.native_length(int(shot_frames[str(num)]))
                graph = comfy_h3.fasth3_ref2va_graph(
                    [*ref_imgs, kf_name], f"{tag}-s{num:02d}", v_prompt,
                    native_frames, fps=24, width=576, height=1024, filename_prefix=f"{tag}-s{num:02d}",
                )
                regen = _regen_suffix(ws, f"clip-{num:02d}")
                if regen:
                    # Only a slot reopened by L1 REGENERATE_SLOT gets a new noise seed.
                    for node in graph.values():
                        if node.get("class_type") == "RandomNoise":
                            node["inputs"]["noise_seed"] = int(hashlib.sha256(
                                f"{tag}-s{num:02d}{regen}".encode()).hexdigest()[:12], 16) % (2**53)
                cache_key, cache_hit = _cache_probe(
                    ws, data_dir, f"clip-{num:02d}", graph, out_mp4, input_dir=H3_SESSION / "input",
                    model_paths=H3_SESSION / "model-paths.yaml", adapter=H3_ADAPTER_MARKER, validate=_valid_video,
                )
                if cache_hit:
                    continue
                prompt_id = _submit_comfy_prompt(ws, H3_PORT, f"clip-{num:02d}", graph)
                t0 = time.monotonic()
                clip_timeout_s = max(900.0, float(native_frames) * 6.0)
                hist_entry = None
                while time.monotonic() - t0 < clip_timeout_s:
                    if proc.poll() is not None:
                        _record_prompt_state(ws, f"clip-{num:02d}", prompt_id, "UNKNOWN")
                        from production.auto_producer import AutoStageError
                        raise AutoStageError("COMFY_UNKNOWN", f"ComfyUI FastH3 crashed during shot-{num:02d} (prompt_id={prompt_id})")
                    hist = _http_json(H3_PORT, f"/history/{prompt_id}", timeout=15)
                    if prompt_id in hist:
                        hist_entry = hist[prompt_id]
                        break
                    time.sleep(2.0)
                if hist_entry is None:
                    _record_prompt_state(ws, f"clip-{num:02d}", prompt_id, "UNKNOWN")
                    from production.auto_producer import AutoStageError
                    raise AutoStageError("COMFY_UNKNOWN", f"shot-{num:02d} timed out (prompt_id={prompt_id})")
                if hist_entry.get("status", {}).get("status_str") == "error":
                    _record_prompt_state(ws, f"clip-{num:02d}", prompt_id, "FAILED")
                    raise RuntimeError(f"shot-{num:02d} failed")
                # D02: history success is not a result; record COMPLETED only after
                # the MP4 exists and decodes from disk.
                try:
                    video_meta = next(
                        item for out in hist_entry["outputs"].values()
                        for item in out.get("images", []) + out.get("gifs", [])
                        if item["filename"].endswith(".mp4")
                    )
                    raw_mp4 = _http_bytes(H3_PORT, "/view?" + urlencode({"filename": video_meta["filename"], "subfolder": video_meta.get("subfolder", ""), "type": video_meta.get("type", "output")}), timeout=60)
                    out_mp4.write_bytes(raw_mp4)
                    if not _valid_video(out_mp4):
                        raise RuntimeError(f"shot-{num:02d} failed FFmpeg decode")
                except Exception:
                    _record_prompt_state(ws, f"clip-{num:02d}", prompt_id, "UNKNOWN")
                    raise
                _record_prompt_state(ws, f"clip-{num:02d}", prompt_id, "COMPLETED")
                if cache_key:
                    artifact_cache_store(data_dir, cache_key, "clip", out_mp4)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
    return {"reused_clips": False}
