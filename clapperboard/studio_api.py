"""Domain query and action serialization layer for Clapperboard Studio."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import urlencode

from clapperboard import (
    assemble,
    audio_check,
    director,
    director_providers,
    director_receipts,
    external_budget,
    mesh,
    plan_fit,
    shot_review,
    subtitles,
    work,
)
from clapperboard.produce import ProduceError, WORK_STAGES, digest, write_json

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
STUDIO_ART = {
    "studio-mark.png": "d6c762e9ca299267a53603c8e0c3a67c14506f8ef24f0f9de9fd2b862541a3c9",
    "empty-frame-matte.png": "182436ebd259b4bd87cfc71e58099abfdbc408521a4217a14a1ecb3f42e18b01",
    "empty-studio-still.png": "880753f7fc113e4901813a517fc847db33b6254a6e73b95d613f01d4cab5da6c",
    "error-leader-matte.png": "697023a7634988c0b47470bb414ddbe32cf0bc2c99a90a82b430e81a03bbff30",
}
ACTIONS = {"note": "儲存修改指示", "lock": "鎖定", "unlock": "解鎖", "adopt": "採納"}
STATUS = {
    "APPROVED": "可組片",
    "PENDING_REVIEW": "待審",
    "PENDING_RENDER": "待渲染",
    "PENDING_SOURCE": "來源不符",
    "RENDERING": "渲染中",
    "NO_TAKE": "無 take",
}
ASSET_STATES = {"CANDIDATE": "候選", "DIRECTOR_ADOPTED": "導演已採納", "USER_ACCEPTED": "使用者已驗收"}
DELEGATE_LABELS = {
    "formatting": "整理輸出格式",
    "non_art_edit": "執行非美術編修",
    "prompt_conversion": "轉換生成提示詞",
    "retrieval": "檢索相關資料",
    "scene_plan": "規劃場景與分鏡",
    "structured_repair": "修復結構化輸出",
}
CONSULT_TASKS = {
    "chat": "對話",
    "script": "編劇",
    "vision": "圖片理解",
    "art_brief_answer": "藝術建議",
    "edit_advice": "剪輯建議",
    "repair_advice": "局部修復建議",
}
SETUP_CAPABILITIES = {
    "director_llm": "AI 導演與分鏡",
    "keyframe_render": "生成關鍵畫面",
    "video_i2v": "讓畫面動起來",
    "audio_foley": "生成音效",
}
FIRST_FILM_CAPABILITIES = ("director_llm", "keyframe_render", "video_i2v")
PRODUCTION_LABELS = {
    "direct": "AI 導演規劃分鏡",
    "pilot": "製作試拍",
    "review": "審查試拍",
    "render": "渲染畫面",
    "deliver": "組片與品檢",
}
PRODUCTION_SIZES = {
    "640x360": "16:9 標準（640×360）",
    "1280x720": "16:9 HD（1280×720）",
    "1920x1080": "16:9 Full HD（1920×1080）",
    "360x640": "9:16 直式（360×640）",
    "720x1280": "9:16 HD 直式（720×1280）",
    "480x480": "1:1 方形（480×480）",
}
PRODUCTION_DURATIONS = ("2", "4", "6", "8", "12")
PRODUCTION_TAKE = "studio-001"
WORK_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
TAKE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
DATA_ERRORS = (ProduceError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def utc_stamp() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def project_path(path: Path) -> Path:
    expected = work.ROOT.resolve() / path.relative_to(work.ROOT)
    if path.resolve() != expected:
        raise ValueError("作品或 take 目錄含連結，無法在 Studio 開啟")
    return expected


def take_path(work_id: str, take: str) -> Path:
    if not TAKE_NAME_RE.fullmatch(take):
        raise ValueError("Invalid take name")
    return project_path(work.run_dir(work_id, take))


def take_names(work_id: str, legacy: bool, *, include_image_first: bool = False) -> list[str]:
    root = project_path(work.ROOT / "runs" if legacy else work.ROOT / "runs" / "works" / work_id)
    if not root.is_dir():
        return []
    prefix = f"{work_id}-" if legacy else ""
    candidates = []
    for item in root.iterdir():
        if not item.name.startswith(prefix):
            continue
        name = item.name.removeprefix(prefix)
        if not TAKE_NAME_RE.fullmatch(name):
            continue
        try:
            run = take_path(work_id, name)
            evidence = run / "timeline.json"
            if include_image_first and not legacy and not evidence.is_file():
                evidence = project_path(run.parent / "image-first" / "request.json")
            if evidence.is_file():
                candidates.append((evidence.parent.stat().st_mtime_ns, name))
        except (OSError, ValueError):
            continue
    return [name for _, name in sorted(candidates, reverse=True)]


def image_path(root: Path, relative: str) -> tuple[Path, str]:
    name = PurePosixPath(relative)
    if not relative or name.is_absolute() or ".." in name.parts or any(char in relative for char in "\\:\x00"):
        raise ValueError("Invalid image path")
    path = (root / name).resolve()
    media_type = IMAGE_TYPES.get(name.suffix.lower())
    if (
        not media_type
        or path.suffix.lower() not in IMAGE_TYPES
        or not path.is_relative_to(root)
        or not path.is_file()
    ):
        raise ValueError("Image is outside this work or take, or does not exist")
    return path, media_type


def is_image(data: bytes, media_type: str) -> bool:
    if media_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if media_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    return data.startswith(b"RIFF") and data[8:12] == b"WEBP"


def media_work_image_url(work_id: str, take: str, relative: str, sha256: str) -> str:
    return f"/media/work/{work_id}/image?" + urlencode({"take": take, "path": relative, "v": sha256})


def still_frame(work_id: str, run: Path, config: dict, take: str, shot_id: str) -> dict | None:
    try:
        info, still = shot_review.evidence(run, config, shot_id)
        relative = still.relative_to(run).as_posix()
        image_path(run, relative)
    except DATA_ERRORS:
        return None
    return {
        "url": media_work_image_url(work_id, take, relative, info["sha256"]),
        "frame": info["frame"],
        "sha256": info["sha256"],
    }


def review_events(run: Path, work_id: str, take: str, shot_id: str) -> list:
    path = shot_review.record_path(run, shot_id)
    if not path.is_file():
        return []
    record = json.loads(path.read_bytes())
    if (record.get("schema"), record.get("work"), record.get("take"), record.get("shot")) != (
        "clapperboard-shot-review/1",
        work_id,
        take,
        shot_id,
    ):
        return []
    return record["events"]


def adopted_takes(work_id: str, take: str, names: list[str], shots: list[dict], current) -> dict[str, list[str]]:
    choices = {shot["id"]: [] for shot in shots}
    for name in names:
        try:
            run = take_path(work_id, name)
            records = [shot for shot in choices if shot_review.record_path(run, shot).is_file()]
            if not records:
                continue
            config = current[1] if name == take and current else shot_review.configuration(run)
        except DATA_ERRORS:
            continue
        for shot in records:
            try:
                if shot_review.accepted(run, config, work_id, name, shot):
                    choices[shot].append(name)
            except DATA_ERRORS:
                continue
    return choices


def translate_assembly_issue(issue) -> str:
    translations = {
        "Adopt the verified pilot frame with shot-review --adopt": "請先採納此鏡的已驗證代表幀。",
        "Shot duration, fps and resolution must match the base cut": "鏡頭時長、幀率與解析度須與基準 take 一致。",
        "Take has no pilot; run pilot first": "此 take 尚未試拍，請先執行 pilot。",
    }
    text = str(issue)
    if match := re.fullmatch(r"Frame (\d+) did not match its verified render evidence", text):
        return f"第 {match[1]} 幀與已驗證的渲染證據不符。"
    return translations.get(text, text)


def subtitle_time(milliseconds: int) -> str:
    seconds, ms = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{ms:03}"


def production_state(work_id: str) -> dict | None:
    path = project_path(work.local_manifest(work_id).with_name("studio-production.json"))
    for attempt in range(5):
        try:
            raw = path.read_bytes()
            break
        except FileNotFoundError:
            return None
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.015)
    job = json.loads(raw)
    if (
        job.get("work") != work_id
        or not isinstance(job.get("take"), str)
        or job.get("stage") not in WORK_STAGES
    ):
        raise ValueError("製片進度檔不符合此作品。請先審閱既有產物。")
    take_path(work_id, job["take"])
    return job


def cli_production_state(work_id: str, take: str) -> dict:
    run = take_path(work_id, take)
    current = work.status(work_id, take)
    state = current["state"]
    if state == "REVIEW_REQUIRED":
        stage = "deliver"
    elif (run / "render.launch.json").is_file() or (run / "image-first.receipt.json").is_file():
        stage = "render"
    elif state == "PILOT_READY" or (run / "pilot_contact.jpg").is_file():
        stage = "review"
    elif state in ("NOT_STARTED", "INCOMPLETE"):
        stage = "pilot"
    else:
        raise ValueError("此 take 沒有可接續的製片階段。")
    return {"work": work_id, "take": take, "stage": stage, "state": "ready"}


def production_audio(work_id: str) -> list[str]:
    source = project_path(work.manifest_path(work_id).parent)
    audio = source / "audio"
    roots = [source]
    if audio.is_dir() and audio.resolve() == audio:
        roots.append(audio)
    return sorted(
        path.relative_to(source).as_posix()
        for root in roots
        for path in root.iterdir()
        if path.suffix.lower() == ".wav" and path.is_file() and path.resolve() == path
    )


def audio_catalog(work_id: str) -> dict[str, tuple[Path, Path | None, Path | None]]:
    """List existing cut versions and conventional preview files for this work."""
    directory = project_path(work.manifest_path(work_id).parent)
    assembly = project_path(work.ROOT / "runs" / "works" / work_id / "assembly")
    candidates = [("work", directory)]
    if assembly.is_dir():
        candidates += [
            (item.name, item)
            for item in sorted(assembly.iterdir(), reverse=True)
            if HEX64_RE.fullmatch(item.name) and item.is_dir() and not item.is_symlink()
        ]
    results = {}

    def existing(root: Path, name: str) -> Path | None:
        path = root / name
        return path if path.resolve() == path and path.is_file() else None

    def preview(root: Path) -> Path | None:
        return next(
            (path for name in ("preview.wav", "audio-preview.wav", "cut-preview.wav") if (path := existing(root, name))),
            None,
        )

    for key, root in candidates:
        if root.resolve() != root:
            continue
        cut = existing(root, "cut.json")
        audio_preview = preview(root)
        versions = root / "cut.edit"
        if versions.is_dir() and versions.resolve() == versions:
            for version in sorted(versions.iterdir(), reverse=True):
                if not HEX64_RE.fullmatch(version.name) or version.resolve() != version:
                    continue
                version_preview = preview(version)
                audio_preview = audio_preview or version_preview
                if film := existing(version, "video.mp4"):
                    results[f"{key}/{version.name}"] = (film, cut, version_preview or film)
        if cut:
            results[f"{key}/cut"] = (cut, None, audio_preview)
        if audio_preview and not cut:
            results[f"{key}/preview"] = (audio_preview, None, audio_preview)
        if film := existing(root, "video.mp4"):
            results[f"{key}/video"] = (film, cut, audio_preview or film)
    return results


def discover_works() -> list[str]:
    """Discover all valid works from both tracked works/ and local runs/works/."""
    candidates: set[str] = set()
    tracked_root = work.ROOT / "works"
    if tracked_root.is_dir():
        try:
            project_path(tracked_root)
            for folder in tracked_root.iterdir():
                wid = folder.name.replace("_", "-")
                if WORK_ID_RE.fullmatch(wid) and folder.is_dir():
                    candidates.add(wid)
        except DATA_ERRORS:
            pass
    local_root = work.ROOT / "runs" / "works"
    if local_root.is_dir():
        try:
            project_path(local_root)
            for folder in local_root.iterdir():
                wid = folder.name
                if WORK_ID_RE.fullmatch(wid) and folder.is_dir():
                    candidates.add(wid)
        except DATA_ERRORS:
            pass
    verified = []
    for wid in sorted(candidates):
        try:
            project_path(work.manifest_path(wid))
            work.manifest(wid)
            verified.append(wid)
        except (*DATA_ERRORS, AttributeError):
            continue
    return verified


def _resolver_label(ready: bool, missing_items, blockers, artifacts, *, ok_label: str) -> str:
    from clapperboard import dependencies

    has_local_variant = any(a.get("source") == "local_variant" for a in (artifacts or {}).values())
    if ready:
        return f"{ok_label}（含本機異版）" if has_local_variant else ok_label
    hints = " ".join(dict.fromkeys(b.get("next_step") or dependencies.setup_hint(b) for b in (blockers or ())))
    if missing_items:
        next_step = dependencies.setup_hint({"code": "model_missing"})
        return f"缺 {len(missing_items)} 個權重。{next_step} {hints}".strip()
    if hints:
        return f"未就緒：{hints}"
    return "未就緒"


def setup_payload(info: dict | None = None) -> dict:
    """Build structured environment, tool, capability, and download readiness payload."""
    from clapperboard import dependencies, tool_paths
    from clapperboard.produce import FFMPEG, FFPROBE

    info = dependencies.status() if info is None else info
    comfy = info.get("comfyui", {"available": False, "path": "", "python": "", "found": [], "install": {}})
    capabilities_raw = info.get("capabilities", {})
    capabilities = {}
    for key, item in capabilities_raw.items():
        pins = list(item.get("setup_downloads", ()))
        ready = item.get("status") == "READY"
        steps = list(
            dict.fromkeys(b.get("next_step") or dependencies.setup_hint(b) for b in item.get("blockers", ()))
        )
        if item.get("missing"):
            steps.append(dependencies.setup_hint({"code": "model_missing"}))
        capabilities[key] = {
            **item,
            "label": SETUP_CAPABILITIES.get(key, key),
            "ready": ready,
            "status_label": _resolver_label(
                ready, item.get("missing"), item.get("blockers"), item.get("model_artifacts"), ok_label="就緒"
            ),
            "steps": steps,
            "download_selection": digest(pins) if pins else None,
            "setup_downloads": [
                {
                    "path": pin["path"],
                    "name": Path(pin["path"]).name,
                    "size": pin["size"],
                    "size_gib": round(pin["size"] / (2**30), 2),
                    "license": pin["license"],
                    "license_url": pin["license_url"],
                }
                for pin in pins
            ],
        }
    profiles = {}
    for name, p in info.get("profiles", {}).items():
        profiles[name] = {
            **p,
            "status_label": _resolver_label(
                bool(p.get("available")),
                p.get("missing_or_invalid"),
                p.get("blockers"),
                p.get("model_artifacts"),
                ok_label="齊全",
            ),
        }
    blender_ok = tool_paths.blender_path().is_file()
    ffmpeg_ok = all(path.is_file() for path in (FFMPEG, FFPROBE))
    analysis_ok = info.get("image_analysis", {}).get("available", True)
    first_film_ready = (
        blender_ok
        and ffmpeg_ok
        and all(capabilities.get(key, {}).get("status") == "READY" for key in FIRST_FILM_CAPABILITIES)
    )
    jobs = {
        "comfyui": comfy.get("install", {"state": "idle"}),
        "models": info.get("download_job", {"state": "idle"}),
        "ffmpeg": info.get("ffmpeg_job", {"state": "idle"}),
        "blender": info.get("blender_job", {"state": "idle"}),
    }
    any_running = any(job.get("state") == "running" for job in jobs.values())
    return {
        "ready_for_first_film": first_film_ready,
        "any_job_running": any_running,
        "tools": {
            "blender": {"available": blender_ok, "path": str(tool_paths.blender_path())},
            "ffmpeg": {"available": ffmpeg_ok, "path": str(FFMPEG)},
            "image_analysis": info.get("image_analysis", {"available": analysis_ok}),
        },
        "comfyui": comfy,
        "tela": info.get("tela", {"installed": False, "modes": {}}),
        "hardware": info.get("hardware", {}),
        "models_root": info.get("models_root", ""),
        "model_folder_choices": info.get("model_folder_choices", []),
        "capabilities": capabilities,
        "profiles": profiles,
        "downloads": info.get("downloads", {}),
        "jobs": jobs,
    }


def _delivery_summary_entry(row: dict) -> dict:
    outputs = {}
    for kind, item in row.get("outputs", {}).items():
        outputs[kind] = {
            "available": bool(item.get("available")),
            "sha256": item.get("sha256"),
            "size_bytes": item.get("size_bytes", item.get("size")),
        }
    video_ok = outputs.get("video", {}).get("available", False)
    cover_output = outputs.get("cover")
    cover_ok = bool(cover_output and cover_output.get("available"))
    can_review = row["state"] == "COMPLETED" and all(item["available"] for item in outputs.values())
    return {
        "id": row["id"],
        "work": row["work"],
        "job_id": row["job_id"],
        "created_at": row["created_at"],
        "state": row["state"],
        "first_error": row.get("first_error"),
        "integrity_errors": row.get("integrity_errors", []),
        "technical_qc": row.get("technical_qc", {}),
        "acceptance": row.get("acceptance", {"status": "UNVERIFIED"}),
        "history": row.get("history", []),
        "latest_attempt": row.get("latest_attempt"),
        "audio_check_status": row.get("audio_check_status"),
        "audio_check": row.get("audio_check"),
        "audio_check_error": row.get("audio_check_error"),
        "outputs": outputs,
        "can_review": can_review,
        "video_url": f"/media/delivery/{row['id']}/video" if video_ok else None,
        "download_url": f"/media/delivery/{row['id']}/video?download=1" if video_ok else None,
        "cover_url": f"/media/delivery/{row['id']}/cover" if cover_ok else None,
    }


def deliveries_payload(work_id: str | None = None) -> list[dict]:
    from clapperboard import delivery

    if work_id is not None and not re.fullmatch(delivery.WORK, work_id):
        raise ValueError("作品識別名稱不正確")
    return [_delivery_summary_entry(row) for row in delivery.catalog(work_id)]


def delivery_detail_payload(checksum: str, *, measure_audio: bool = False, scoped_work_id: str | None = None) -> dict:
    from clapperboard import delivery

    row = delivery.find(checksum)
    if scoped_work_id is not None and row["work"] != scoped_work_id:
        raise ValueError("查無此作品的交付")
    row = delivery.with_audio(row, force=measure_audio)
    return _delivery_summary_entry(row)


def _resumable_takes(work_id: str, takes: list[str]) -> list[dict]:
    items = []
    for take in takes:
        try:
            existing = cli_production_state(work_id, take)
            items.append({
                "take": take,
                "stage": existing["stage"],
                "stage_label": PRODUCTION_LABELS[existing["stage"]],
            })
        except DATA_ERRORS:
            continue
    return items


def _take_summary(work_id: str, take: str, spec: dict) -> dict:
    summary = {"name": take, "render_state": "UNKNOWN", "frames_progress": None, "adopted_count": 0, "shots_count": 0}
    try:
        run = take_path(work_id, take)
        config = shot_review.configuration(run)
        shots = config["plugins"]["renderer"]["shots"]
        summary["shots_count"] = len(shots)
        adopted = 0
        for shot in shots:
            try:
                if shot_review.accepted(run, config, work_id, take, shot["id"]):
                    adopted += 1
            except DATA_ERRORS:
                pass
        summary["adopted_count"] = adopted
        st = work.status(work_id, take, storyboard_config=config)
        summary["render_state"] = st.get("state", "UNKNOWN")
        summary["frames_progress"] = (st.get("progress") or {}).get("frames")
    except DATA_ERRORS:
        try:
            st = work.status(work_id, take)
            summary["render_state"] = st.get("state", "UNKNOWN")
            summary["frames_progress"] = (st.get("progress") or {}).get("frames")
        except DATA_ERRORS:
            pass
    return summary


def works_list_payload(active_jobs: dict, *, scoped_work_id: str | None = None) -> list[dict]:
    """Build lobby summary cards for all discovered works (or a single scoped work)."""
    work_ids = [scoped_work_id] if scoped_work_id else discover_works()
    items = []
    for wid in work_ids:
        try:
            project_path(work.manifest_path(wid))
            spec = work.manifest(wid)
        except (*DATA_ERRORS, AttributeError):
            continue
        legacy = spec.get("production", {}).get("legacy_flat_runs", False)
        takes = take_names(wid, legacy)
        all_takes = take_names(wid, legacy, include_image_first=True)
        latest_take = takes[0] if takes else None
        shots_count = 0
        adopted_count = 0
        poster_url = None
        if latest_take:
            try:
                run = take_path(wid, latest_take)
                config = shot_review.configuration(run)
                shots = config["plugins"]["renderer"]["shots"]
                shots_count = len(shots)
                for shot in shots:
                    try:
                        if shot_review.accepted(run, config, wid, latest_take, shot["id"]):
                            adopted_count += 1
                    except DATA_ERRORS:
                        pass
                    if poster_url is None:
                        st = still_frame(wid, run, config, latest_take, shot["id"])
                        if st:
                            poster_url = st["url"]
            except DATA_ERRORS:
                pass
        if shots_count == 0:
            try:
                directory = project_path(work.manifest_path(wid).parent)
                sb_path = directory / spec["production"].get("storyboard", "storyboard.json")
                if sb_path.resolve().is_relative_to(directory) and sb_path.is_file():
                    shots_count = len(json.loads(sb_path.read_bytes()).get("shots", []))
            except DATA_ERRORS:
                pass
        deliveries = []
        try:
            deliveries = deliveries_payload(wid)
        except DATA_ERRORS:
            pass
        latest_delivery = deliveries[0] if deliveries else None
        if latest_delivery and latest_delivery.get("cover_url"):
            poster_url = latest_delivery["cover_url"]
        live_job = active_jobs.get(wid)
        persisted_job = None
        try:
            persisted_job = production_state(wid)
        except DATA_ERRORS:
            pass
        job = live_job or persisted_job
        active = bool(live_job and live_job.get("state") == "running")
        locked = spec["locked"]
        duration = locked["frames"] / locked["fps"]
        try:
            provider = director_providers.selection(spec).get("provider", "local-qwen4-basalt")
        except DATA_ERRORS:
            provider = (spec.get("director") or {}).get("provider", "unknown")
        if latest_delivery and latest_delivery["acceptance"].get("status") == "ACCEPTED":
            stage_summary = "accepted"
        elif latest_delivery and latest_delivery["state"] == "COMPLETED":
            stage_summary = "delivered"
        elif shots_count > 0 and adopted_count == shots_count:
            stage_summary = "assemble"
        elif latest_take:
            stage_summary = "review"
        elif shots_count > 0:
            stage_summary = "pilot"
        else:
            stage_summary = "direct"
        audio_tracks = []
        try:
            audio_tracks = production_audio(wid)
        except DATA_ERRORS:
            pass
        items.append({
            "work_id": wid,
            "title": spec.get("title") or wid,
            "premise": spec.get("premise", ""),
            "locked": locked,
            "duration_seconds": duration,
            "director_provider": provider,
            "takes_count": len(takes),
            "latest_take": latest_take,
            "shots_count": shots_count,
            "adopted_count": adopted_count,
            "poster_url": poster_url,
            "stage_summary": stage_summary,
            "job": job,
            "active": active,
            "resumable_takes": _resumable_takes(wid, all_takes) if not active else [],
            "audio_tracks": audio_tracks,
            "latest_delivery": latest_delivery,
        })
    return items


def shot_payload(
    work_id: str,
    shot: dict,
    description: str,
    current,
    previous,
    take: str,
    compare: str,
    fps: int,
    adopted_takes_list: list[str],
) -> dict:
    shot_id = shot["id"]
    after = None
    before = None
    events = []
    locked = False
    accepted = None
    diagnostics = {"warnings": [], "reference_motion": None, "character_consistency": [], "checked_at": None, "error": None}
    if current:
        run, config = current
        after = still_frame(work_id, run, config, take, shot_id)
        if previous:
            before = still_frame(work_id, *previous, compare, shot_id)
        try:
            shot_review.assert_unlocked(work_id, shot_id, shot.get("plan_sha256"))
        except ProduceError:
            locked = True
        try:
            accepted = shot_review.accepted(run, config, work_id, take, shot_id)
            events = review_events(run, work_id, take, shot_id)
            if after:
                diag = shot_review.shot_diagnostics(run, config, shot_id)
                diagnostics["warnings"] = list(diag.get("warnings", []))
                if ref := diag.get("reference_motion"):
                    review = ref["vision"]
                    diagnostics["reference_motion"] = {
                        "valid_pairs": ref["analysis"]["valid_pairs"],
                        "status": review["status"],
                        "summary": review["result"]["summary"] if review["status"] == "REVIEWED" else "未經視覺模型判讀",
                    }
                diagnostics["character_consistency"] = list(diag.get("character_consistency", []))
                diagnostics["checked_at"] = utc_stamp()
        except DATA_ERRORS as exc:
            accepted = None
            diagnostics["error"] = str(exc)
    if not current:
        from clapperboard import character_consistency

        try:
            candidate = character_consistency.candidate_report(work_id, shot_id)
            if candidate:
                diagnostics["character_consistency"] = list(candidate["character_consistency"])
                diagnostics["usage"] = candidate.get("usage")
                diagnostics["checked_at"] = utc_stamp()
        except DATA_ERRORS as exc:
            diagnostics["error"] = str(exc)
    start, end = shot.get("start_frame"), shot.get("end_frame")
    duration_seconds = None
    if type(start) is int and type(end) is int and 0 <= start <= end and fps > 0:
        duration_seconds = round((end + 1 - start) / fps, 3)
    return {
        "id": shot_id,
        "description": description,
        "start_frame": start,
        "end_frame": end,
        "duration_seconds": duration_seconds,
        "current_still": after,
        "compare_still": before,
        "locked": locked,
        "accepted": accepted,
        "events": events,
        "adopted_takes": adopted_takes_list,
        "diagnostics": diagnostics,
    }


def _art_review_payload(work_id: str, art_take: str | None) -> dict:
    entries = plan_fit.review_receipt_history(work_id, art_take)
    result = {"history": entries, "packet": None, "error": None}
    try:
        packet = plan_fit.user_review(work_id, art_take)
    except DATA_ERRORS as exc:
        result["error"] = str(exc)
        return result
    if packet is None:
        return result
    images = {}
    for item, meta in packet["images"].items():
        anchor = packet["anchors"].get(item, {})
        images[item] = {
            "item": item,
            "name": anchor.get("name", "擬合試拍對照表"),
            "description": anchor.get("description", ""),
            "url": f"/media/work/{work_id}/art-review?" + urlencode({
                "take": packet["take"],
                "item": item,
                "evidence": packet["evidence_sha256"],
            }),
            "sha256": meta.get("sha256"),
        }
    result["packet"] = {
        "take": packet["take"],
        "evidence_sha256": packet["evidence_sha256"],
        "shots": packet["shots"],
        "adjustments": packet["adjustments"],
        "images": images,
        "decisions": packet["decisions"],
    }
    return result


def _assets_payload(work_id: str) -> list[dict]:
    records = mesh.assets(work_id)
    if not records:
        return []
    by_id = {asset["id"]: asset for asset in records}
    items = []
    for asset in records:
        asset_id = asset["id"]
        preview_url = f"/media/work/{work_id}/asset?" + urlencode({"id": asset_id}) if asset.get("preview") else None
        source_id = asset.get("source_id")
        source = by_id.get(source_id) if isinstance(source_id, str) else None
        source_preview_url = None
        if preview_url and source and source is not asset and source.get("preview"):
            source_preview_url = f"/media/work/{work_id}/asset?" + urlencode({"id": source["id"]})
        items.append({
            "id": asset_id,
            "state": asset["state"],
            "state_label": ASSET_STATES.get(asset["state"], asset["state"]),
            "preview_url": preview_url,
            "source_id": source_id if isinstance(source_id, str) else None,
            "source_preview_url": source_preview_url,
        })
    return items


def _director_payload(work_id: str, spec: dict) -> dict:
    payload = {
        "editable": True,
        "provider": None,
        "available_providers": director_providers.available_names(),
        "delegates": {},
        "auxiliary_providers": [],
        "basalt_delegatable": sorted(director_providers.BASALT_DELEGATABLE),
        "delegate_labels": DELEGATE_LABELS,
        "consult_tasks": CONSULT_TASKS,
        "basalt_status": None,
        "recent_consults": [],
        "error": None,
        "result": None,
        "fallback": None,
        "receipt": None,
    }
    provenance = spec.get("director_provenance") or {}
    payload["result"] = provenance.get("result")
    receipt_ref = provenance.get("receipt")
    if isinstance(receipt_ref, dict) and isinstance(receipt_ref.get("path"), str):
        payload["receipt"] = {"path": receipt_ref["path"], "sha256": receipt_ref.get("sha256")}
        try:
            receipt_path = project_path(Path(receipt_ref["path"]))
            raw = receipt_path.read_bytes()
            if receipt_ref.get("sha256") and hashlib.sha256(raw).hexdigest() != receipt_ref["sha256"]:
                raise ValueError("Direction receipt changed")
            record = json.loads(raw)
            payload["result"] = record.get("status", payload["result"])
            fallback = record.get("fallback")
            payload["fallback"] = fallback if isinstance(fallback, dict) else None
        except DATA_ERRORS:
            payload["fallback"] = None
    try:
        direction = director_providers.selection(spec)
        assigned = {
            task: delegate["provider"]
            for delegate in direction.get("delegates", [])
            for task in delegate["tasks"]
        }
        aux = [
            name
            for name in payload["available_providers"]
            if name != direction["provider"] and not director_providers.is_antigravity(direction, name)
        ]
        payload["provider"] = direction["provider"]
        payload["delegates"] = {task: assigned.get(task, "") for task in sorted(director_providers.DELEGATABLE)}
        payload["auxiliary_providers"] = aux
    except director_providers.ProviderPolicyError as exc:
        payload["editable"] = False
        payload["error"] = str(exc)
    try:
        session = director_providers.Session(spec)
        if session.current["provider"] == director_providers.BASALT:
            latest = None
            for row in director_receipts.for_tasks(work_id, "direct", "scene_plan"):
                source = row.get("context") if row["status"] == "pending" else row["report"].get("director")
                provider = source.get("provider") if isinstance(source, dict) else None
                if isinstance(provider, dict) and provider.get("name") == director_providers.BASALT:
                    latest = row
                    break
            published = spec.get("director_provenance", {})
            if latest is not None and latest["status"] == "pending":
                evidence = latest["context"]
                details = " · ".join(str(v) for v in (evidence.get("stage"), evidence.get("failure")) if v)
                payload["basalt_status"] = {
                    "state": "pending",
                    "label": f"分鏡待續 · {details or latest['reason']}",
                    "key": latest["key"],
                }
            elif published.get("result") == "OK" and (published.get("provider") or {}).get("name") == director_providers.BASALT:
                payload["basalt_status"] = {"state": "built", "label": "本機分鏡已建景"}
            elif latest is not None:
                payload["basalt_status"] = {"state": "planned", "label": "本機分鏡已通過計畫驗證，等待建景"}
            else:
                payload["basalt_status"] = {"state": "empty", "label": "此作品尚無本機分鏡收據"}
        for row in director_receipts.for_tasks(work_id, *CONSULT_TASKS):
            if row["status"] == "completed" and not row["report"].get("advisory_only"):
                payload["recent_consults"].append({
                    "key": row["key"],
                    "task": row["task"],
                    "task_label": CONSULT_TASKS.get(row["task"], row["task"]),
                    "answer": row["plan"].get("answer", ""),
                    "updated_at": row["updated_at"],
                })
            if len(payload["recent_consults"]) >= 6:
                break
    except DATA_ERRORS:
        pass
    return payload


def _external_payload(work_id: str, spec: dict) -> dict:
    try:
        status = external_budget.status(work_id)
        backend = external_budget.visual_backend(spec)
    except DATA_ERRORS as exc:
        return {"available": False, "error": str(exc), "backend": "local", "providers": {}}
    providers = {}
    for key, name, data in (
        ("deepseek", "DeepSeek", "提示詞、作品文字及該模型支援的參考影像"),
        ("comfy-cloud", "Comfy Cloud", "提示詞、工作流程與提交所需的參考素材"),
    ):
        entry = status[key]
        providers[key] = {
            **entry,
            "label": name,
            "data_description": data,
            "note": (
                "等待 Comfy Cloud 支援可驗證的單次費用上限。雲端提交目前停用。"
                if key == "comfy-cloud"
                else "用量依供應者回報的 token 與尖峰費率估算。"
            ),
        }
    return {"available": True, "error": None, "backend": backend, "providers": providers}


def _subtitles_payload(directory: Path, locked: dict, cut_path: Path | None) -> dict:
    result = {"detected": False, "filename": None, "sha256": None, "modes": [], "attachment": "", "cues": [], "error": None}
    try:
        entry = json.loads(cut_path.read_bytes()).get("subtitles") if cut_path else None
        source = subtitles.discover(directory, entry.get("source") if entry else None)
        if source is None:
            return result
        if not source.is_relative_to(directory):
            raise ValueError("字幕來源超出作品資料夾。")
        track = subtitles.load(source, locked["fps"], locked["frames"])
        modes = []
        if entry:
            if entry["sha256"] != track.sha256:
                raise ValueError("字幕已變更，與所選剪輯表的雜湊不符。")
            modes = [label for key, label in (("sidecar", "外掛"), ("soft", "軟字幕"), ("burn_in", "燒錄")) if entry.get(key) is True]
            attachment = "所選剪輯表 · " + ("／".join(modes) if modes else "未指定輸出模式")
        else:
            attachment = "已偵測來源 · 尚未選取含字幕的剪輯表"
        result.update({
            "detected": True,
            "filename": source.name,
            "sha256": track.sha256,
            "modes": modes,
            "attachment": attachment,
            "cues": [
                {
                    "index": cue.index,
                    "start_ms": cue.start_ms,
                    "end_ms": cue.end_ms,
                    "start_tc": subtitle_time(cue.start_ms),
                    "end_tc": subtitle_time(cue.end_ms),
                    "text": cue.text,
                }
                for cue in track.cues
            ],
        })
    except DATA_ERRORS as exc:
        result["error"] = str(exc)
    return result


def _assembly_payload(
    work_id: str,
    take: str,
    choices: dict[str, list[str]],
    selected: dict[str, str],
    *,
    music: str | None = None,
    sound_run: str | None = None,
    dialogue: str | None = None,
    duck: bool = False,
    subtitles_src: str | None = None,
    subtitle_soft: bool = False,
    subtitle_burn: bool = False,
) -> dict:
    try:
        report, _, _ = (
            assemble.prepare_shots(
                work_id,
                take,
                music,
                dialogue,
                shot_takes=selected,
                duck=duck,
                sound_run=sound_run,
                subtitles=subtitles_src,
                subtitle_soft=subtitle_soft,
                subtitle_burn=subtitle_burn,
            )
            if take
            else assemble.prepare(work_id)
        )
        rows = []
        for row in report["shots"]:
            gaps = row.get("issues", []) or ([row["issue"]] if row.get("issue") else [])
            status = row["status"]
            rows.append({
                "id": row.get("id") or "",
                "take": row.get("take") or "",
                "status": status,
                "status_label": STATUS.get(status, status),
                "range": row.get("range"),
                "issues": [translate_assembly_issue(gap) for gap in gaps],
                "reviewer": row.get("reviewer"),
            })
        total_frames = max((r["range"]["out"] for r in rows if r.get("range")), default=0)
        ready = bool(report["ready"])
        issues = [translate_assembly_issue(item) for item in report.get("issues", [])]
        audio_tracks = report.get("audio_tracks") or []
        subtitles_meta = report.get("subtitles")
        motion_graphic = report.get("motion_graphic")
        error = None
    except DATA_ERRORS as exc:
        ready = False
        rows = []
        issues = [str(exc)]
        total_frames = 0
        audio_tracks = []
        subtitles_meta = None
        motion_graphic = None
        error = str(exc)

    cli_command = ""
    if take:
        overrides = "".join(f" --shot-take {shot}={name}" for shot, name in selected.items())
        if music:
            overrides += f" --music {music}"
        if sound_run:
            overrides += f" --sound {sound_run}"
        if dialogue:
            overrides += f" --dialogue {dialogue}"
        if duck:
            overrides += " --duck"
        if subtitles_src:
            overrides += f" --subtitles {subtitles_src}"
        if subtitle_soft:
            overrides += " --subtitle-soft"
        if subtitle_burn:
            overrides += " --subtitle-burn"
        cli_command = f"python -m clapperboard assemble {work_id} --take {take}{overrides}"
    return {
        "ready": ready,
        "shots": rows,
        "issues": issues,
        "total_frames": total_frames,
        "audio_tracks": audio_tracks,
        "subtitles": subtitles_meta,
        "motion_graphic": motion_graphic,
        "selected_takes": selected,
        "adopted_choices": choices,
        "cli_command": cli_command,
        "error": error,
    }


def _pipeline_stages(
    *,
    has_storyboard: bool,
    shots_count: int,
    adopted_count: int,
    render_state: str | None,
    assembly: dict,
    deliveries: list[dict],
    live_job: dict | None,
) -> list[dict]:
    active_stage = live_job.get("stage") if live_job and live_job.get("state") == "running" else None
    has_delivery = any(d["state"] == "COMPLETED" for d in deliveries)
    accepted_delivery = any(d["acceptance"].get("status") == "ACCEPTED" for d in deliveries)
    assembly_ready = bool(assembly.get("ready"))
    rendered = render_state == "REVIEW_REQUIRED" or any(
        row.get("status") == "APPROVED" for row in assembly.get("shots", ())
    )

    def state_for(stage_ids: tuple[str, ...], done: bool, ready: bool) -> str:
        if active_stage in stage_ids or ("render" in stage_ids and render_state in ("RUNNING", "QUEUED")):
            return "active"
        if done:
            return "done"
        if ready:
            return "ready"
        return "pending"

    return [
        {
            "id": "direct",
            "index": "01",
            "label": "劇本與分鏡",
            "status": state_for(("direct",), has_storyboard and shots_count > 0, True),
            "summary": f"{shots_count} 鏡" if shots_count else "待規劃",
        },
        {
            "id": "review",
            "index": "02",
            "label": "試拍與審閱",
            "status": state_for(("pilot", "review"), shots_count > 0 and adopted_count == shots_count, has_storyboard),
            "summary": f"{adopted_count}/{shots_count} 已採納" if shots_count else "尚無試拍",
        },
        {
            "id": "render",
            "index": "03",
            "label": "正式渲染",
            "status": state_for(("render",), rendered or has_delivery, adopted_count > 0),
            "summary": "已完成" if rendered else (render_state or "待啟動"),
        },
        {
            "id": "assemble",
            "index": "04",
            "label": "組片與混音",
            "status": state_for(("assemble",), assembly_ready or has_delivery, rendered),
            "summary": "可輸出 MP4" if assembly_ready else "檢視缺口",
        },
        {
            "id": "deliver",
            "index": "05",
            "label": "成片交付",
            "status": state_for(("deliver",), accepted_delivery, has_delivery),
            "summary": "已驗收" if accepted_delivery else (f"{len(deliveries)} 版成片" if deliveries else "尚無成片"),
        },
    ]


def work_payload(
    work_id: str,
    *,
    take: str | None = None,
    compare: str | None = None,
    shot_takes: dict[str, str] | None = None,
    art_take: str | None = None,
    active_job: dict | None = None,
) -> dict:
    """Build complete filmmaker workspace payload for one work."""
    directory = project_path(work.manifest_path(work_id).parent)
    spec = work.manifest(work_id)
    legacy = spec.get("production", {}).get("legacy_flat_runs", False)
    takes = take_names(work_id, legacy)
    all_takes = take_names(work_id, legacy, include_image_first=True)
    active_take = take if take is not None else (takes[0] if takes else "")
    if active_take and active_take not in takes:
        raise ValueError("找不到選取的 take")
    other = [name for name in takes if name != active_take]
    earlier = takes[takes.index(active_take) + 1:] if active_take else []
    compare_take = compare if compare is not None else (earlier[0] if earlier else "")
    if compare_take and compare_take not in other:
        compare_take = ""

    current = previous = None
    warning = None
    storyboard = directory / spec["production"].get("storyboard", "storyboard.json")
    if active_take:
        try:
            run = take_path(work_id, active_take)
            config = shot_review.configuration(run)
            current = run, config
            pinned = config["plugins"]["renderer"].get("storyboard", {})
            if pinned.get("path"):
                pinned_path = Path(pinned["path"])
                if pinned_path.resolve().is_relative_to(directory):
                    storyboard = pinned_path
                elif (
                    not storyboard.resolve().is_relative_to(directory)
                    or not storyboard.is_file()
                    or hashlib.sha256(storyboard.read_bytes()).hexdigest() != pinned.get("sha256")
                ):
                    storyboard = pinned_path
        except DATA_ERRORS as exc:
            warning = str(exc)
    if compare_take:
        try:
            run = take_path(work_id, compare_take)
            previous = run, shot_review.configuration(run)
        except DATA_ERRORS as exc:
            warning = f"{warning}；{compare_take} · {exc}" if warning else f"{compare_take} · {exc}"

    board = []
    if storyboard.resolve().is_relative_to(directory) and storyboard.is_file():
        board = json.loads(storyboard.read_bytes()).get("shots", [])
    descriptions = {shot["id"]: shot.get("description", "") for shot in board}
    shots = current[1]["plugins"]["renderer"]["shots"] if current else board
    selected = {
        shot["id"]: val
        for shot in shots
        if current and TAKE_NAME_RE.fullmatch(shot["id"]) and (val := (shot_takes or {}).get(shot["id"])) in other
    }
    choices = adopted_takes(work_id, active_take, takes, shots, current) if current else {}
    locked = spec["locked"]
    fps = current[1]["settings"]["fps"] if current else locked["fps"]
    shot_views = [
        shot_payload(
            work_id,
            shot,
            descriptions.get(shot["id"], shot.get("description", "")),
            current,
            previous,
            active_take,
            compare_take,
            fps,
            choices.get(shot["id"], []),
        )
        for shot in shots
    ]

    render_status = None
    if active_take:
        try:
            render_status = work.status(work_id, active_take, storyboard_config=current[1] if current else None)
        except DATA_ERRORS as exc:
            render_status = {"state": "ERROR", "first_error": str(exc)}

    persisted_job = None
    try:
        persisted_job = production_state(work_id)
    except DATA_ERRORS:
        pass
    job = active_job or persisted_job

    assembly = _assembly_payload(work_id, active_take, choices, selected)
    catalog = audio_catalog(work_id)
    audio_catalog_items = []
    for key, (path, cut, player) in catalog.items():
        version, edition = key.split("/")
        label = f"{path.name} · {version[:10]}"
        if len(edition) == 64:
            label += f" / {edition[:8]}"
        audio_catalog_items.append({
            "key": key,
            "name": path.name,
            "label": label,
            "has_preview": player is not None,
            "preview_url": f"/media/work/{work_id}/audio?" + urlencode({"audio": key}) if player else None,
        })

    from clapperboard import sound

    sound_runs = sound.list_runs(work_id)
    audio_tracks = production_audio(work_id)
    subs = _subtitles_payload(directory, locked, None)
    deliveries = deliveries_payload(work_id)
    adopted_count = sum(1 for item in shot_views if item["accepted"] is not None)
    has_storyboard = work.renderer_name(spec) == "blender-storyboard" or len(board) > 0
    pipeline = _pipeline_stages(
        has_storyboard=has_storyboard,
        shots_count=len(shot_views),
        adopted_count=adopted_count,
        render_state=(render_status or {}).get("state"),
        assembly=assembly,
        deliveries=deliveries,
        live_job=active_job,
    )

    return {
        "work_id": work_id,
        "spec": {
            "title": spec.get("title") or work_id,
            "premise": spec.get("premise", ""),
            "locked": locked,
            "duration_seconds": locked["frames"] / locked["fps"],
            "renderer": work.renderer_name(spec),
            "has_storyboard": has_storyboard,
            "revision": spec.get("revision"),
        },
        "takes": [_take_summary(work_id, name, spec) for name in takes],
        "active_take": active_take,
        "compare_take": compare_take,
        "warning": warning,
        "shots": shot_views,
        "pipeline": pipeline,
        "render_status": render_status,
        "job": job,
        "resumable_takes": _resumable_takes(work_id, all_takes),
        "assembly": assembly,
        "audio_tracks": audio_tracks,
        "sound_runs": sound_runs,
        "audio_catalog": audio_catalog_items,
        "audio_targets": {"lufs_min": audio_check.TARGET[0], "lufs_max": audio_check.TARGET[1], "peak_max": audio_check.TARGET[2]},
        "subtitles": subs,
        "art_review": _art_review_payload(work_id, art_take),
        "assets": _assets_payload(work_id),
        "director": _director_payload(work_id, spec),
        "external": _external_payload(work_id, spec),
        "deliveries": deliveries,
    }


def work_status_payload(work_id: str, take: str | None = None, *, active_job: dict | None = None) -> dict:
    """Fast polling payload for live production/render status without rebuilding heavy panels."""
    spec = work.manifest(work_id)
    legacy = spec.get("production", {}).get("legacy_flat_runs", False)
    takes = take_names(work_id, legacy)
    active_take = take or (active_job or {}).get("take") or (takes[0] if takes else "")
    render_status = None
    if active_take:
        try:
            render_status = work.status(work_id, active_take)
        except DATA_ERRORS as exc:
            render_status = {"state": "ERROR", "first_error": str(exc)}
    persisted_job = None
    try:
        persisted_job = production_state(work_id)
    except DATA_ERRORS:
        pass
    return {
        "work_id": work_id,
        "take": active_take,
        "job": active_job or persisted_job,
        "render_status": render_status,
    }


# ── Persistent theater ───────────────────────────────────────────────────────

THEATER_KINDS = {
    "world": "劇場", "scene": "場景", "character": "角色", "object": "物件",
    "material": "材質", "state": "物件狀態", "event": "敘事事件",
    "timeline": "剪輯時間", "shot": "鏡頭", "art": "美術方向", "anchor": "定錨",
    "plan": "場景計畫", "review": "鏡頭品質", "acceptance": "交付驗收",
}


def _theater_frame(value) -> int | None:
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    if not re.fullmatch(r"[0-9]{1,9}", text):
        raise ValueError("幀號必須是非負整數")
    return int(text)


def _theater_relation(ref: str, work_id: str) -> bool:
    from clapperboard import context_refs

    try:
        kind, parts, _ = context_refs.split(ref)
    except ValueError:
        return False
    return kind in THEATER_KINDS and parts[0] == work_id


def _theater_detail(work_id: str, ref: str, kind: str, frame: int | None) -> dict:
    from clapperboard import context_refs, theater

    record = theater.read(ref, frame=frame) if kind == "state" else theater.read(ref)
    authority = context_refs.resolve(ref) if kind != "state" else record
    status = record["status"]
    if status == "OK" and authority["status"] != "OK":
        status = authority["status"]
    if status == "OK" and record.get("sha256") != authority.get("sha256"):
        status = "STALE"
    return {
        "ref": ref,
        "status": status,
        "sha256": authority.get("sha256"),
        "field": authority.get("field") or "/",
        "value": record.get("value") if status == "OK" else None,
        "relations": [
            target
            for target in record.get("relations", authority.get("relations", ()))
            if _theater_relation(target, work_id)
        ],
    }


def _theater_saved_snapshots(work_id: str) -> list[dict]:
    """List stored snapshot receipts and verify each plan checksum before offering it."""
    from clapperboard import scene_plan, theater

    rows = []
    for receipt in director_receipts.for_tasks(work_id, theater.SNAPSHOT):
        plan = receipt.get("plan")
        valid = (
            isinstance(plan, dict)
            and isinstance(plan.get("sha256"), str)
            and bool(HEX64_RE.fullmatch(plan["sha256"]))
            and scene_plan.checksum({key: value for key, value in plan.items() if key != "sha256"})
            == plan["sha256"]
        )
        rows.append({
            "sha256": plan.get("sha256") if isinstance(plan, dict) else None,
            "receipt": receipt.get("key"),
            "saved_at": receipt.get("updated_at"),
            "frame": plan.get("frame") if isinstance(plan, dict) else None,
            "take": plan.get("take") if isinstance(plan, dict) else None,
            "source_fingerprint": plan.get("source_fingerprint") if isinstance(plan, dict) else None,
            "integrity": "OK" if valid else "FAILED",
        })
    return rows


def theater_payload(work_id: str, params: dict) -> dict:
    """Read the current theater index, search it, and resolve one scoped reference."""
    from clapperboard import context_refs, theater

    frame = _theater_frame(params.get("frame"))
    query = str(params.get("q", "")).strip()
    kind = str(params.get("kind", "")).strip()
    ref = str(params.get("ref", "")).strip()
    if len(query) > 160 or len(ref) > 512 or (kind and kind not in THEATER_KINDS):
        raise ValueError("劇場索引查詢格式不正確")
    detail_kind = None
    if ref:
        detail_kind, parts, _ = context_refs.split(ref)
        if detail_kind not in THEATER_KINDS or parts[0] != work_id:
            raise ValueError("僅可查詢目前作品的劇場引用")
    before = str(params.get("before", "")).strip()
    after = str(params.get("after", "")).strip()
    if (after and not before) or any(not HEX64_RE.fullmatch(item) for item in (before, after) if item):
        raise ValueError("版本比較需要已保存快照的完整 SHA-256")

    whole = theater.snapshot(work_id)
    current = theater.snapshot(work_id, frame) if frame is not None else whole
    entries = current["entries"]
    result = {
        "work_id": work_id,
        "kinds": THEATER_KINDS,
        "frame": frame,
        "base": whole["sha256"],
        "snapshot": {key: value for key, value in current.items() if key != "entries"},
        "entries": [
            {"ref": key, **entries[key]}
            for key in sorted(entries)
        ],
        "saved_snapshots": _theater_saved_snapshots(work_id),
        "search": [],
        "detail": None,
        "diff": None,
    }
    if query or kind:
        found = theater.search(work_id, query=query, kind=kind or None, limit=50)
        result["search"] = [row for row in found if row["kind"] in THEATER_KINDS]
    if ref:
        result["detail"] = _theater_detail(work_id, ref, detail_kind, frame)
    if before:
        result["diff"] = theater.diff(work_id, before, after or None)
    return result


def theater_diff(work_id: str, payload: dict) -> dict:
    """Compare saved snapshots without writing a new one."""
    from clapperboard import theater

    if set(payload) - {"token", "before", "after"}:
        raise ValueError("劇場比較不接受其他欄位")
    before = str(payload.get("before", "")).strip()
    after = str(payload.get("after", "")).strip()
    if not HEX64_RE.fullmatch(before) or (after and not HEX64_RE.fullmatch(after)):
        raise ValueError("版本比較需要已保存快照的完整 SHA-256")
    return {"diff": theater.diff(work_id, before, after or None)}


def theater_save_snapshot(work_id: str, payload: dict) -> dict:
    """Persist the whole theater snapshot after an explicit token-guarded request."""
    from clapperboard import theater

    if set(payload) - {"token"}:
        raise ValueError("劇場快照不接受其他欄位")
    saved = theater.snapshot(work_id, save=True)
    receipt = saved.pop("receipt", None)
    return {"snapshot": saved, "receipt": receipt}


# ── ComfyUI workflow ─────────────────────────────────────────────────────────
WORKFLOW_TARGETS = {"local": "本機 ComfyUI", "comfy-cloud": "Comfy Cloud"}
WORKFLOW_OPERATIONS = {
    "add": "新增節點",
    "delete": "刪除節點",
    "replace": "取代節點",
    "set": "設定輸入",
    "unset": "移除輸入",
    "connect": "連接節點",
}


def workflow_target(work_id: str, target: str | None = None) -> str:
    from clapperboard import external_budget

    resolved = target or external_budget.visual_backend(work.manifest(work_id))
    if resolved not in WORKFLOW_TARGETS:
        raise ValueError("請選擇本機 ComfyUI 或 Comfy Cloud。")
    return resolved


def workflow_catalog(work_id: str, target: str, classes=None):
    from clapperboard import workflow_commands

    backend = "cloud" if target == "comfy-cloud" else "local"
    local_url = os.environ.get("CLAPPERBOARD_COMFY_URL") if backend == "local" else None
    return workflow_commands.read_object_info(
        backend, local_url, work_id=work_id, classes=sorted(classes) if classes is not None else None
    )


def _workflow_json(value, kind, label: str):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ValueError(f"{label} 的 JSON 格式不正確。") from exc
    if not isinstance(value, kind):
        raise ValueError(f"{label} 的 JSON 類型不符。")
    return value


def _workflow_operations(payload: dict):
    operation = str(payload.get("operation", ""))
    if operation == "import":
        return _workflow_json(payload.get("graph", ""), dict, "工作流"), []
    if operation == "batch":
        operations = _workflow_json(payload.get("operations", ""), list, "操作清單")
        if not operations or any(not isinstance(item, dict) for item in operations):
            raise ValueError("操作清單需包含至少一項操作物件。")
        return None, operations
    if operation not in WORKFLOW_OPERATIONS:
        raise ValueError("請選擇節點操作。")
    entry = {"op": operation, "id": str(payload.get("node_id", "")).strip()}
    if not entry["id"]:
        raise ValueError("請填寫節點 ID。")
    if operation in ("add", "replace"):
        entry["class_type"] = str(payload.get("class_type", "")).strip()
        if "inputs" in payload:
            entry["inputs"] = _workflow_json(payload["inputs"], dict, "節點輸入")
    if operation in ("set", "unset", "connect"):
        entry["input"] = str(payload.get("input", "")).strip()
        if not entry["input"]:
            raise ValueError("請填寫輸入名稱。")
    if operation == "set":
        if "value" not in payload:
            raise ValueError("設定輸入需要 value。")
        entry["value"] = payload["value"]
    if operation == "connect":
        entry["source"] = str(payload.get("source", "")).strip()
        try:
            entry["output"] = int(payload.get("output", 0))
        except (TypeError, ValueError) as exc:
            raise ValueError("來源輸出序號必須是非負整數。") from exc
        if not entry["source"] or entry["output"] < 0:
            raise ValueError("請填寫來源節點與非負輸出序號。")
    return None, [entry]


def _workflow_classes(graph: dict, operations=()) -> set[str]:
    classes = {
        node.get("class_type")
        for node in graph.values()
        if isinstance(node, dict) and isinstance(node.get("class_type"), str)
    }
    classes.update(
        item["class_type"]
        for item in operations
        if item.get("op") in ("add", "replace") and isinstance(item.get("class_type"), str)
    )
    return {name for name in classes if name}


def _workflow_candidate(work_id: str, payload: dict) -> dict:
    from clapperboard import workflow

    target = workflow_target(work_id, str(payload.get("target") or "") or None)
    requested = str(payload.get("version") or "").strip()
    if requested and not HEX64_RE.fullmatch(requested):
        raise ValueError("工作流版本必須是完整 SHA-256。")
    current = workflow.current(work_id)
    parent = requested or current
    original = workflow.load(work_id, parent) if parent else {}
    graph, operations = _workflow_operations(payload)
    candidate = original if graph is None else graph
    classes = _workflow_classes(candidate, operations)
    if not classes:
        raise ValueError("工作流需要至少一個節點。")
    metadata = workflow_catalog(work_id, target, classes)
    if operations:
        candidate = workflow.apply(candidate, operations, metadata)
    report = workflow.validate(candidate, metadata)
    return {
        "target": target,
        "current": current,
        "version": parent,
        "workflow": candidate,
        "diff": workflow.diff(original, candidate),
        "validation": report,
        "operations": operations,
        "_object_info": metadata,
    }


def workflow_preview(work_id: str, payload: dict) -> dict:
    """Validate and diff a proposed graph without storing it."""
    result = _workflow_candidate(work_id, payload)
    result.pop("_object_info", None)
    return result


def workflow_save(work_id: str, payload: dict) -> dict:
    """Store a verified graph as an immutable version after the strict checks."""
    from clapperboard import workflow

    result = _workflow_candidate(work_id, payload)
    report = result["validation"]
    if not report["valid"]:
        detail = [f"unsupported · {name}" for name in report["unsupported"]] + list(report["errors"])
        raise ValueError("工作流未通過目標相容性驗證：" + "；".join(detail))
    if workflow.current(work_id) != result["version"]:
        raise ValueError("目前版本已變更，請重新載入或明確恢復後再儲存。")
    saved = workflow.save(
        work_id,
        result["workflow"],
        object_info=result["_object_info"],
        parent=result["version"],
        operations=result["operations"] or None,
        expected_head=result["version"],
    )
    result.pop("_object_info", None)
    return {**result, "receipt": saved, "sha256": saved["sha256"]}


def workflow_payload(work_id: str, params: dict) -> dict:
    """Read the stored graph, its history and an optional target catalog entry."""
    from clapperboard import workflow

    target = workflow_target(work_id, str(params.get("target") or "") or None)
    requested = str(params.get("version") or "").strip()
    if requested and not HEX64_RE.fullmatch(requested):
        raise ValueError("工作流版本必須是完整 SHA-256。")
    current = workflow.current(work_id)
    version = requested or current
    graph = workflow.load(work_id, version) if version else {}
    result = {
        "work_id": work_id,
        "target": target,
        "targets": WORKFLOW_TARGETS,
        "operations": WORKFLOW_OPERATIONS,
        "current": current,
        "version": version,
        "graph": graph,
        "history": workflow.history(work_id),
        "catalog_class": None,
        "catalog": None,
        "catalog_types": None,
    }
    class_name = str(params.get("class") or "").strip()
    if class_name:
        if len(class_name) > 128:
            raise ValueError("節點類型最多 128 字元。")
        catalog = workflow_catalog(work_id, target, [class_name])
        result["catalog_class"] = class_name
        result["catalog"] = catalog.get(class_name)
    elif str(params.get("catalog") or "") in ("1", "true", "yes"):
        classes = [name for name in str(params.get("classes") or "").split(",") if name]
        catalog = workflow_catalog(work_id, target, classes or None)
        result["catalog"] = catalog
        result["catalog_types"] = sorted(catalog)
    return result


def workflow_restore(work_id: str, payload: dict) -> dict:
    """Select one stored version again after the caller's HEAD still matches."""
    from clapperboard import workflow

    if set(payload) - {"token", "target", "version", "head"}:
        raise ValueError("工作流恢復不接受其他欄位")
    target = workflow_target(work_id, str(payload.get("target") or "") or None)
    version = str(payload.get("version") or "").strip()
    head = str(payload.get("head") or "").strip()
    if not HEX64_RE.fullmatch(version):
        raise ValueError("工作流版本必須是完整 SHA-256。")
    if head and not HEX64_RE.fullmatch(head):
        raise ValueError("工作流 HEAD 必須是完整 SHA-256。")
    expected = head or None
    if workflow.current(work_id) != expected:
        raise ValueError("目前版本已變更，請重新載入後再恢復。")
    graph = workflow.load(work_id, version)
    metadata = workflow_catalog(work_id, target, _workflow_classes(graph))
    restored = workflow.restore(
        work_id, version, object_info=metadata, parent=expected, expected_head=expected,
    )
    receipt = {key: value for key, value in restored.items() if key != "workflow"}
    return {
        "target": target,
        "head": receipt.get("sha256"),
        "current": receipt.get("sha256"),
        "version": version,
        "parent": expected,
        "workflow": restored.get("workflow", graph),
        "diff": receipt.get("diff") or [],
        "receipt": receipt,
    }


