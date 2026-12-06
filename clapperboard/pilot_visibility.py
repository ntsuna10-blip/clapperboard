"""Bind a storyboard shot's observed pixels and director verdict to the same pilot still."""
import argparse
from copy import deepcopy
import json
from pathlib import Path

from clapperboard import director_providers, director_receipts, geometry_visibility, scene_plan, shot_review, work
from clapperboard.produce import ProduceError, digest, sha256


TASK = "pilot_visibility"
INSTRUCTION = (
    "Review this single pilot still against the authored shot description. Identify visible evidence for "
    "the intended subjects and their relationship. ADOPT only when they are recognizable at the intended "
    "distance and composition. A detail shot can show only the specified detail; a distant point can be "
    "appropriate when requested. REVISE when a required subject is absent, ambiguous or occluded. "
    "Do not infer what is off-screen. Give one concrete reason based on the pixels."
)
VERDICT = scene_plan._object({"decision": scene_plan._choice(("ADOPT", "REVISE")),
                              "reason": scene_plan._string(500)})


def pinned_plan(identity):
    source = identity.get("scene_plan")
    if not source:
        return {}
    path = Path(source["path"])
    if sha256(path) != source["sha256"]:
        raise ProduceError("Pilot scene plan changed")
    return json.loads(path.read_bytes())


def required(plan):
    return ((plan.get("director", {}).get("provider") or {}).get("name") == director_providers.BASALT
            or any("visible_subjects" in shot for shot in plan.get("shots", []))
            or any("camera_space" in obj or "surface_of" in obj for obj in plan.get("objects", [])))


def subjects(shot, objects):
    if shot.get("visible_subjects"):
        return shot["visible_subjects"]
    subject = shot.get("subject_id") or shot.get("dof", {}).get("focus_target")
    if not isinstance(subject, str) or subject not in objects:
        raise ProduceError(f"{shot['id']}: declare visible_subjects in the scene plan before review")
    # A named optical target in an older plan may occupy very little of a wide frame.
    # Use its authored minimum height when present; the director still judges recognizability.
    low = shot.get("subject_height_range", scene_plan.SHOT_SIZE_RANGES.get(shot.get("shot_size"), [0.1]))[0]
    return [{"id": subject, "min_area": min(0.1, max(0.00001, low * low / 8)), "min_contrast": 0.02}]


def _shot_input(run, config, identity, shot):
    evidence, path = shot_review.evidence(run, config, shot["id"])
    plan = pinned_plan(identity)
    targets = subjects(shot, {item["id"] for item in plan["objects"]})
    groups = {row["id"]: sorted({row["id"], *row.get("members", [])}) for row in targets}
    frame = {"shot": shot["id"], "frame": evidence["frame"], "path": str(path),
             "sha256": evidence["sha256"], "subjects": groups}
    return frame, targets


def passed(observations, targets):
    for row in targets:
        measured = observations[row["id"]]
        if not (measured["area_fraction"] >= row["min_area"] and measured["contrast"] >= row["min_contrast"]):
            return False
        if "min_frame_margin" in row and not geometry_visibility.inside_pixel_margin(
            measured.get("pixel_bounds"), row["min_frame_margin"]
        ):
            return False
    return True


def _retained_review(work_id, inputs, identity, origin, archives):
    """Find the nearest prior verdict along this cut's actual retention chain."""
    from clapperboard import retained_shots

    name = inputs["shot"]
    selection = identity.get("retained", {})
    reference = selection.get("shots", {}).get(name)
    seen = {inputs["take"]}
    while name in selection.get("shots", {}) and (prior_take := selection.get("take")):
        if prior_take in seen:
            raise ProduceError(f"{name}: cyclic retained pilot history")
        if selection["shots"][name] != reference or reference["still_sha256"] != inputs["rgb_sha256"]:
            raise ProduceError(f"{name}: retained pilot pixels or origin changed")
        seen.add(prior_take)
        run = work.run_dir(work_id, prior_take)
        if prior_take not in archives:
            path = work.external_path(run, "render_config.json")
            if not path.is_file():
                return None
            archived = json.loads(path.read_bytes())
            archives[prior_take] = archived, digest(archived)
        config, checksum = archives[prior_take]
        renderer = config["plugins"]["renderer"]
        prior_inputs = {**inputs, "take": prior_take, "config_sha256": checksum}
        key = director_receipts.key(work_id, TASK, prior_inputs)
        receipt = director_receipts.load(work_id, key)
        if receipt is not None:
            prior_origin = retained_shots.shot_sources(renderer).get(name, renderer)
            evidence, path = shot_review.evidence(run, config, name)
            if (prior_origin != origin or evidence["frame"] != inputs["frame"]
                    or evidence["sha256"] != inputs["rgb_sha256"]):
                raise ProduceError(f"{name}: previous review differs from the retained cut")
            return key, receipt, prior_inputs, (run, config, path)
        selection = renderer.get("retained", {})
    return None


