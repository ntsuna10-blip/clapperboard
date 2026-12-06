"""Assemble approved takes in storyboard order.

Each shot can add "take": "take-001", "range": {"in": 0, "out": 24},
and "transition": {"type": "dissolve", "frames": 4} to its id and description.
Ranges are zero-based, with an exclusive out point. Omit range for the whole
take, or transition for a cut. A dissolve overlaps the previous shot.
A work's registered take audio is carried into the cut if its audio QC passed.
An SRT or WebVTT file in the work directory is added as an optional subtitle
track; use --subtitles to choose one, --soft-subtitles to add a mov_text stream,
and --burn-subtitles/--subtitle-font for a burned-in version.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import subprocess
from pathlib import Path
import sys

from clapperboard import edit, integrity, produce, scene_plan, shot_review, storyboard_renderer, work
from clapperboard import subtitles as subtitle_io


@dataclass
class Take:
    directory: Path
    count: int
    frames: list[tuple[Path, str]]
    evidence: dict[Path, str]
    audio: Path | None


def check_take(work_id: str, take_id: str, spec: dict) -> tuple[str, Take | None, list[str]]:
    try:
        directory = work.run_dir(work_id, take_id).resolve()
    except produce.ProduceError as exc:
        return "NO_TAKE", None, [str(exc)]
    if not directory.is_dir():
        return "NO_TAKE", None, [f"找不到 take 目錄：{directory}"]
    if work.render_alive(directory):
        return "RENDERING", None, ["仍在渲染"]

    timeline = directory / "timeline.json"
    review = directory / "review" / "visual_review.json"
    cover = directory / "delivery" / work.cover_name(spec)
    required = [timeline, review, cover]
    audio_name = spec["production"].get("audio")
    audio = (directory / audio_name).resolve() if audio_name else None
    audio_qc = directory / "audio_qc.json"
    if audio is not None:
        required.extend([audio, audio_qc])
    issues = [f"缺少 {path}" for path in required if not path.is_file()]
    if not timeline.is_file():
        return "PENDING_REVIEW", None, issues

    timeline_bytes = timeline.read_bytes()
    timing = edit.object_value(json.loads(timeline_bytes), "take timeline")
    count = edit.integer(timing["count"], "take count", 1)
    if timing["fps"] != spec["locked"]["fps"]:
        issues.append("take fps 與作品規格不符")
    paths = [directory / "frames" / f"{index:04d}.png" for index in range(count)]
    missing = [path.name for path in paths if not path.is_file()]
    if missing:
        issues.append(f"缺少 {len(missing)} 幀（首個缺檔 {missing[0]}）")
    if issues:
        return "MISSING" if missing or not cover.is_file() else "PENDING_REVIEW", None, issues

    review_bytes = review.read_bytes()
    decision = edit.object_value(json.loads(review_bytes), "visual review")
    levels = {level["name"]: "PASS" for level in timing["levels"]}
    reviewer = decision.get("reviewer")
    if (not isinstance(reviewer, str) or not reviewer.strip() or not levels
            or decision.get("status_by_level") != levels
            or not decision.get("frame_manifest_sha256") or not decision.get("cover_sha256")):
        return "PENDING_REVIEW", None, ["需完成逐級審核並執行 approve"]

    frames = [(path, produce.sha256(path)) for path in paths]
    # Match the frame-manifest format written by approve and checked by produce.
    manifest = hashlib.sha256()
    for index, (_, sha) in enumerate(frames):
        manifest.update(f"{index:04d}:{sha}".encode("ascii"))
    cover_check = integrity.verify_file(cover, decision["cover_sha256"])
    manifest_check = integrity.compare_sha256(directory / "frames", decision["frame_manifest_sha256"],
                                                     manifest.hexdigest())
    status = integrity.output_status([manifest_check, cover_check], 2)
    if status["first_error"]:
        return status["state"], None, [f"核准雜湊 · {row['reason']}" for row in status["integrity_errors"]]
    cover_sha = cover_check["actual_sha256"]
    evidence = {timeline: hashlib.sha256(timeline_bytes).hexdigest(),
                review: hashlib.sha256(review_bytes).hexdigest(), cover: cover_sha}
    if audio is not None:
        qc_bytes = audio_qc.read_bytes()
        if edit.object_value(json.loads(qc_bytes), "audio QC").get("status") != "PASS":
            issues.append("take 音訊 QC 未通過")
        evidence.update({audio: produce.sha256(audio), audio_qc: hashlib.sha256(qc_bytes).hexdigest()})
    if issues:
        return "PENDING_REVIEW", None, issues
    return "APPROVED", Take(directory, count, frames, evidence, audio), []


def prepare(work_id: str, *, subtitles: str | None = None, subtitle_soft: bool = False,
            subtitle_burn: bool = False, subtitle_font: str | None = None
            ) -> tuple[dict, dict, dict[Path, str]]:
    spec = work.manifest(work_id)
    fps, width, height = (spec["locked"][key] for key in ("fps", "width", "height"))
    storyboard = work.manifest_path(work_id).with_name("storyboard.json")
    document = edit.object_value(json.loads(storyboard.read_bytes()), "storyboard")
    shots = document.get("shots")
    if not isinstance(shots, list):
        raise produce.ProduceError("分鏡需要 shots 陣列")
    issues = []
    if not shots:
        issues.append("分鏡尚無鏡頭")
    if (type(fps) is not int or fps <= 0 or edit.AUDIO_RATE % fps
            or any(type(size) is not int or size <= 0 or size % 2 for size in (width, height))):
        issues.append("組接規格須使用 48000 的整數因數為 fps，且畫幅尺寸須為正偶數")
    report = {"work": work_id, "storyboard": str(storyboard), "issues": issues, "shots": []}
    cut = {"schema": edit.SCHEMA, "fps": fps, "width": width, "height": height, "clips": [],
           "director": work.director_record(spec)}
    expected = {}
    checked = {}
    seen_ids = set()
    parsed = []
    for index, item in enumerate(shots):
        shot = item if isinstance(item, dict) else {}
        shot_id = shot.get("id")
        take_id = shot.get("take")
        row = {"index": index, "id": shot_id, "take": take_id, "status": "NO_TAKE", "issues": []}
        report["shots"].append(row)
        parsed.append(None)
        if not isinstance(shot_id, str) or not shot_id.strip():
            row["issues"].append("鏡頭需要非空白 id")
        elif shot_id in seen_ids:
            row["issues"].append("鏡頭 id 重複")
        else:
            seen_ids.add(shot_id)
        if not isinstance(take_id, str) or not take_id.strip():
            row["issues"].append("請指定 take")
            continue
        if take_id not in checked:
            try:
                checked[take_id] = check_take(work_id, take_id, spec)
            except (produce.ProduceError, OSError, KeyError, TypeError, ValueError) as exc:
                checked[take_id] = ("PENDING_REVIEW", None, [str(exc)])
        state, take, gaps = checked[take_id]
        row["status"] = state
        row["issues"].extend(gaps)
        if take is None:
            continue
        try:
            bounds = edit.object_value(shot.get("range", {}), "range")
            clip = {"source": {"take": str(take.directory)},
                    "range": {"in": bounds.get("in", 0), "out": bounds.get("out", take.count)}}
            if "transition" in shot:
                clip["transition"] = shot["transition"]
            if take.audio is not None:
                clip["audio"] = {"source": str(take.audio)}
            clip_info = edit.read_clip(clip, storyboard.parent)
            if clip_info.end > take.count:
                raise produce.ProduceError(f"range.out 超過 take 的 {take.count} 幀")
        except (produce.ProduceError, OSError, KeyError, TypeError, ValueError) as exc:
            row["issues"].append(str(exc))
            continue
        parsed[index] = clip_info
        selected = take.frames[clip_info.start:clip_info.end]
        timeline = take.directory / "timeline.json"
        clip["source"]["sha256"] = {
            path.relative_to(take.directory).as_posix(): sha
            for path, sha in [(timeline, take.evidence[timeline]), *selected]
        }
        if take.audio is not None:
            clip["audio"]["sha256"] = take.evidence[take.audio]
        cut["clips"].append(clip)
        expected.update(take.evidence)
        row["range"] = clip["range"]

    for index, clip in enumerate(parsed):
        if clip is None:
            continue
        row = report["shots"][index]
        if index == 0 and clip.overlap:
            row["issues"].append("首鏡不能使用溶接")
        next_clip = parsed[index + 1] if index + 1 < len(parsed) else None
        if clip.overlap + (next_clip.overlap if next_clip else 0) > clip.count:
            row["issues"].append("溶接重疊幀數超過鏡頭長度")
    total = sum(clip.count - clip.overlap for clip in parsed if clip is not None)
    try:
        subtitle_entry = subtitle_io.entry(storyboard.parent, fps, total, source=subtitles,
                                           soft=subtitle_soft, burn_in=subtitle_burn,
                                           font=subtitle_font)
    except (produce.ProduceError, OSError, ValueError) as exc:
        issues.append(str(exc))
        subtitle_entry = None
    if subtitle_entry is not None:
        cut["subtitles"] = subtitle_entry
        report["subtitles"] = subtitle_entry
    report["ready"] = not issues and all(
        row["status"] == "APPROVED" and not row["issues"] for row in report["shots"]
    )
    return report, cut, expected


def _shot_source(work_id: str, take: str):
    run = work.run_dir(work_id, take)
    timeline = work.external_path(run, "timeline.json")
    config_path = work.external_path(run, "render_config.json")
    evidence = {path: produce.sha256(path) for path in (timeline, config_path)}
    config = shot_review.configuration(run)
    if produce.sha256(config_path) != evidence[config_path]:
        raise produce.ProduceError("Take configuration changed while preparing the cut")
    shots = {}
    start = 0
    for shot in config["plugins"]["renderer"]["shots"]:
        frames = range(shot["start_frame"], shot["end_frame"] + 1)
        bounds = {"in": start, "out": start + len(frames)}
        shots[shot["id"]] = (shot, frames, bounds)
        start = bounds["out"]
    render = work.status(work_id, take, storyboard_config=config)
    return run, config, evidence, timeline, shots, render


def prepare_shots(work_id: str, take: str, music: str | None, dialogue: str | None,
                  *, shot_takes: dict[str, str] | None = None,
                  vision_receipts: dict[str, str] | None = None,
                  audio_options: dict[str, dict] | None = None, duck: bool = False, sound_run: str | None = None,
                  subtitles: str | None = None, subtitle_soft: bool = False,
                  subtitle_burn: bool = False, subtitle_font: str | None = None):
    from clapperboard import image_first, object_continuity, scene_state, theater_semantics

    base = _shot_source(work_id, take)
    _, config, base_evidence, _, base_shots, render = base
    shot_takes = shot_takes or {}
    vision_receipts = vision_receipts or {}
    if unknown := (shot_takes.keys() | vision_receipts.keys()) - base_shots.keys():
        raise produce.ProduceError(f"Unknown cut shots: {', '.join(sorted(unknown))}")
    settings = config["settings"]
    spec = work.manifest(work_id)
    cut = {"schema": edit.SCHEMA, "fps": settings["fps"], "width": settings["width"],
           "height": settings["height"], "clips": []}
    cut["director"] = work.director_record(spec)
    renderer = config["plugins"]["renderer"]
    if "audio_cues" in renderer:
        cut["audio_cues"] = renderer["audio_cues"]
    directory = work.manifest_path(work_id).parent.resolve()
    authority = object_continuity.current_plan(directory, spec)
    scene_objects = object_continuity.for_shot(authority)
    authored_shots = {shot["id"]: shot for shot in authority.get("shots", ())}
    tracks = []
    audio_options = audio_options or {}
    total = sum(len(frames) for _, frames, _ in base_shots.values())
    subtitle_entry, subtitle_error = None, None
    try:
        subtitle_entry = subtitle_io.entry(directory, settings["fps"], total, source=subtitles,
                                           soft=subtitle_soft, burn_in=subtitle_burn,
                                           font=subtitle_font)
    except (produce.ProduceError, OSError, ValueError) as exc:
        subtitle_error = str(exc)
    if subtitle_entry is not None:
        cut["subtitles"] = subtitle_entry
    graphic_error = None
    if "motion_artwork" in spec["production"]:
        from clapperboard import motion_graphics

        try:
            storyboard = renderer["storyboard"]
            path = Path(storyboard["path"])
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != storyboard["sha256"]:
                raise produce.ProduceError("Take storyboard changed since render")
            if (cue := json.loads(data).get("motion_graphic")) is not None:
                asset = motion_graphics.artwork(directory, spec["production"]["motion_artwork"], work_relative=True)
                cut["motion_graphic"] = {"artwork": asset, "cue": scene_plan.motion_graphic(cue, total)}
                base_evidence[path] = storyboard["sha256"]
        except (OSError, KeyError, ValueError, produce.ProduceError) as exc:
            graphic_error = str(exc)
    generated_score = None
    if sound_run:
        from clapperboard.sound import pinned_track

        if music is not None:
            raise produce.ProduceError("--sound and --music select the same audio role")
        path, receipt_path, receipt_hash, record = pinned_track(work_id, sound_run, total, settings["fps"],
                                                  expected_cues=cut.get("audio_cues"))
        base_evidence[receipt_path] = receipt_hash
        generated_score = (path, record["output"]["sha256"])
    for role, value in (("music", music), ("dialogue", dialogue)):
        if role == "music" and generated_score:
            path, checksum = generated_score
        elif value is not None:
            path = storyboard_renderer.source_file(directory, value, ".wav")
            checksum = produce.sha256(path)
        elif audio_options.get(role):
            raise produce.ProduceError(f"{role} cue options require a WAV track")
        else:
            continue
        options = edit.audio_cues(audio_options.get(role, {}), total)
        tracks.append({"role": role, "path": str(path), "sha256": checksum} | options)
    if duck:
        if not ((music or generated_score) and dialogue):
            raise produce.ProduceError("ducking requires both music and dialogue WAV tracks")
        cut["ducking"] = edit.DUCKING
    if tracks:
        cut["audio_tracks"] = tracks

    expected = dict(base_evidence)
    sources = {take: base}
    report = {"work": work_id, "take": take, "render_status": render["state"], "shots": [],
              "audio_tracks": tracks}
    if "audio_cues" in cut:
        report["audio_cues"] = cut["audio_cues"]
    if subtitle_entry is not None:
        report["subtitles"] = subtitle_entry
    if "motion_graphic" in cut:
        report["motion_graphic"] = cut["motion_graphic"]["cue"] | {"status": "CONFIGURED"}
    elif graphic_error:
        report["motion_graphic"] = {"status": "PENDING_SOURCE"}
    if subtitle_error or graphic_error:
        report["issues"] = [error for error in (subtitle_error, graphic_error) if error]
    if duck:
        report["ducking"] = cut["ducking"]
    for shot_id, (base_shot, base_frames, base_bounds) in base_shots.items():
        selected_take = shot_takes.get(shot_id, take)
        row = {"id": shot_id, "take": selected_take, "range": base_bounds}
        report["shots"].append(row)
        try:
            if selected_take not in sources:
                sources[selected_take] = _shot_source(work_id, selected_take)
            run, source_config, evidence, timeline, shots, source_render = sources[selected_take]
            if shot_id not in shots:
                raise produce.ProduceError(f"Shot {shot_id} is missing from {selected_take}")
            shot, frames, bounds = shots[shot_id]
            protected_motion = None
            prop_scope = source_config.get("prop_constraints", {}).get(shot_id)
            current = theater_semantics.generation_props(work_id, shot_id, spec=spec).get(shot_id)
            if prop_scope or current:
                if (not current or theater_semantics.prop_scope_fingerprint(current)
                        != (theater_semantics.prop_scope_fingerprint(prop_scope) if prop_scope else None)):
                    raise produce.ProduceError(f"{shot_id}: source was made with a different prop authority")
                if motion := image_first.motion_record(source_config, shot_id):
                    from clapperboard import visual, workflow_commands

                    motion_path = work.external_path(run, "image-first.receipt.json")
                    if produce.sha256(motion_path) != motion["receipt_sha256"]:
                        raise produce.ProduceError(f"{shot_id}: protected motion receipt changed")
                    receipt = visual.load(motion_path)
                    if receipt.get("kind") == "h3-motion" and receipt.get("protected_run"):
                        path, checksum = workflow_commands.verify_h3_motion(work_id, shot_id, receipt, motion["frames"])
                        evidence[path] = checksum
                        protected_motion = {"receipt_sha256": checksum, "director_receipt": receipt["director_receipt"]}
            contract = object_continuity.for_shot(authority, shot_id)
            authored = authored_shots.get(shot_id, {})
            if (shot.get("object_continuity", {}) != contract
                    or shot.get("production_strategy") != authored.get("production_strategy")
                    or contract and "image_first" in source_config and not protected_motion):
                raise produce.ProduceError(f"{shot_id}: source does not match the current object continuity")
            if scene_state.requires_scoped_generation(authored) and "image_first" in source_config and not protected_motion:
                from clapperboard import scoped_visual, visual

                motion = image_first.motion_record(source_config, shot_id)
                if motion is None:
                    raise produce.ProduceError(f"{shot_id}: source has no scoped motion")
                motion_path = work.external_path(run, "image-first.receipt.json")
                if produce.sha256(motion_path) != motion["receipt_sha256"]:
                    raise produce.ProduceError(f"{shot_id}: scoped motion receipt changed")
                path, checksum = scoped_visual.verify_motion(work_id, shot_id, visual.load(motion_path), motion["frames"])
                evidence[path] = checksum
            source_renderer = source_config["plugins"]["renderer"]
            storyboard_renderer.verify_cross_shot_state(shot, source_renderer.get("object_continuity", {}))
            storyboard_renderer.verify_cross_shot_state(shot, scene_objects)
            if (len(frames) != len(base_frames)
                    or any(source_config["settings"][k] != settings[k] for k in ("fps", "width", "height"))):
                raise produce.ProduceError("Shot duration, fps and resolution must match the base cut")
            if source_render["state"] in ("CORRUPT", "MISSING") and source_config.get("image_first"):
                _, source_render = image_first.published_integrity(run, source_config, shot_id=shot_id)
                if not source_render["first_error"]:
                    source_render["state"] = "PARTIAL"
            elif source_render["state"] == "MISSING" and "image_first" not in source_config:
                required = work.external_frames(run, bounds["out"])[bounds["in"]:]
                missing = next((path for path in required if not path.is_file()), None)
                source_render = ({"state": "MISSING", "first_error": f"MISSING {missing}"} if missing
                                 else {"state": "REVIEW_REQUIRED", "first_error": None})
        except (produce.ProduceError, OSError, KeyError, ValueError) as exc:
            row.update(status="PENDING_SOURCE", issue=str(exc))
            continue
        try:
            approval = shot_review.accepted(run, source_config, work_id, selected_take, shot_id)
        except (produce.ProduceError, OSError, KeyError, TypeError, ValueError) as exc:
            approval = None
            row["issue"] = str(exc)
        if source_render["state"] in ("CORRUPT", "MISSING"):
            row.update(status=source_render["state"], issue=source_render["first_error"])
        elif approval is None:
            row["status"] = "PENDING_REVIEW"
            row.setdefault("issue", "Adopt the verified pilot frame with shot-review --adopt")
        elif source_render["state"] != "REVIEW_REQUIRED" and not (
            "image_first" in source_config and source_render["state"] == "PARTIAL"
        ):
            row.update(status="PENDING_RENDER", issue=source_render["first_error"] or source_render["state"])
        else:
            hashes = {"timeline.json": evidence[timeline]}
            output = work.renderer_work_dir(run)
            motion = image_first.motion_record(source_config, shot_id)
            for index, frame in enumerate(frames):
                number = bounds["in"] + index
                if motion:
                    sha = motion["frames"][index]
                else:
                    cache = work.external_path(output, f"cache/{shot['cache_key']}/{frame}.png")
                    sha = storyboard_renderer.verified_hash(cache)
                    if sha and not object_continuity.verify_frame(cache, contract, frame, sha):
                        row.update(status="PENDING_RENDER", issue=f"Frame {number} has no matching object evidence")
                        break
                    if sha and contract:
                        proof = cache.with_name(cache.name + ".objects.json")
                        evidence[proof] = produce.sha256(proof)
                relative = f"renderer-work/frames/{number:04d}.png"
                path = work.external_path(run, relative)
                check = integrity.verify_file(path, sha)
                if check["reason"]:
                    row.update(status=check["state"], issue=check["reason"])
                    break
                hashes[relative] = sha
            else:
                proof = {"shot": shot_id, "take": selected_take}
                if contract or protected_motion:
                    versions = {identity: item["asset_sha256"] for identity, item in contract.items()}
                    if protected_motion:
                        materials = {item["id"]: item for item in authority["materials"]}
                        versions.update({item["id"]: object_continuity.asset_version(item, materials)
                                         for item in authority["objects"] if item["id"] in prop_scope["objects"]})
                        proof["protected_motion"] = protected_motion
                    proof.update(verified_frames=len(frames), asset_versions=versions)
                if key := vision_receipts.get(shot_id):
                    from clapperboard.scoped_visual import vision_evidence

                    path, reviewed = vision_evidence(work_id, key, [
                        digest for filename, digest in hashes.items() if filename != "timeline.json"])
                    expected[path] = reviewed["receipt_sha256"]
                    proof["vision"] = reviewed
                if contract or protected_motion or "vision" in proof:
                    cut.setdefault("object_consistency", []).append(proof)
                    row["object_consistency"] = proof
                clip = {"source": {"take": str(run), "frames_dir": "renderer-work/frames",
                                   "sha256": hashes}, "range": bounds}
                if "transition_out" in base_shot:
                    clip["transition_out"] = row["transition_out"] = base_shot["transition_out"]
                if checksum := source_config["plugins"]["renderer"].get("art_direction_sha256"):
                    clip["art_direction_sha256"] = row["art_direction_sha256"] = checksum
                cut["clips"].append(clip)
                if "director_authored" in source_config:
                    cut["director"].setdefault("sources", {})[selected_take] = source_config["director_authored"]
                launch_path = work.external_path(run, "render.launch.json")
                if launch_path.is_file():
                    launch_bytes = launch_path.read_bytes()
                    scheduled = json.loads(launch_bytes).get("director")
                    if scheduled:
                        cut["director"].setdefault("rendered", {})[selected_take] = scheduled
                        expected[launch_path] = hashlib.sha256(launch_bytes).hexdigest()
                expected.update(evidence)
                if motion:
                    expected[work.external_path(run, "image-first.receipt.json")] = motion["receipt_sha256"]
                decision = approval["decision"]
                expected[Path(approval["review"])] = approval["review_sha256"]
                expected[Path(approval["representative_path"])] = decision["representative"]["sha256"]
                row.update(status="APPROVED", reviewer=decision["by"])
                if motion:
                    row["representative"] = {"id": shot_id, "path": approval["representative_path"],
                                             "sha256": decision["representative"]["sha256"]}
    report["ready"] = (subtitle_error is None and graphic_error is None and bool(report["shots"])
                       and all(row["status"] == "APPROVED" for row in report["shots"]))
    return report, cut, expected


def deliver(work_id: str, cut: dict, expected: dict[Path, str]) -> dict:
    cut["approval_evidence"] = {str(path): sha for path, sha in expected.items()}
    version = produce.digest(cut)
    directory = work.ROOT / "runs" / "works" / work_id / "assembly" / version
    path = directory / "cut.json"
    data = json.dumps(cut, indent=2, ensure_ascii=False).encode("utf-8")
    takes = {Path(clip["source"]["take"]) for clip in cut["clips"]
             if "take" in clip.get("source", {})}
    measured = {f"{take.parent.name}/{stage}": cost
                for take in sorted(takes) for stage, cost in work.take_cost(take).items()}
    for evidence, checksum in expected.items():
        if evidence.name != "receipt.json" or evidence.parent.parent.name != "director":
            continue
        raw = evidence.read_bytes()
        if hashlib.sha256(raw).hexdigest() != checksum:
            raise produce.ProduceError("Director cost evidence changed before assembly")
        report = json.loads(raw).get("report", {})
        for i, attempt in enumerate(report.get("cost_attempts", ())):
            measured[f"director/{evidence.parent.name}/{i + 1}"] = attempt
    receipt_path = edit.assemble(path, cut_data=data, upstream_cost=measured)
    receipt = json.loads(receipt_path.read_bytes())
    produce.Run._index_delivery(receipt_path, expected)
    return {"cut": str(path), "receipt": str(receipt_path), "outputs": receipt["outputs"],
            "technical_qc": receipt["technical_qc"]["pass"],
            **({"object_consistency": receipt["object_consistency"]} if "object_consistency" in receipt else {}),
            **({"visual_consistency": receipt["visual_consistency"]} if "visual_consistency" in receipt else {})}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="clapperboard assemble", description="依分鏡順序組接已核准的 take",
        epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("work", help="作品識別名稱")
    parser.add_argument("--status", action="store_true", help="唯讀列出未採納或未完成渲染的鏡頭及目前組片狀態")
    parser.add_argument("--take", help="Assemble a storyboard or image-first take using per-shot adoption")
    parser.add_argument("--shot-take", action="append", default=[], metavar="SHOT=TAKE",
                        help="逐鏡選用相容 take 的採納版本（可重複，須符合該鏡片長、幀率和解析度）")
    parser.add_argument("--vision-receipt", action="append", default=[], metavar="SHOT=KEY",
                        help="附上實際讀過此鏡畫格的視覺審查收據")
    from clapperboard.image_first import motion_roi

    parser.add_argument("--consistency-anchor", metavar="KIND", help="Record appearance evidence against a work anchor")
    parser.add_argument("--consistency-roi", action="append", type=motion_roi, default=[],
                        metavar="SHOT=X,Y,W,H", help="Normalized subject region for each approved shot")
    parser.add_argument("--music", help="Work-relative music WAV")
    parser.add_argument("--sound", metavar="RUN_ID", help="Use a verified local sound run as the music track")
    parser.add_argument("--dialogue", help="Work-relative dialogue WAV")
    for role in ("music", "dialogue"):
        for option, kind in edit.TRACK_OPTIONS.values():
            unit = "decibels" if kind is float else "cut frames"
            detail = "，不含出點" if option == "out" else ""
            parser.add_argument(f"--{role}-{option}", type=kind, help=f"{role} {option} ({unit}{detail})")
    parser.add_argument("--duck", action="store_true", help="Lower music when dialogue is audible")
    parser.add_argument("--subtitles", help="Work-relative SRT/WebVTT; inferred from subtitles.srt/vtt")
    soft = parser.add_mutually_exclusive_group()
    soft.add_argument("--soft-subtitles", action="store_true", dest="subtitle_soft",
                      help="Mux a mov_text subtitle track as well as sidecars")
    soft.add_argument("--no-soft-subtitles", action="store_false", dest="subtitle_soft",
                      help="Write sidecars only (the default)")
    parser.set_defaults(subtitle_soft=False)
    parser.add_argument("--burn-subtitles", action="store_true", help="Burn subtitles into the video")
    parser.add_argument("--subtitle-font", help="Work-relative TTF/OTF used by --burn-subtitles")
    args = parser.parse_args(argv)
    if args.consistency_anchor and (not args.take or not args.consistency_roi):
        parser.error("Consistency evidence requires --take and --consistency-roi")
    if args.subtitle_font and not args.burn_subtitles:
        parser.error("--subtitle-font requires --burn-subtitles")
    audio_options = {
        role: {key: value for key, (option, _) in edit.TRACK_OPTIONS.items()
               if (value := getattr(args, f"{role}_{option.replace('-', '_')}")) is not None}
        for role in ("music", "dialogue")
    }
    if (args.music or args.sound or args.dialogue or args.shot_take or args.vision_receipt
            or args.duck or any(audio_options.values())) and not args.take:
        parser.error("Shot overrides and audio options require --take")
    shot_takes = {}
    for override in args.shot_take:
        shot, _, take = override.partition("=")
        if not shot or not take or "=" in take or shot in shot_takes:
            parser.error(f"Expected one SHOT=TAKE override per shot: {override}")
        shot_takes[shot] = take
    vision_receipts = {}
    for assignment in args.vision_receipt:
        shot, _, key = assignment.partition("=")
        if not shot or not key or "=" in key or shot in vision_receipts:
            parser.error(f"Expected one SHOT=KEY vision receipt per shot: {assignment}")
        vision_receipts[shot] = key
    try:
        report, cut, expected = (prepare_shots(
            args.work, args.take, args.music, args.dialogue,
            shot_takes=shot_takes, vision_receipts=vision_receipts, audio_options=audio_options,
            duck=args.duck, sound_run=args.sound,
            subtitles=args.subtitles, subtitle_soft=args.subtitle_soft,
            subtitle_burn=args.burn_subtitles, subtitle_font=args.subtitle_font)
            if args.take else prepare(
                args.work, subtitles=args.subtitles,
                subtitle_soft=args.subtitle_soft,
                subtitle_burn=args.burn_subtitles, subtitle_font=args.subtitle_font))
        if not args.status and report["ready"]:
            if args.consistency_anchor:
                from clapperboard import visual_consistency

                rows = [row["representative"] for row in report["shots"] if "representative" in row]
                if len(rows) != len(report["shots"]):
                    raise ValueError("Consistency evidence requires generated representatives for every shot")
                rois = dict(args.consistency_roi)
                anchor_roi = rois.pop("anchor", (0, 0, 1, 1))
                try:
                    cut["visual_consistency"], pins = visual_consistency.evidence(
                        args.work, args.consistency_anchor, anchor_roi, rois, rows)
                except (OSError, subprocess.SubprocessError) as error:
                    cut["visual_consistency"] = {"status": "unavailable", "gate": False, "error": str(error)}
                else:
                    expected.update(pins)
            report.update(deliver(args.work, cut, expected))
    except (produce.ProduceError, OSError, KeyError, ValueError, subprocess.SubprocessError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if args.status or report["ready"] else 1