def workflow_recipe_save(work_id: str, payload: dict) -> dict:
    """Validate a named edit sequence and store it for reuse."""
    from clapperboard import workflow

    if set(payload) - {"token", "name", "operations"}:
        raise ValueError("工作流配方不接受其他欄位")
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("請填寫配方名稱。")
    operations = _workflow_json(payload.get("operations", ""), list, "操作清單")
    if not operations or any(not isinstance(item, dict) for item in operations):
        raise ValueError("配方需要至少一項節點操作。")
    # save_recipe rechecks every operation and refuses a different recipe under one name.
    return {"recipe": workflow.save_recipe(work_id, name, operations)}


def workflow_recipe_apply(work_id: str, payload: dict) -> dict:
    """Preview one saved recipe against a stored graph without storing the result."""
    from clapperboard import workflow

    if set(payload) - {"token", "target", "version", "name"}:
        raise ValueError("工作流配方應用不接受其他欄位")
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("請填寫配方名稱。")
    operations = workflow.load_recipe(work_id, name)
    preview = workflow_preview(work_id, {
        "target": payload.get("target") or "",
        "version": payload.get("version") or "",
        "operation": "batch",
        "operations": operations,
    })
    return {**preview, "recipe": name}


def workflow_recipes_payload(work_id: str) -> dict:
    """List saved recipes and report the integrity status of every stored file."""
    from clapperboard import workflow

    return {"work_id": work_id, "recipes": workflow.recipes(work_id)}