def _measure(run, config, frame, blender, *, prior, cached_only, options):
    from clapperboard import pilot_observed

    if prior is not None:
        old_run, old_config, old_path = prior
        locations = [(run, config, frame), (old_run, old_config, {**frame, "path": str(old_path)})]
        for directory, candidate, still in locations:
            try:
                return pilot_observed.measure(directory, candidate, [still], blender, cached_only=True, **options)
            except pilot_observed.MissingObservation:
                if directory == old_run and cached_only:
                    raise
    return pilot_observed.measure(run, config, [frame], blender, cached_only=cached_only, **options)


def inspect(work_id, take, run, config, spec, blender, *, shot_ids=None, cached_only=False, observed_only=False,
            intent=None, geometry_passes=False, depth_range=None):
    from clapperboard import retained_shots

    identity = config["plugins"]["renderer"]
    plan = pinned_plan(identity)
    if intent is not None and (intent.get("take") != take or intent.get("plan_sha256") != scene_plan.checksum(plan)):
        raise ProduceError("Visibility comparison intent does not match this pilot")
    if not required(plan):
        return {}
    by_id = {shot["id"]: shot for shot in plan["shots"]}
    selected = list(by_id) if shot_ids is None else shot_ids
    if not selected or len(set(selected)) != len(selected) or set(selected) - by_id.keys():
        raise ProduceError("Choose unique shot IDs from this take")
    sources = retained_shots.shot_sources(identity) if identity.get("retained") else {}
    report = {}
    archives = {}
    for name in selected:
        source = sources.get(name, identity)
        origin_plan = pinned_plan(source)
        authored = next(shot for shot in origin_plan["shots"] if shot["id"] == name)
        if intent is not None:
            if source is not identity or name not in intent.get("shots", {}):
                raise ProduceError(f"{name}: comparison needs a matching original shot")
            authored = {**authored, "visible_subjects": intent["shots"][name]}
            candidate = {**plan, "shots": [authored if s["id"] == name else s for s in plan["shots"]]}
            scene_plan.validate(candidate)
        geometry_visibility.require_geometry({**origin_plan, "shots": [authored]})
        frame, targets = _shot_input(run, config, source, authored)
        prior = None
        if not observed_only:
            inputs = {"take": take, "shot": name, "frame": frame["frame"], "rgb_sha256": frame["sha256"],
                      "config_sha256": digest(config), "plan_sha256": source["scene_plan"]["sha256"],
                      "targets": targets, "instruction": INSTRUCTION, "schema": VERDICT,
                      "director": director_providers.public_selection(director_providers.selection(spec))}
            key = director_receipts.key(work_id, TASK, inputs)
            receipt = director_receipts.load(work_id, key)
            if receipt is None and name in sources:
                previous = _retained_review(work_id, inputs, identity, source, archives)
                if previous is not None:
                    key, receipt, inputs, prior = previous
        bounds = {}
        check_assets = any("asset" in obj and obj.get("camera_space") != "visible_interior" for obj in origin_plan["objects"])
        options = {"asset_bounds": bounds} if check_assets else {}
        passes = {}
        if geometry_passes:
            options.update(passes=passes, depth_range=depth_range)
        observations = _measure(run, config, frame, blender, prior=prior, cached_only=cached_only, options=options)[name]
        if check_assets:
            geometry_visibility.require_asset_clearance(origin_plan, authored, bounds[name])
        measured = passed(observations, targets)
        report[name] = {"subjects": observations, "thresholds": targets, "observed_pass": measured,
                        "frame": frame["frame"], "rgb_sha256": frame["sha256"]}
        if geometry_passes:
            report[name]["geometry_passes"] = passes[name]
        if observed_only:
            continue
        if prior is not None:
            report[name]["review_take"] = inputs["take"]
        if receipt is None and cached_only:
            raise ProduceError(f"{name}: run pilot-visibility for this take before render")
        if receipt is None:
            evidence = {"pilot": {"path": frame["path"], "sha256": frame["sha256"]}}
            session = director_providers.Session(spec, timeout=180,
                progress_dir=director_receipts.attempt_directory(work_id, key))
            body = {"shot": name, "description": authored["description"], "subjects": list(frame["subjects"])}
            request = {"messages": [{"role": "system", "content": INSTRUCTION},
                                    {"role": "user", "content": json.dumps(body, ensure_ascii=False)}],
                       "review_images": evidence, "schema_name": TASK, "gpu_wait_seconds": 180,
                       "max_tokens": 320, "no_thinking": True}
            result = session.perform("vision", request, VERDICT, stage="shot_review")
            provenance = session.last_provider
            if provenance.get("sent_images", {}).get("pilot", {}).get("source_sha256") != frame["sha256"]:
                raise ProduceError("The director did not receive the verified representative frame")
            receipt = director_receipts.save(work_id, key, TASK, result, {
                "input_sha256": digest(inputs), "take": take, "shot": name, "frame": frame["frame"],
                "rgb_sha256": frame["sha256"], "provenance": provenance,
                "stage_providers": session.stage_routes}, create_only=True)
        proof = receipt["report"]
        scene_plan._validate_shape(receipt["plan"], VERDICT, "pilot verdict")
        if (receipt["task"] != TASK or proof.get("input_sha256") != digest(inputs)
                or proof.get("provenance", {}).get("sent_images", {}).get("pilot", {}).get("source_sha256") != frame["sha256"]):
            raise ProduceError(f"{name}: stale or mismatched pilot review")
        report[name].update(receipt=key, vision=receipt["plan"],
                            accepted=measured and receipt["plan"]["decision"] == "ADOPT")
    return report


