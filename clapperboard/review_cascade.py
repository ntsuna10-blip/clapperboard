"""Batch candidate review over the work's existing director receipts and provider routing."""

from decimal import Decimal
from fractions import Fraction
import json
import math
from pathlib import Path
import subprocess

from clapperboard import (ai_review, art_direction, audio_check, deepseek, director_providers as providers,
                          director_receipts as receipts, external_budget, headless, scene_plan, upscale)
from clapperboard.produce import FFMPEG, FFPROBE, ProduceError, sha256

TASKS = {tier: f"candidate_review_{tier.lower()}" for tier in ("T1", "T2")}
LIMITS = ("tokens", "usd", "gpu_seconds")
CONFIDENCE = 0.8
MAX_OUTPUT = 2400
MODEL_HASH_PREFLIGHT = "Basalt preflight blocked: MODEL_SHA256_MISMATCH"
MODEL_READ_PREFLIGHT = "Basalt preflight blocked: HARDWARE_READ_INSTABILITY"


def _tool(executable, args):
    return subprocess.run([str(executable), *map(str, args)], capture_output=True, check=True,
                          timeout=120, **headless.options())


def _verify_bytes(row):
    if sha256(Path(row["path"])) != row["sha256"]:
        raise ValueError("Candidate bytes do not match their receipt")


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
    result = _tool(FFMPEG, ["-nostdin", "-hide_banner", "-v", "info" if filters else "error", "-xerror", "-i", path,
                           "-map", "0:v:0", "-map", "0:a?", *(["-vf", ",".join(filters)] if filters else []),
                           "-f", "null", "-"])
    if b"black_start:" in result.stderr or b"freeze_start:" in result.stderr:
        raise ValueError("Black or frozen interval exceeds its contract")
    if "max_flicker" in expected:
        _, actual["flicker"] = upscale._flicker(path, 120)
        if actual["flicker"] > expected["max_flicker"]:
            raise ValueError("Adjacent-frame luma variation exceeds its contract")
    if expected.get("delivery_audio"):
        level = audio_check.measure(path)
        actual["loudness"] = {key: level[key] for key in ("integrated_lufs", "true_peak_dbtp")}
        if level["warnings"]:
            raise ValueError("Delivery audio fails the configured loudness reference")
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
    _verify_bytes(row)
    return actual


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
    gpu_seconds = resources.get("elapsed_seconds")
    if "wall_seconds" in resources and "wait_s" in resources:
        gpu_seconds = max(0, resources["wall_seconds"] - resources["wait_s"])
    cost = requests[-1].get("estimated_cost_usd") if requests else None
    actual = {"tokens": tokens if type(tokens) is int and tokens >= 0 else None,
              "usd": external_budget.amount(cost) if cost is not None else None,
              "gpu_seconds": gpu_seconds if type(gpu_seconds) in (int, float) and math.isfinite(gpu_seconds) and gpu_seconds >= 0 else None}
    return actual, {name: actual[name] if actual[name] is not None else reserved[name] for name in LIMITS}