# ── Action Handlers ──────────────────────────────────────────────────────────


def create_work(payload: dict) -> dict:
    title = str(payload.get("title", "")).strip()
    premise = str(payload.get("premise", "")).strip()
    duration = str(payload.get("duration", "4")).strip()
    size = str(payload.get("size", "640x360")).strip()
    fps_raw = payload.get("fps", 24)
    provider = str(payload.get("provider", "")).strip() or None
    if not 0 < len(title) <= 100 or not 0 < len(premise) <= 600:
        raise ValueError("請輸入片名（100 字內）與一句話題材（600 字內）。")
    try:
        fps = int(fps_raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("fps 必須是正整數。") from exc
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:36].rstrip("-") or "film"
    work_id = f"{slug}-{secrets.token_hex(4)}"
    project_path(work.local_manifest(work_id))
    created = work.new(work_id, premise, duration, size, fps, provider=provider, local=True, title=title)
    return {"work_id": work_id, **created}


def apply_dependency_action(payload: dict) -> dict:
    from clapperboard import dependencies

    action = str(payload.get("action", ""))
    consent = str(payload.get("consent", "")) in ("yes", "true", "1", "True")
    if action == "use":
        dependencies.set_comfyui(str(payload["path"]), str(payload.get("python") or "") or None)
        message = "已儲存 ComfyUI 設定。"
    elif action == "models":
        saved = dependencies.set_model_folder(str(payload["path"]))
        message = f'已儲存模型資料夾。目前使用：{saved["effective"]}'
    elif action == "resolve-models" and consent:
        capability, candidate = str(payload["capability"]), str(payload["candidate"])
        resolved = dependencies.resolve(capability, preferred=candidate, _check_sources=False)
        pins = dependencies.setup_downloads(resolved)
        if not pins or digest(pins) != payload.get("selection"):
            raise ValueError("可下載的模型已變更。請重新整理頁面並再次確認授權。")
        dependencies.start(dependencies.install_setup_models, capability, candidate, {pin["path"] for pin in pins})
        message = "已開始下載權重，完成前系統會持續更新狀態。"
    elif action == "install" and consent:
        dependencies.start(dependencies.install_comfyui)
        message = "已開始安裝 ComfyUI，完成前系統會持續更新狀態。"
    elif action == "install-tela" and consent:
        from clapperboard import tela

        dependencies.start(tela.install)
        message = "已開始安裝 Tela。"
    elif action == "download" and consent:
        dependencies.start(dependencies.download_model, str(payload["model"]))
        message = "已開始下載模型。"
    elif action == "install-ffmpeg":
        dependencies.start(dependencies.install_ffmpeg)
        message = "已開始下載 FFmpeg。"
    elif action == "install-blender" and consent:
        dependencies.start(dependencies.install_blender)
        message = "已開始以 winget 安裝 Blender。"
    else:
        raise ValueError("需要勾選同意授權或提供有效的設定動作。")
    try:
        setup = setup_payload()
        return {"message": message, "setup": setup}
    except DATA_ERRORS as exc:
        return {"message": message, "setup": None, "setup_error": str(exc)}