def fit_take(work_id, spec, plan_path, raw, intent):
    """Fit selected cuts against the verified pixels of their parent pilot."""
    from clapperboard import art_direction, geometry_visibility, pilot_observed, plan_fit, storyboard_renderer

    if set(intent) - {"take", "plan_sha256", "shots", "objects"} or not intent.get("shots"):
        raise ProduceError("Visibility fit needs take, plan_sha256 and per-shot visible_subjects")
    parent = json.loads(raw)
    if intent["plan_sha256"] != scene_plan.checksum(parent):
        raise ProduceError("Visibility intent refers to another scene plan")
    run = work.run_dir(work_id, intent["take"])
    config = work.renderer_config(run, spec)
    identity = config["plugins"]["renderer"]
    if (identity["scene_plan"]["sha256"] != sha256(plan_path)
            or not (run / "pilot-reel.job.json").is_file()):
        raise ProduceError("A completed pilot of the current plan is required")
    retained = identity.get("retained", {}).get("shots", {})
    selected = intent["shots"]
    if not isinstance(selected, dict) or set(selected) & retained.keys():
        raise ProduceError("Visibility fit needs shots from the current scene")
    plan = deepcopy(parent)
    objects = {obj["id"]: obj for obj in plan["objects"]}
    tags = intent.get("objects", {})
    for name, fields in tags.items():
        if name not in objects or not fields or set(fields) - {"camera_space", "surface_of"}:
            raise ProduceError("Invalid geometry role in visibility intent")
        objects[name].update(fields)
    shots = {shot["id"]: shot for shot in plan["shots"]}
    if set(selected) - shots.keys():
        raise ProduceError("Unknown shot in visibility intent")
    for name in selected:
        shot_review.assert_unlocked(work_id, name, scene_plan.checksum(shots[name]))
        shots[name]["visible_subjects"] = selected[name]
    scene_plan.validate(plan, spec["locked"])
    partial = {**plan, "shots": [shots[name] for name in selected]}
    direction = art_direction.active(spec) or {}
    locks = direction.get("locks", {})
    observations = {}
    asset_bounds = {}
    input_frames = {}
    for shot in partial["shots"]:
        row, _ = _shot_input(run, config, identity, shot)
        input_frames[shot["id"]] = {k: row[k] for k in ("shot", "frame", "sha256", "subjects")}
        observations.update(pilot_observed.measure(run, config, [row], identity["blender"]["path"],
                                                  asset_bounds=asset_bounds))
    changes = plan_fit.fit_observed(partial, observations, locks, asset_bounds_by_shot=asset_bounds)
    changes.extend(plan_fit.fit_visibility(partial, locks))
    geometry_visibility.require_geometry(partial)
    if any(a["location"] != b["location"] for a, b in zip(plan["objects"], parent["objects"], strict=True)):
        for shot in parent["shots"]:
            shot_review.assert_unlocked(work_id, shot["id"], scene_plan.checksum(shot))
        if any(shot["locked"] or shot.get("locks", {}).get("framing") for shot in parent["shots"]):
            raise ProduceError("A locked shot shares the scene geometry")
    plan["revision"] += 1
    scene_plan.validate(plan, spec["locked"])
    storyboard_renderer.verify_inputs(identity)
    return plan, {"work": work_id, "status": "OK", "mode": "pilot_visibility_fit",
                  "source_take": intent["take"], "source_config_sha256": digest(config),
                  "parent_plan_sha256": intent["plan_sha256"], "thresholds": selected,
                  "input_frames": input_frames, "observations": observations,
                  "adjustments": changes, "acceptance": "NEW_PILOT_REQUIRED"}


