"""Batch candidate review over the work's existing director receipts and provider routing."""

from decimal import Decimal
from fractions import Fraction
import json
import logging
import math
from pathlib import Path
import re
import subprocess
import time

from clapperboard import (ai_review, art_direction, audio_check, deepseek, director_providers as providers,
                          director_receipts as receipts, external_budget, failure_codes, headless, scene_plan, upscale)
from clapperboard.produce import FFMPEG, FFPROBE, ProduceError, digest, sha256

TASKS = {tier: f"candidate_review_{tier.lower()}" for tier in ("T1", "T2")}
LIMITS = ("tokens", "usd", "gpu_seconds")
CONFIDENCE = 0.8
MAX_OUTPUT = 2400
DENSE_FRAMES = 8
QUALITY_FLOOR = 0.7
CRAFT_ELEMENTS = ("foley", "lighting", "hands", "pause", "signature_detail")
MODEL_HASH_PREFLIGHT = "Basalt preflight blocked: MODEL_SHA256_MISMATCH"
MODEL_READ_PREFLIGHT = "Basalt preflight blocked: HARDWARE_READ_INSTABILITY"


def _tool(executable, args):
    return subprocess.run([str(executable), *map(str, args)], capture_output=True, check=True,
                          timeout=120, **headless.options())


def _verify_bytes(row):
    if sha256(Path(row["path"])) != row["sha256"]:
        raise ValueError("Candidate bytes do not match their receipt")


FOLEY_KINDS = ("foley", "sfx", "action")
ALIGNMENT_FRAMES = 2


def _unmeasured(reason):
    return {"status": "UNMEASURED", "reason": reason}


def _quality_evidence(row, plan, plan_sha256):
    from clapperboard import scene_state

    if not plan or not row.get("shot"):
        return {}
    shot = next((item for item in plan["shots"] if item["id"] == row["shot"]), None)
    if not shot:
        raise ValueError(f"Unknown candidate shot: {row['shot']}")
    pins = row.get("scene_pins", {})
    current = {"world_state_sha256": scene_state.authority(plan), "plan_file_sha256": plan_sha256,
               **scene_state.h3_shot_pins(plan, shot)}
    if any(current.get(name) != value for name, value in pins.items()):
        raise ValueError(f"{shot['id']}: candidate pins a different theater light setup or scene")
    start, end = shot["start"], shot["end"]
    return {"shot_start": start, "shot_frames": end - start,
            "foley_frames": sorted({cue["frame"] - start for cue in plan.get("audio_cues", ())
                                    if cue["kind"] in FOLEY_KINDS and start <= cue["frame"] < end}),
            "beat_frames": sorted({cue["frame"] - start for cue in plan.get("audio_cues", ())
                                   if cue["kind"] == "beat" and start <= cue["frame"] < end}),
            "lighting": _light_directions(plan) if pins else _unmeasured("candidate has no pinned theater lighting")}


def _light_directions(plan):
    lights = plan.get("lights", [])
    if not lights:
        if plan.get("lighting_design", {}).get("motivated_by"):
            raise ValueError("Lighting is motivated but the theater has no physical light source")
        return _unmeasured("the theater has no authored physical light source")
    directions = []
    for light in sorted(lights, key=lambda light: light["id"]):
        source = {"id": light["id"], "kind": light["kind"], "source": light["location"],
                  "color_rgb": light.get("color_rgb")}
        if light["kind"] == "POINT":
            directions.append(source)
            continue
        vector = [float(target) - float(source) for target, source in zip(light["target"], light["location"])]
        length = math.sqrt(sum(value * value for value in vector))
        if length <= 1e-6:
            raise ValueError(f"{light['id']}: theater light has no direction")
        directions.append(source | {"direction": [round(value / length, 6) for value in vector]})
    return {"status": "PASS", "basis": "PINNED_THEATER_PLAN", "sources": directions,
            "sha256": scene_plan.checksum(directions)}