def apply_shot_review(work_id: str, shot_id: str, payload: dict) -> dict:
    action = str(payload.get("action", ""))
    take = str(payload.get("take", ""))
    reviewer = str(payload.get("reviewer", "")).strip()
    note = str(payload.get("note", "")).strip() if action == "note" else None
    compare = str(payload.get("compare", ""))
    if (
        action not in ACTIONS
        or not TAKE_NAME_RE.fullmatch(shot_id)
        or not reviewer
        or len(reviewer) > 120
        or (action == "note" and (not note or len(note) > 4000))
    ):
        raise ValueError("請檢查審閱者、鏡頭與修改指示")
    take_path(work_id, take)
    if compare:
        take_path(work_id, compare)
    evidence_compare = str(payload.get("review_compare", compare))
    if evidence_compare and evidence_compare != compare:
        raise ValueError("審閱對照 take 與目前畫面不一致")
    note_in = str(payload.get("note_in", "")).strip()
    note_out = str(payload.get("note_out", "")).strip()
    frame_range = [note_in, note_out]
    region = str(payload.get("note_region", "")).strip()
    saved = shot_review.review(
        work_id,
        take,
        shot_id,
        reviewer,
        action,
        note,
        evidence_compare if action == "adopt" else None,
        respect_lock=True,
        frame_range=frame_range if any(frame_range) else None,
        region=region or None,
    )
    return {"saved": saved, "action": saved["action"]}