def require(work_id, take, run, config, spec, blender):
    results = inspect(work_id, take, run, config, spec, blender, cached_only=True)
    failed = [name for name, row in results.items() if not row["accepted"]]
    if failed:
        raise ProduceError("Pilot visibility requires revision: " + ", ".join(failed))
    return {name: row["receipt"] for name, row in results.items()}


@director_providers.exclusive
def review(work_id, take, shots=None, observed_only=False, intent=None, *, geometry_passes=False, depth_range=None):
    spec = work.manifest(work_id)
    run = work.run_dir(work_id, take)
    config = shot_review.configuration(run) if intent is not None else work.renderer_config(run, spec)
    if not (run / "pilot-reel.job.json").is_file() or not required(pinned_plan(config["plugins"]["renderer"])):
        raise ProduceError("Run a storyboard pilot with named visibility subjects first")
    return inspect(work_id, take, run, config, spec, work.configured_tools(["blender"])["blender"],
                   shot_ids=shots, observed_only=observed_only, intent=intent,
                   geometry_passes=geometry_passes, depth_range=depth_range)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="clapperboard pilot-visibility",
                                     description="核對試拍的物件遮罩、亮度對比與 Qwen4 視覺判決")
    parser.add_argument("work")
    parser.add_argument("--take", required=True)
    parser.add_argument("--shot", action="append")
    parser.add_argument("--observed-only", action="store_true", help="只量測遮罩與對比，供導演擬合使用")
    parser.add_argument("--control-take", help="生成影像試拍所對應的已覆審 Blender 控制試拍")
    parser.add_argument("--intent", type=Path, help="以綁定原分鏡雜湊的導演門檻比較既有試拍")
    parser.add_argument("--passes", action="store_true", help="輸出 Blender 幾何 EXR、控制圖、骨架與射線可見率")
    parser.add_argument("--depth-range", nargs=2, metavar=("NEAR", "FAR"), type=float,
                        help="指定深度控制圖的近遠界（場景單位）")
    args = parser.parse_args(argv)
    if args.passes and not args.observed_only:
        parser.error("--passes requires --observed-only")
    if args.depth_range and not args.passes:
        parser.error("--depth-range requires --passes")
    from clapperboard import image_first

    try:
        if (image_first.batch_directory(args.work, args.take) / "request.json").is_file():
            if args.intent or args.passes:
                parser.error("--intent and --passes apply to Blender pilots")
            rows = image_first.review_visibility(args.work, args.take, shots=args.shot,
                        observed_only=args.observed_only, control_take=args.control_take)
        else:
            if args.control_take:
                parser.error("--control-take applies to image-first pilots")
            intent = json.loads(args.intent.read_bytes()) if args.intent else None
            rows = review(args.work, args.take, args.shot, args.observed_only, intent,
                          geometry_passes=args.passes, depth_range=args.depth_range)
    except (OSError, ValueError, ProduceError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(rows, indent=2, ensure_ascii=False))
    return 0 if all(row.get("accepted", row["observed_pass"]) for row in rows.values()) else 1