def _quality_gate(row, evidence, has_audio):
    """Measure only attached audio and the verified authored light setup."""
    measured = {
        "foley_alignment": _unmeasured("no authored action/Foley cues in the bound shot"),
        "loudness": _unmeasured("candidate has no audio track"),
        "beat_alignment": _unmeasured("no authored beat cues or no usable audio frame clock"),
        "light_directions": (evidence or {}).get("lighting", _unmeasured("no bound theater shot")),
    }
    frames = (evidence or {}).get("foley_frames", ())
    if not has_audio:
        measured["foley_alignment"] = _unmeasured("candidate has no audio track")
        return measured
    path = Path(row["path"])
    if frames and row.get("decoded_frames", evidence.get("shot_frames")) != evidence.get("shot_frames"):
        measured["foley_alignment"] = _unmeasured("candidate does not span the full authored shot")
    elif frames and path.suffix.lower() not in {".mp4", ".mov"}:
        measured["foley_alignment"] = _unmeasured("the candidate container has no supported Foley frame clock")
    elif frames:
        offsets = audio_check.beat_offsets(path, frames, radius=ALIGNMENT_FRAMES, tolerance=ALIGNMENT_FRAMES)
        if offsets["source_sha256"] != row["sha256"]:
            raise ValueError("Foley measurement is bound to different candidate bytes")
        missed = [beat for beat in offsets["beats"] if beat["status"] != "WITHIN_TOLERANCE"]
        if missed:
            raise ValueError(f"Foley misses action frame {missed[0]['expected_frame']} (±{ALIGNMENT_FRAMES} frames)")
        measured["foley_alignment"] = {"status": "PASS", "source": "decoded_mix",
                                        "tolerance_frames": ALIGNMENT_FRAMES, "beats": offsets["beats"]}
    beat_frames = (evidence or {}).get("beat_frames")
    if (beat_frames and row.get("constant_frame_clock") and path.suffix.lower() in {".mp4", ".mov"}
            and row.get("decoded_frames") == evidence["shot_frames"]):
        level = audio_check.measure(path, beat_frames=beat_frames, beat_tolerance=ALIGNMENT_FRAMES)
        measured["beat_alignment"] = {"status": "MEASURED", "beats": level["beat_offsets"]["beats"]}
    else:
        level = audio_check.measure(path)
    if level["source_sha256"] != row["sha256"]:
        raise ValueError("Audio measurement is bound to different candidate bytes")
    if level["integrated_lufs"] is not None and level["true_peak_dbtp"] is not None:
        if level["warnings"]:
            raise ValueError("Delivery audio fails the configured loudness reference")
        measured["loudness"] = {"status": "PASS", "integrated_lufs": level["integrated_lufs"],
                                "true_peak_dbtp": level["true_peak_dbtp"]}
    else:
        measured["loudness"] = _unmeasured("audio has no measurable loudness or true peak")
    return measured


def technical_gate(row, spec):
    """Measure only media and evidence relevant to the candidate's authored contract."""
    if row.get("rejected"):
        raise ValueError(row["rejected"])
    _verify_bytes(row)
    path = Path(row["path"])
    expected = row.get("expected", {})
    if row.get("technical_qc", {}).get("pass") is False:
        raise ValueError("Pinned production QC failed")
    probe = json.loads(_tool(FFPROBE, ["-v", "error", "-count_frames", "-show_streams", "-of", "json", path]).stdout)
    video = next((stream for stream in probe["streams"] if stream["codec_type"] == "video"), None)
    if not video or not video.get("nb_read_frames", "").isdigit():
        raise ValueError("No decodable visual frames")
    frames = int(video["nb_read_frames"])
    if frames <= 0 or (row["kind"] == "image" and frames != 1):
        raise ValueError("Unexpected frame count")
    actual = {"decoded": True, "frames": frames, "width": video["width"], "height": video["height"]}
    for field in ("frames", "width", "height"):
        if field in expected and actual[field] != expected[field]:
            raise ValueError(f"Candidate {field} differs from its contract")
    filters = []
    if row["kind"] == "video":
        try:
            fps = Fraction(video["avg_frame_rate"])
        except (KeyError, ValueError, ZeroDivisionError) as exc:
            raise ValueError("Video lacks a valid frame clock") from exc
        if fps <= 0:
            raise ValueError("Video lacks a valid frame clock")
        duration = float(video.get("duration", frames / fps))
        actual.update(fps=float(fps), seconds=duration)
        if "fps" in expected and fps != Fraction(str(expected["fps"])):
            raise ValueError("Candidate frame rate differs from its contract")
        if "seconds" in expected and abs(duration - expected["seconds"]) > 1 / fps:
            raise ValueError("Candidate duration differs from its contract")
        for key, expression in (("max_black_seconds", "blackdetect=d={}:pix_th=0.10"),
                                ("max_frozen_seconds", "freezedetect=d={}:n=-60dB")):
            if key in expected:
                filters.append(expression.format(float(expected[key])))
        if expected.get("one_take"):
            filters.append("scale=160:90:flags=area,scdet=t=14")
    result = _tool(FFMPEG, ["-nostdin", "-hide_banner", "-v", "info" if filters else "error", "-xerror", "-i", path,
                           "-map", "0:v:0", "-map", "0:a?", *(["-vf", ",".join(filters)] if filters else []),
                           "-f", "null", "-"])
    if b"black_start:" in result.stderr or b"freeze_start:" in result.stderr:
        raise ValueError("Black or frozen interval exceeds its contract")
    if row["kind"] == "video" and expected.get("one_take"):
        events = [(float(score), round(float(timestamp) * fps))
                  for score, timestamp in re.findall(
                      rb"lavfi\.scd\.score: ([\d.]+), lavfi\.scd\.time: ([\d.]+)", result.stderr)]
        actual["continuity"] = {"method": "FFmpeg scdet", "threshold": 14,
                                "possible_cuts": [{"frame": frame, "score": score}
                                                  for score, frame in sorted(events, key=lambda event: (-event[0], event[1]))[:3]]}
        if events:
            actual["needs_review"] = True
    if "max_flicker" in expected:
        _, actual["flicker"] = upscale._flicker(path, 120)
        if actual["flicker"] > expected["max_flicker"]:
            raise ValueError("Adjacent-frame luma variation exceeds its contract")
    has_audio = row["kind"] == "video" and any(stream["codec_type"] == "audio" for stream in probe["streams"])
    if expected.get("delivery_audio") and not has_audio:
        raise ValueError("Candidate has no required delivery audio track")
    scoped = row.get("scoped_qc") or {}
    if scoped.get("output_changes_outside_scope", 0) != 0:
        raise ValueError("Published output contains changes outside the authorized mask")
    if "max_outside_mask_delta" in expected:
        value = scoped.get("output_changes_outside_scope", scoped.get("outside_mask_delta"))
        if type(value) not in (int, float) or not math.isfinite(value) or value > expected["max_outside_mask_delta"]:
            raise ValueError("Missing or excessive pinned variation outside the mask")
        actual["outside_mask_delta"] = value
    if "min_character_similarity" in expected:
        value = row.get("character_embedding_similarity")
        if type(value) not in (int, float) or not math.isfinite(value) or value < expected["min_character_similarity"]:
            raise ValueError("Missing or insufficient pinned character embedding similarity")
        actual["character_embedding_similarity"] = value
    if row.get("technical_qc", {}).get("needs_review") is True:
        actual["needs_review"] = True
    audio_row = row | {"decoded_frames": frames}
    if has_audio:
        audio_row["constant_frame_clock"] = (video.get("r_frame_rate") == video.get("avg_frame_rate")
                                            and float(video.get("start_time", 0)) == 0 and fps <= 120)
    actual.update(_quality_gate(audio_row, row.get("quality_evidence"), has_audio))
    if expected.get("delivery_audio") and actual["loudness"]["status"] != "PASS":
        raise ValueError("Candidate has no measurable delivery loudness")
    _verify_bytes(row)
    return actual