def apply_art_review(work_id: str, payload: dict) -> dict:
    return plan_fit.user_decision(
        work_id,
        str(payload["review_take"]),
        str(payload["evidence"]),
        str(payload["item"]),
        str(payload["decision"]),
        str(payload["reviewer"]),
        str(payload["reason"]),
        str(payload.get("change", "")),
    )


def preview_assembly(work_id: str, payload: dict) -> dict:
    spec = work.manifest(work_id)
    legacy = spec.get("production", {}).get("legacy_flat_runs", False)
    takes = take_names(work_id, legacy)
    take = str(payload.get("take", "")) or (takes[0] if takes else "")
    if take and take not in takes:
        raise ValueError("找不到選取的 take")
    shot_takes_raw = payload.get("shot_takes") or {}
    if not isinstance(shot_takes_raw, dict):
        raise ValueError("shot_takes 格式不正確")
    current = (take_path(work_id, take), shot_review.configuration(take_path(work_id, take))) if take else None
    shots = current[1]["plugins"]["renderer"]["shots"] if current else []
    other = [name for name in takes if name != take]
    selected = {
        shot["id"]: shot_takes_raw[shot["id"]]
        for shot in shots
        if shot["id"] in shot_takes_raw and shot_takes_raw[shot["id"]] in other
    }
    choices = adopted_takes(work_id, take, takes, shots, current) if current else {}
    music = str(payload.get("music") or "").strip() or None
    sound_run = str(payload.get("sound_run") or "").strip() or None
    dialogue = str(payload.get("dialogue") or "").strip() or None
    duck = _as_bool(payload.get("duck", False))
    subtitles_src = str(payload.get("subtitles") or "").strip() or None
    subtitle_soft = _as_bool(payload.get("subtitle_soft", False))
    subtitle_burn = _as_bool(payload.get("subtitle_burn", False))
    return _assembly_payload(
        work_id,
        take,
        choices,
        selected,
        music=music,
        sound_run=sound_run,
        dialogue=dialogue,
        duck=duck,
        subtitles_src=subtitles_src,
        subtitle_soft=subtitle_soft,
        subtitle_burn=subtitle_burn,
    )