def _schema(tier, ids):
    properties = {"id": {"type": "string", "enum": ids}, "note": scene_plan._string(180)}
    if tier == "T1":
        key = "ranking"
        properties.update(verdict=scene_plan._choice(("PASS", "REVISE")), confidence=scene_plan._number(0, 1))
    else:
        key = "decisions"
        properties.update(decision=scene_plan._choice(("ADOPT", "REVISE")))
    return key, scene_plan._object({key: scene_plan._array(scene_plan._object(properties), len(ids), len(ids))})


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
            indexes = sorted({0, count // 2, count - 1})
            select = "+".join(f"eq(n\\,{index})" for index in indexes)
            graph = f"select={select},scale=256:-2,tile={len(indexes)}x1"
            _tool(FFMPEG, ["-nostdin", "-v", "error", "-xerror", "-y", "-i", source,
                           "-vf", graph, "-frames:v", 1, "-update", 1, path])
            if details := _detail_frames(row):
                _append_details(path, source, details)
        images[code] = {"path": str(path), "sha256": sha256(path)}
    return images


def _run_tier(work_id, spec, tier, candidates, prompt, caps, timeout, retry, *, observations=(), resume=None):
    session = providers.Session(spec, timeout=timeout)
    route = session.route("shot_review", tier=tier)
    ids = list(candidates)
    field, schema = _schema(tier, ids)
    summary = {code: {"sha256": row["sha256"], "metrics": row["metrics"],
                      **({"detail_frames": details} if (details := _detail_frames(row)) else {})}
               for code, row in candidates.items()}
    system = ("Rank the candidate images by the brief. Give PASS or REVISE and a confidence between 0 and 1 "
              "with at most two decimal places. Use each candidate ID exactly once, with one short observation. "
              "Do not adopt or create anything." if tier == "T1" else
              "Give the final director decision for each supplied candidate: ADOPT or REVISE, with a concrete note. "
              "Use each supplied candidate ID exactly once. Judge the images yourself. "
              "The screening and technical evidence is advisory. Never claim user acceptance.")
    if any("detail_frames" in item for item in summary.values()):
        system += " The lower row contains labelled detail crops from the same verified clip, not additional events."
    body = {"instruction": prompt, "candidates": summary, "screening": observations}
    context = {"messages": [{"role": "system", "content": system},
                            {"role": "user", "content": json.dumps(body, ensure_ascii=False, separators=(",", ":"))}],
               "schema_name": TASKS[tier], "max_tokens": MAX_OUTPUT, "no_thinking": True}
    key = receipts.key(work_id, TASKS[tier], {"context": context, "schema": schema,
                       "route": route, "director": session.receipt_selection(), "media_contract": 1,
                       "weight": ai_review.DEFAULT_MODEL_SHA256 if route["provider"] == providers.BASALT else None})

    def validate(value):
        providers.check_shape(value, schema)
        if sorted(item["id"] for item in value[field]) != sorted(ids) or any(not item["note"].strip() for item in value[field]):
            raise ValueError("Candidate review must account for every image exactly once")
        return value

    if saved := receipts.load(work_id, key):
        validated = validate(saved["plan"])
        receipts.reuse(work_id, key)
        return {**validated, **saved["report"], "key": key, "reused": True}, None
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
    receipts.pending(work_id, key, TASKS[tier], retry, "unavailable", context=pending)
    try:
        result = session.perform("vision", context, schema, validate=validate, stage="shot_review", tier=tier)
        result = validate(result)
        for row in candidates.values():
            _verify_bytes(row)
    except (ProduceError, ValueError, OSError, subprocess.SubprocessError) as exc:
        measured, charged = _actual(session, reserved)
        pending.update(review_usage=_serial(charged), measured_usage=_serial(measured), error_type=type(exc).__name__)
        if route["provider"] == providers.BASALT:
            pending["failure"] = str(exc)[:400]
        receipts.pending(work_id, key, TASKS[tier], retry, getattr(exc, "reason", "unavailable"), context=pending)
        return None, {"status": "PROVIDER_PENDING", "tier": tier, "pending_key": key, "route": route,
                      **({"failure": pending["failure"]} if "failure" in pending else {})}
    measured, charged = _actual(session, reserved)
    report = {"tier": tier, "route": route, "provider": session.last_provider, "director": session.receipt(),
              "review_usage": _serial(charged), "measured_usage": _serial(measured),
              "reserved_usage": _serial(reserved)}
    receipts.save(work_id, key, TASKS[tier], result, report)
    return {**result, **report, "key": key, "reused": False}, None


@providers.exclusive
def review(work_id, spec, rows, note, *, top_k=3, timeout=180, retry=(), resume=None):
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
    prompt = {"note": note, "direction": {k: direction[k] for k in ("theme", "visual_language", "locks")}
              if direction else None}
    report = {"work": work_id, "T0": [], "T0_route": providers.stage_provider(spec, "shot_review", tier="T0"),
              "T0_usage": {"tokens": 0, "usd": "0", "gpu_seconds": 0}}
    accepted = {}
    for row in sorted(rows, key=lambda row: (row["sha256"], row["id"])):
        try:
            metrics = technical_gate(row, spec)
            _detail_frames({**row, "metrics": metrics})
        except (ValueError, KeyError, OSError, ProduceError, subprocess.SubprocessError) as exc:
            report["T0"].append({"id": row["id"], "status": "REJECT", "reason": str(exc)[:300]})
            continue
        if row["sha256"] in accepted:
            report["T0"].append({"id": row["id"], "status": "DUPLICATE", "same_as": accepted[row["sha256"]]["id"]})
            continue
        accepted[row["sha256"]] = {**row, "metrics": metrics}
        report["T0"].append({"id": row["id"], "status": "PASS", "metrics": metrics})

    def finish(status, **details):
        report.update(status=status, **details, budget=budget_status(work_id, spec))
        key = receipts.key(work_id, "review_cascade", {"note": note, "top_k": top_k,
                           "candidates": [{"id": row["id"], "sha256": row["sha256"]} for row in rows]})
        receipts.save(work_id, key, "review_cascade", {"status": status}, report)
        return report | {"key": key}

    if not accepted:
        return finish("T0_REJECTED")
    candidates = {f"candidate_{index}": row for index, row in enumerate(accepted.values(), 1)}
    screening, stop = _run_tier(work_id, spec, "T1", candidates, prompt, caps, timeout, list(retry), resume=resume)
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
                            observations=chosen, resume=resume)
    if stop:
        return finish(**stop)
    report["T2"] = final
    decisions = [{**row, "id": candidates[row["id"]]["id"]} for row in final["decisions"]]
    return finish("COMPLETE", decisions=decisions)