def _dense_indexes(count):
    """Even grid over the whole clip; every frame when the clip is short."""
    picks = min(DENSE_FRAMES, max(1, count))
    return sorted({round(index * (count - 1) / max(1, picks - 1)) for index in range(picks)})


def _measure_candidate(row, specs):
    """T0 pixel evidence for the same element specs T2 judges."""
    if not specs:
        return None
    import tempfile

    if row["kind"] == "image":
        return art_direction.measure(Path(row["path"]), specs)
    with tempfile.TemporaryDirectory() as temporary:
        frame = Path(temporary) / "first.png"
        _tool(FFMPEG, ["-nostdin", "-v", "error", "-y", "-i", row["path"],
                       "-vf", "select=eq(n\\,0)", "-frames:v", "1", frame])
        return art_direction.measure(frame, specs)


def _spec_residuals(specs, measurements):
    """D3: send the spec-versus-pixel delta, not the whole art direction."""
    if not specs or not isinstance(measurements, dict):
        return None
    measured = {row.get("id"): row for row in measurements.get("elements", []) if isinstance(row, dict)}
    residual = []
    for spec in specs:
        row = measured.get(spec["id"])
        entry = {"id": spec["id"], "kind": spec["kind"], "element": spec["element"]}
        if row:
            entry.update({name: row[name] for name in ("lab", "target_lab", "delta_e", "within", "region")
                          if name in row})
        else:
            entry["within"] = None
        if row is None or row.get("within") is False:
            # Only a failing element carries its full contract.
            entry["spec"] = {name: spec[name] for name in
                             ("surface", "light", "composition", "color", "reference") if name in spec}
        residual.append(entry)
    return {"brightness_l": measurements.get("brightness_l"), "elements": residual}


def _shot_type(work_id, spec, shot_id):
    if not shot_id:
        return "unknown"
    production = spec.get("production") or {}
    if not production.get("scene_plan"):
        return "unknown"
    try:
        from clapperboard import work
        plan = json.loads(work.external_path(work.manifest_path(work_id).parent,
                                             production["scene_plan"]).read_bytes())
        shot = next(row for row in plan["shots"] if row["id"] == shot_id)
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return "unknown"
    return scene_plan.shot_type(shot)


def _review_cost(report):
    """Measured review cost in the same keys W1 records for production stages."""
    total = {"elapsed_seconds": 0.0, "gpu_seconds": 0.0, "peak_vram_mib": 0, "tokens": 0,
             "retries": 0, "usd": 0.0}
    sources = [report.get("T0_usage")]
    for tier in ("T1", "T2"):
        row = report.get(tier) or {}
        sources.append(row.get("cost") or row.get("review_usage"))
    for usage in sources:
        if not isinstance(usage, dict):
            continue
        total["tokens"] += usage.get("tokens") or 0
        total["retries"] += usage.get("retries") or 0
        total["peak_vram_mib"] = max(total["peak_vram_mib"], usage.get("peak_vram_mib") or 0)
        for name in ("elapsed_seconds", "gpu_seconds"):
            value = usage.get(name)
            if type(value) in (int, float) and math.isfinite(value):
                total[name] += value
        try:
            total["usd"] += float(usage.get("usd") or 0)
        except (TypeError, ValueError):
            pass
    return {name: round(value, 6) for name, value in total.items()}