def measure_work_audio(work_id: str, payload: dict) -> dict:
    choice = str(payload.get("audio", ""))
    catalog = audio_catalog(work_id)
    if choice not in catalog:
        raise ValueError("請選取有效的既有版本或音訊來源")
    path, cut, player = catalog[choice]
    lufs_min = float(payload.get("lufs_min", audio_check.TARGET[0]))
    lufs_max = float(payload.get("lufs_max", audio_check.TARGET[1]))
    peak_max = float(payload.get("peak_max", audio_check.TARGET[2]))
    spec = work.manifest(work_id)
    takes = take_names(work_id, spec.get("production", {}).get("legacy_flat_runs", False))
    roots = [
        project_path(work.manifest_path(work_id).parent),
        project_path(work.ROOT / "runs" / "works" / work_id / "assembly"),
    ]
    from clapperboard.sound import directory as sound_directory

    roots.append(sound_directory(work_id))
    roots.extend(take_path(work_id, name) for name in takes)

    def confined(file: Path) -> Path:
        resolved = file.resolve()
        if not any(resolved.is_relative_to(root) for root in roots):
            raise ValueError(f"音訊來源超出作品範圍：{file.name}")
        return resolved

    report = audio_check.measure(path, cut=cut, targets=(lufs_min, lufs_max, peak_max), resolve=confined)
    lufs = report.get("integrated_lufs")
    peak = report.get("true_peak_dbtp")
    return {
        "choice": choice,
        "preview_url": f"/media/work/{work_id}/audio?" + urlencode({"audio": choice}) if player else None,
        "targets": {"lufs_min": lufs_min, "lufs_max": lufs_max, "peak_max": peak_max},
        "lufs_pass": (lufs_min <= lufs <= lufs_max) if lufs is not None else None,
        "peak_pass": (peak <= peak_max) if peak is not None else None,
        "report": report,
        "checked_at": utc_stamp(),
    }


def consult_director(work_id: str, payload: dict) -> dict:
    task = str(payload.get("task", "chat"))
    prompt = str(payload.get("prompt", ""))
    still = str(payload.get("still", "")).strip()
    take = str(payload.get("take", "")).strip()
    images = []
    if still:
        if not take:
            raise ValueError("附加代表幀時需要指定 take")
        run = take_path(work_id, take)
        _, frame = shot_review.evidence(run, shot_review.configuration(run), still)
        image_path(run, frame.relative_to(run).as_posix())
        images.append(frame)
    result = director_providers.consult(work_id, task, prompt, images=images)
    record = director_receipts.load(work_id, result["key"])
    answer = record["plan"]["answer"] if record else (result.get("result") or {}).get("answer", "")
    return {
        "key": result["key"],
        "task": task,
        "task_label": CONSULT_TASKS.get(task, task),
        "answer": answer,
        "updated_at": record["updated_at"] if record else utc_stamp(),
    }


def update_director(work_id: str, payload: dict) -> dict:
    director_providers.use(work_id, str(payload["provider"]))
    return {"message": "已儲存主導演設定。"}


def update_delegate(work_id: str, payload: dict) -> dict:
    director_providers.set_delegate(work_id, str(payload["task"]), str(payload.get("provider") or "") or None)
    return {"message": "已儲存導演委派。"}


def update_external_provider(work_id: str, payload: dict) -> dict:
    try:
        external_budget.configure(
            work_id,
            str(payload["provider"]),
            enabled=_as_bool(payload.get("enabled", False)),
            allow_transfer=_as_bool(payload.get("allow_transfer", False)),
            work_limit=payload["work_limit"],
            day_limit=payload["day_limit"],
            max_job_credits=payload.get("max_job_credits"),
        )
    except DATA_ERRORS as exc:
        raise ValueError("無法儲存外部服務設定，請確認供應者與額度。") from exc
    return {"message": "已儲存外部服務設定。"}


def update_external_backend(work_id: str, payload: dict) -> dict:
    try:
        external_budget.set_visual_backend(work_id, str(payload["backend"]))
    except DATA_ERRORS as exc:
        raise ValueError("無法切換視覺後端。選用 Comfy Cloud 前，請啟用服務、允許外傳並設定正額度。") from exc
    return {"message": "已儲存視覺後端設定。"}