def _remember(work_id, spec, report, candidates, specs):
    """Write adopted and revised outcomes to the existing experience index (D5)."""
    from clapperboard import operational_knowledge

    provider = (report.get("T2") or {}).get("provider") or {}
    model = provider.get("model") or provider.get("engine") or provider.get("version")
    model = f"{provider.get('name', 'unknown')}/{model}" if model else str(provider.get("name", "unknown"))
    try:
        for decision in report.get("decisions", []):
            row = next((item for item in candidates.values() if item["id"] == decision["id"]), {})
            failures = decision.get("failures") or []
            operational_knowledge.record_experience(
                work_id=work_id, model=model, mode=row.get("mode") or row.get("kind", "image"),
                shot_type=_shot_type(work_id, spec, decision.get("shot")),
                control_signals=row.get("control_signals") or [], outcome=decision["decision"],
                failure_codes=[item["code"] for item in failures],
                fix_actions=[item["action"] for item in failures],
                cost=_review_cost(report), receipt=report["key"])
    except (OSError, ValueError, KeyError, TypeError, ProduceError) as exc:
        logging.getLogger(__name__).warning("Could not record director experience for %s: %s", work_id, exc)


def _budget(value=None):
    value = value if value is not None else {}
    if not isinstance(value, dict) or set(value) - set(LIMITS):
        raise ValueError("director.review_budget accepts tokens, usd and gpu_seconds")
    amounts = {name: external_budget.amount(cap) for name, cap in value.items()}
    if "tokens" in amounts and amounts["tokens"] != int(amounts["tokens"]):
        raise ValueError("director.review_budget.tokens must be an integer")
    return amounts


def _used(work_id):
    used = dict.fromkeys(LIMITS, Decimal(0))
    for row in receipts.for_tasks(work_id, *TASKS.values()):
        detail = row.get("report") if row["status"] == "completed" else row.get("context")
        if _hash_preflight(row):
            continue
        for field, value in _budget((detail or {}).get("review_usage")).items():
            used[field] += value
    return used


def _hash_preflight(receipt):
    context = receipt.get("context") or {}
    return (receipt["status"] == "pending" and context.get("failure") in (MODEL_HASH_PREFLIGHT, MODEL_READ_PREFLIGHT)
            and (context.get("route") or {}).get("provider") == providers.BASALT)


def budget_status(work_id, spec):
    return {"caps": _serial(_budget(providers.selection(spec).get("review_budget"))),
            "used": _serial(_used(work_id))}


def _serial(values):
    return {key: str(value) if key == "usd" else float(value) if key == "gpu_seconds" else int(value)
            for key, value in values.items() if value is not None}


def _reservation(spec, provider, timeout):
    if provider == providers.BASALT:
        return {"tokens": 8192, "usd": Decimal(0), "gpu_seconds": timeout + 160}
    if provider == providers.STRATA:
        return {"tokens": 32768, "usd": Decimal(0), "gpu_seconds": timeout + 240}
    if provider == deepseek.NAME:
        cfg = deepseek.configuration(external_budget.policy(spec, provider))
        model = cfg["limits"]
        cost = deepseek._cost(model["prices"]["peak"], 0, model["context_window"], min(MAX_OUTPUT, cfg["cap"]))
        return {"tokens": model["context_window"] + min(MAX_OUTPUT, cfg["cap"]), "usd": cost, "gpu_seconds": 0}
    return {"tokens": None, "usd": None, "gpu_seconds": 0 if provider in providers.ENGINES else None}


def _actual(session, reserved):
    identity = session.last_provider or {}
    usage = identity.get("usage") or {}
    requests = session.external_requests
    if requests:
        usage = requests[-1].get("usage") or usage
    counts = [usage.get(key) for key in ("prompt_tokens", "completion_tokens")]
    tokens = usage.get("total_tokens")
    if type(tokens) is not int and all(type(value) is int and value >= 0 for value in counts):
        tokens = sum(counts)
    resources = identity.get("resources") or {}
    gpu_seconds = resources.get("gpu_seconds")
    cost = requests[-1].get("estimated_cost_usd") if requests else None
    actual = {"tokens": tokens if type(tokens) is int and tokens >= 0 else None,
              "usd": external_budget.amount(cost) if cost is not None else None,
              "gpu_seconds": gpu_seconds if type(gpu_seconds) in (int, float) and math.isfinite(gpu_seconds) and gpu_seconds >= 0 else None}
    return actual, {name: actual[name] if actual[name] is not None else reserved[name] for name in LIMITS}


def _schema(tier, ids, spec_ids=()):
    properties = {"id": {"type": "string", "enum": ids}, "note": scene_plan._string(180)}
    if tier == "T1":
        key = "ranking"
        properties.update(verdict=scene_plan._choice(("PASS", "REVISE")), confidence=scene_plan._number(0, 1))
    else:
        key = "decisions"
        properties.update(decision=scene_plan._choice(("ADOPT", "REVISE")), craft=scene_plan._number(0, 1),
                          ai_native={"anyOf": [scene_plan._number(0, 1), {"type": "null"}]})
        if spec_ids:
            properties["elements"] = scene_plan._array(scene_plan._object({
                "id": scene_plan._choice(tuple(spec_ids)),
                "status": scene_plan._choice(("PASS", "REVISE")),
                "note": scene_plan._string(160),
            }), len(spec_ids), len(spec_ids))
    element = scene_plan._choice(("impossible_moment", *CRAFT_ELEMENTS)) if tier == "T2" else None
    if tier == "T2":
        optional = {"element": element} if element else {}
        accepted = scene_plan._object(properties, **optional)
        revised = scene_plan._object(properties | {"failures": failure_codes.schema(spec_ids, (), 3)}, **optional)
        item = {"anyOf": [accepted, revised]}
    else:
        item = scene_plan._object(properties)
    return key, scene_plan._object({key: scene_plan._array(item, len(ids), len(ids))})


def _detail_frames(row):
    details = row.get("detail_frames", [])
    if not isinstance(details, list) or len(details) > 3 or details and row["kind"] != "video":
        raise ValueError("Review accepts up to three detail crops from a verified video")
    if not details:
        return []
    metrics = row["metrics"]
    for item in details:
        if not isinstance(item, (tuple, list)) or len(item) != 5 or any(type(v) is not int for v in item):
            raise ValueError("Detail crops require frame, x, y, width and height integers")
        frame, x, y, width, height = item
        if (not 0 <= frame < metrics["frames"] or min(x, y) < 0 or min(width, height) < 8
                or x + width > metrics["width"] or y + height > metrics["height"]):
            raise ValueError("Review detail crop lies outside the verified video")
    return [list(item) for item in details]


def _append_details(path, source, details):
    from PIL import Image, ImageDraw, ImageOps

    with Image.open(path) as strip:
        width, height = strip.size
        sheet = Image.new("RGB", (max(width, len(details) * 256), height + 160), (20, 20, 20))
        sheet.paste(strip, (0, 0))
    labels = ImageDraw.Draw(sheet)
    for i, (frame, x, y, w, h) in enumerate(details):
        target = path.with_name(f"{path.stem}-detail-{i}.png")
        graph = f"select=eq(n\\,{frame}),crop={w}:{h}:{x}:{y}"
        _tool(FFMPEG, ["-nostdin", "-v", "error", "-xerror", "-y", "-i", source,
                       "-vf", graph, "-frames:v", 1, "-update", 1, target])
        with Image.open(target) as crop:
            preview = ImageOps.contain(crop, (248, 130), Image.Resampling.LANCZOS)
            sheet.paste(preview, (256 * i + (256 - preview.width) // 2, height + 24))
        labels.text((256 * i + 8, height + 5), f"Source frame {frame} (crop)", fill="white")
    sheet.save(path)

def _images(folder, candidates):
    images = {}
    for code, row in candidates.items():
        _verify_bytes(row)
        path = Path(row["path"])
        if row["kind"] == "video":
            source = path
            path = folder / f"{code}.png"
            count = row["metrics"]["frames"]
            indexes = _review_samples(row)
            columns = min(4, len(indexes))
            rows = (len(indexes) + columns - 1) // columns
            select = "+".join(f"eq(n\\,{index})" for index in indexes)
            graph = f"select={select},scale=256:-2,tile={columns}x{rows}"
            _tool(FFMPEG, ["-nostdin", "-v", "error", "-xerror", "-y", "-i", source,
                           "-vf", graph, "-frames:v", 1, "-update", 1, path])
            if details := _detail_frames(row):
                _append_details(path, source, details)
        images[code] = {"path": str(path), "sha256": sha256(path)}
    return images


def _video_samples(row):
    count = row["metrics"]["frames"]
    start = row.get("quality_evidence", {}).get("shot_start", 0)
    cuts = row["metrics"].get("continuity", {}).get("possible_cuts", ())
    return sorted({0, count // 2, count - 1}
                  | {frame for cut in cuts for frame in (cut["frame"] - 1, cut["frame"]) if 0 <= frame < count}
                  | {moment["frame"] - start for moment in row.get("impossible_moment", ())
                     if start <= moment["frame"] < start + count})


def _review_samples(row):
    """Dense even grid plus the event/cut frames the quality review needs."""
    return sorted(set(_video_samples(row)) | set(_dense_indexes(row["metrics"]["frames"])))


def _run_tier(work_id, spec, tier, candidates, prompt, caps, timeout, retry, *, observations=(), resume=None,
              spec_ids=(), shot_ids=()):
    session = providers.Session(spec, timeout=timeout)
    lookup_started = time.monotonic()
    route = session.route("shot_review", tier=tier)
    ids = list(candidates)
    field, schema = _schema(tier, ids, spec_ids)
    summary = {code: {"sha256": row["sha256"], "metrics": row["metrics"],
                      "shot": row.get("shot"), "impossible_moment": row.get("impossible_moment", []),
                      **({"sampled_frames": _review_samples(row)} if row["kind"] == "video" else {}),
                      **({"spec_residuals": row["spec_residuals"]} if "spec_residuals" in row else {}),
                      **({"detail_frames": details} if (details := _detail_frames(row)) else {})}
               for code, row in candidates.items()}
    system = ("Rank the candidate images by the brief. Give PASS or REVISE and a confidence between 0 and 1 "
              "with at most two decimal places. Confidence is a JSON number like 0.85, never a quoted string. Use each candidate ID exactly once, with one short observation. "
              "Do not adopt or create anything." if tier == "T1" else
              "Give the final director decision for each supplied candidate: ADOPT or REVISE, with a concrete note. "
              "Use each supplied candidate ID exactly once. Judge the images yourself. "
              "Score ai_native from 0 to 1 only for a candidate with a bound impossible_moment. "
              "Judge its visible action, plot turn and theater state. Otherwise ai_native must be null. "
              "Score craft from 0 to 1 for every candidate: Foley alignment, motivated light, honest hands, held silence "
              "and the discreet signature detail, which appears three times across the work. Assess only applicable "
              "elements. Never infer sound from stills or from UNMEASURED data. "
              f"If an applicable score is below {QUALITY_FLOOR}, give REVISE, name the element and describe where to fix it. "
              "For every decision you cast as REVISE list 1 to 3 failures, each with a code, the visible element, its "
              "frame and one input change from the allowed action list; rewording the prompt is never a valid correction. "
              "The screening and technical evidence is advisory. Never claim user acceptance.")
    if spec_ids:
        system += (" Score every element spec id exactly once in elements against the measured residual. "
                   "A failing residual carries its full contract; a passing one only its measured values. "
                   "ADOPT is only valid when every element passes.")
    if any("detail_frames" in item for item in summary.values()):
        system += " The lower row contains labelled detail crops from the same verified clip, not additional events."
    if any("sampled_frames" in item for item in summary.values()):
        system += " Video strip images run left to right in the supplied sampled_frames order, relative to the shot."
    if any(item["metrics"].get("continuity", {}).get("possible_cuts") for item in summary.values()):
        system += " For a one-take shot, inspect both frames around each possible cut. A flash alone does not establish a cut."
    if any(item["metrics"].get("beat_alignment", {}).get("status") == "MEASURED" for item in summary.values()):
        system += " Mixed-audio beat offsets locate onsets. They cannot identify the instrument or prove artistic synchronization."
    body = {"instruction": prompt, "candidates": summary, "screening": observations}
    context = {"messages": [{"role": "system", "content": system},
                            {"role": "user", "content": json.dumps(body, ensure_ascii=False, separators=(",", ":"))}],
               "schema_name": TASKS[tier], "max_tokens": MAX_OUTPUT, "no_thinking": True}
    weight = (providers.strata_runtime.weight_pin() if route["provider"] == providers.STRATA else
              ai_review.DEFAULT_MODEL_SHA256 if route["provider"] == providers.BASALT else None)
    request = {"context": context, "schema": schema, "route": route,
               "director": session.receipt_selection(), "media_contract": 3, "weight": weight}
    # Existing pending attempts may be resumed against their original request identity.
    legacy_key = receipts.key(work_id, TASKS[tier], request)
    implementation = [Path(__file__), Path(providers.__file__), Path(ai_review.__file__)]
    if route["provider"] == providers.STRATA:
        implementation.append(Path(providers.strata_runtime.__file__))
    key = receipts.key(work_id, TASKS[tier], request | {
        "implementation": {path.name: sha256(path) for path in implementation},
    })
    if resume is not None and resume["task"] == TASKS[tier] and resume["key"] == legacy_key:
        key = legacy_key

    def validate(value):
        providers.check_shape(value, schema)
        if sorted(item["id"] for item in value[field]) != sorted(ids) or any(not item["note"].strip() for item in value[field]):
            raise ValueError("Candidate review must account for every image exactly once")
        if tier == "T2":
            model_revise = {item["id"]: item["decision"] == "REVISE" for item in value["decisions"]}
            for item in value["decisions"]:
                candidate = candidates[item["id"]]
                moments = candidate.get("impossible_moment")
                if moments and item["ai_native"] is None:
                    raise ValueError("The bound impossible moment requires an ai_native score")
                if not moments:
                    item["ai_native"] = None
                ai_low = moments and item["ai_native"] < QUALITY_FLOOR
                if item["craft"] < QUALITY_FLOOR or ai_low:
                    element = item.get("element")
                    if ai_low and item["craft"] >= QUALITY_FLOOR:
                        element = "impossible_moment"
                    if item["craft"] < QUALITY_FLOOR and element not in CRAFT_ELEMENTS:
                        raise ValueError("Low craft requires a concrete craft element")
                    item["decision"] = "REVISE"
                    item["element"] = element
                if spec_ids:
                    elements = item.get("elements") or []
                    if sorted(row["id"] for row in elements) != sorted(spec_ids):
                        raise ValueError("The final review must judge every element spec exactly once")
                    if item["decision"] == "ADOPT" and any(row["status"] != "PASS" for row in elements):
                        raise ValueError("ADOPT cannot stand while an element spec fails")
                if item["decision"] == "REVISE" and model_revise.get(item["id"]):
                    frames = candidates[item["id"]]["metrics"].get("frames", 1)
                    allowed = ([*spec_ids, *CRAFT_ELEMENTS, "impossible_moment"] if spec_ids else [])
                    item["failures"] = failure_codes.validate(
                        item.get("failures"), spec_ids=allowed, shot_ids=shot_ids, frames=frames)
        return value

    if saved := receipts.load(work_id, key):
        validated = validate(saved["plan"])
        receipts.reuse(work_id, key)
        return {**validated, **saved["report"], "key": key, "reused": True,
                "attempt_cost": {"elapsed_seconds": round(time.monotonic() - lookup_started, 3),
                                 "gpu_seconds": 0, "tokens": 0,
                                 "peak_vram_mib": 0, "retries": 0}}, None
    if resume is not None and tier == "T1" and resume["task"] == TASKS["T2"]:
        raise ProduceError("The completed screening no longer matches the requested review")
    previous = next((row for row in receipts.for_tasks(work_id, TASKS[tier])
                     if row["key"] == key and row["status"] == "pending"), None)
    if resume is not None and resume["task"] == TASKS[tier] and resume["key"] != key:
        raise ProduceError("Review inputs changed since the provider preflight failure")
    if previous is not None and previous != resume:
        return None, {"status": "PROVIDER_PENDING", "tier": tier, "pending_key": key}
    if route["reason"] == "primary_without_image_capability":
        return None, {"status": "DIRECTOR_PENDING", "tier": tier, "route": route}
    reserved = _reservation(spec, route["provider"], timeout)
    used = _used(work_id)
    for name, cap in caps.items():
        if reserved[name] is None or used[name] + Decimal(str(reserved[name])) > cap:
            return None, {"status": "BUDGET_PENDING", "tier": tier, "resource": name,
                          "requires_user_decision": True, "route": route}
    folder = receipts.attempt_directory(work_id, key)
    folder.mkdir(parents=True, exist_ok=True)
    context["review_images"] = _images(folder, candidates)
    context["gpu_wait_seconds"] = timeout
    session.progress_dir = folder
    pending = {"review_usage": _serial(reserved), "route": route, "tier": tier}
    started = time.monotonic()
    history = list((previous or {}).get("context", {}).get("cost_attempts", ()))

    def cost(measured):
        resources = (session.last_provider or {}).get("resources") or {}
        return {"elapsed_seconds": round(time.monotonic() - started, 3),
                "gpu_seconds": measured["gpu_seconds"], "tokens": measured["tokens"],
                "peak_vram_mib": resources.get("peak_vram_mib"), "retries": int(previous is not None)}
    receipts.pending(work_id, key, TASKS[tier], retry, "unavailable", context=pending)
    try:
        result = session.perform("vision", context, schema, validate=validate, stage="shot_review", tier=tier)
        result = validate(result)
        for row in candidates.values():
            _verify_bytes(row)
    except (ProduceError, ValueError, OSError, subprocess.SubprocessError) as exc:
        measured, charged = _actual(session, reserved)
        attempt = cost(measured)
        pending.update(review_usage=_serial(charged), measured_usage=_serial(measured), cost=attempt,
                       cost_attempts=[*history, attempt],
                       error_type=type(exc).__name__)
        if route["provider"] in providers.LOCAL_QWEN:
            pending["failure"] = str(exc)[:400]
        receipts.pending(work_id, key, TASKS[tier], retry, getattr(exc, "reason", "unavailable"), context=pending)
        return None, {"status": "PROVIDER_PENDING", "tier": tier, "pending_key": key, "route": route,
                      **({"failure": pending["failure"]} if "failure" in pending else {})}
    measured, charged = _actual(session, reserved)
    attempt = cost(measured)
    report = {"tier": tier, "route": route, "provider": session.last_provider, "director": session.receipt(),
              "review_usage": _serial(charged), "measured_usage": _serial(measured),
              "reserved_usage": _serial(reserved), "cost": attempt, "cost_attempts": [*history, attempt]}
    receipts.save(work_id, key, TASKS[tier], result, report)
    return {**result, **report, "key": key, "reused": False, "attempt_cost": attempt}, None


@providers.exclusive
def review(work_id, spec, rows, note, *, top_k=3, timeout=180, retry=(), resume=None):
    from clapperboard import object_continuity, storyboard_renderer, work

    if not 1 <= top_k <= 8 or not 1 <= len(rows) <= 8 or not 1 <= timeout <= 600:
        raise ValueError("Review needs 1 to 8 candidates, top-k between 1 and 8, and timeout between 1 and 600")
    if not note.strip() or len(note) > 4000 or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Review requires unique candidate IDs and an instruction of 1 to 4,000 characters")
    if resume is not None:
        resume = next((row for row in receipts.for_tasks(work_id, *TASKS.values())
                       if row["key"] == resume and _hash_preflight(row)), None)
        if resume is None or not retry or resume["retry_command"][1:] != list(retry)[1:]:
            raise ProduceError("Resume requires the same review command and a pending Basalt hash preflight receipt")
    caps = _budget(providers.selection(spec).get("review_budget"))
    direction = art_direction.active(spec)
    plan, plan_sha256 = {}, None
    if source := spec.get("production", {}).get("scene_plan"):
        root = work.manifest_path(work_id).parent.resolve()
        path = storyboard_renderer.source_file(root, source, ".json")
        plan_sha256 = sha256(path)
        plan = object_continuity.current_plan(root, spec)
        if sha256(path) != plan_sha256:
            raise ValueError("Theater scene plan changed while preparing candidate review")
    moments = art_direction.quality_moments(work_id, spec, direction, plan=plan)
    specs = art_direction.element_specs(direction)
    fields = ("theme", "visual_language", "locks") + art_direction.QUALITY
    prompt = {"note": note, "direction": ({key: direction[key] for key in fields if key in direction}
                                          if direction else None),
              "element_specs": [{"id": row["id"], "kind": row["kind"], "element": row["element"]}
                                for row in specs]}
    report = {"work": work_id, "T0": [], "T0_route": providers.stage_provider(spec, "shot_review", tier="T0"),
              "T0_usage": {"tokens": 0, "usd": "0", "gpu_seconds": 0}}
    started = time.monotonic()
    accepted = {}

    def finish(status, **details):
        report.update(status=status, **details, budget=budget_status(work_id, spec))
        key = receipts.key(work_id, "review_cascade", {"note": note, "top_k": top_k,
                           "candidates": [{"id": row["id"], "sha256": row["sha256"]} for row in rows]})
        receipts.save(work_id, key, "review_cascade", {"status": status}, report)
        return report | {"key": key}

    for row in rows:
        if shot := row.get("shot"):
            try:
                failure_codes.require_redo_budget(work_id, shot)
            except ProduceError as exc:
                return finish("REDO_LIMIT", requires_claude=True, reason=str(exc))
    for row in sorted(rows, key=lambda row: (row["sha256"], row["id"])):
        try:
            row = {**row, "quality_evidence": _quality_evidence(row, plan, plan_sha256)}
            metrics = technical_gate(row, spec)
            _detail_frames({**row, "metrics": metrics})
        except (ValueError, KeyError, OSError, ProduceError, subprocess.SubprocessError) as exc:
            report["T0"].append({"id": row["id"], "status": "REJECT", "reason": str(exc)[:300]})
            continue
        try:
            measured = _measure_candidate(row, specs)
        except (ValueError, KeyError, OSError, ProduceError, subprocess.SubprocessError) as exc:
            # Measurement is advisory evidence; T2 still judges the pixels it can see.
            measured = {"error": str(exc)[:200]}
        identity = (row["sha256"], row.get("shot"), row.get("edit_frame"))
        if identity in accepted:
            report["T0"].append({"id": row["id"], "status": "DUPLICATE", "same_as": accepted[identity]["id"]})
            continue
        local = moments.get(row.get("shot"), [])
        if row["kind"] == "image" or row.get("edit_frame") is not None:
            local = [moment for moment in local if moment["frame"] == row.get("edit_frame")]
        elif metrics.get("frames") != row["quality_evidence"].get("shot_frames"):
            local = []
        accepted[identity] = {**row, "metrics": metrics, "impossible_moment": local,
                              **({"spec_measurements": measured} if measured else {}),
                              **({"spec_residuals": _spec_residuals(specs, measured)}
                                 if measured and specs else {}),
                              **({"dense_review": True} if specs else {})}
        report["T0"].append({"id": row["id"], "status": "PASS", "metrics": metrics,
                             **({"spec_measurements": measured} if measured else {})})

    report["T0_usage"].update(elapsed_seconds=round(time.monotonic() - started, 3), peak_vram_mib=0, retries=0)

    if not accepted:
        return finish("T0_REJECTED")
    spec_ids = [row["id"] for row in specs]
    shot_ids = sorted({row["shot"] for row in accepted.values() if row.get("shot")})
    candidates = {f"candidate_{index}": row for index, row in enumerate(accepted.values(), 1)}
    screening, stop = _run_tier(work_id, spec, "T1", candidates, prompt, caps, timeout, list(retry), resume=resume,
                                spec_ids=spec_ids, shot_ids=shot_ids)
    if stop:
        return finish(**stop)
    report["T1"] = screening
    ranked = screening["ranking"]
    top = [row for row in ranked if row["verdict"] == "PASS" and row["confidence"] >= CONFIDENCE][:top_k]
    uncertain = [row for row in ranked if row["confidence"] < CONFIDENCE or
                 (row["verdict"] == "REVISE" and candidates[row["id"]].get("critical")) or
                 candidates[row["id"]]["metrics"].get("needs_review")]
    chosen = list({row["id"]: row for row in (*top, *uncertain)}.values())
    report["shortlist"] = [{"id": candidates[row["id"]]["id"], "kind": "CANDIDATE",
                            "confidence": row["confidence"]} for row in top]
    report["escalation"] = [candidates[row["id"]]["id"] for row in uncertain]
    if not chosen:
        return finish("T1_REVISE")
    finalist = {row["id"]: candidates[row["id"]] for row in chosen}
    final, stop = _run_tier(work_id, spec, "T2", finalist, prompt, caps, timeout, list(retry),
                            observations=chosen, resume=resume, spec_ids=spec_ids, shot_ids=shot_ids)
    if stop:
        return finish(**stop)
    report["T2"] = final
    decisions = []
    for row in final["decisions"]:
        candidate = candidates[row["id"]]
        shot = candidate.get("shot") or candidate["id"]
        decision = {**row, "id": candidate["id"], "shot": shot}
        if row["decision"] == "REVISE" and row.get("element"):
            decision["note"] = f"{shot} / {row['element']}: {row['note']}"
        decisions.append(decision)
    result = finish("COMPLETE", decisions=decisions)
    _remember(work_id, spec, result, candidates, specs)
    return result
