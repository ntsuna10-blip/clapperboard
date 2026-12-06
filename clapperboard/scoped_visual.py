"""Render scene layers and constrain an existing workflow result to the authored scope."""
from hashlib import sha256 as sha256_bytes
from pathlib import Path
import json
import subprocess
import tempfile

from clapperboard import headless, krea_edit, object_continuity, scene_state, storyboard_renderer, visual, work
from clapperboard.produce import FFMPEG, FFPROBE, digest, sha256


def _checked(directory, record):
    path = work.external_path(directory.resolve(), record["path"])
    if not path.is_file() or sha256(path) != record["sha256"]:
        raise ValueError(f"Layer or candidate evidence changed: {record['path']}")
    return path


def _source(work_id, shot_id):
    spec = work.manifest(work_id)
    source = work.manifest_path(work_id).parent.resolve()
    plan = object_continuity.current_plan(source, spec)
    shot = next((row for row in plan.get("shots", ()) if row["id"] == shot_id), None)
    if shot is None:
        raise ValueError("Layer capture requires a shot in the active authored scene plan")
    return spec, source, plan, shot


def _rendered_plate(work_id, take, spec, shot_id, frame, scene_sha256):
    run = work.run_dir(work_id, take)
    config = work.renderer_config(run, spec)["plugins"]["renderer"]
    if config.get("scene", {}).get("sha256") != scene_sha256:
        raise ValueError("Source take was rendered against a different Blender scene")
    offset = 0
    for shot in config["shots"]:
        low, high = shot["start_frame"], shot["end_frame"]
        if shot["id"] == shot_id and low <= frame <= high:
            output = work.renderer_work_dir(run)
            path = work.external_path(output, f"frames/{offset + frame - low:04d}.png")
            cache = work.external_path(output, f"cache/{shot['cache_key']}/{frame}.png")
            checksum = storyboard_renderer.verified_hash(cache)
            if (not checksum or not path.is_file() or sha256(path) != checksum or not object_continuity.verify_frame(
                    cache, shot.get("object_continuity", {}), frame, checksum)):
                raise ValueError("Source take has no verified rendered plate for this frame")
            return path, checksum
        offset += high - low + 1
    raise ValueError("Source take does not contain this shot and frame")


def layers(work_id, shot_id, run, frame=None, width=None, height=None, from_take=None):
    from clapperboard import theater_semantics

    spec, source, plan, shot = _source(work_id, shot_id)
    props = theater_semantics.generation_props(work_id, shot_id, spec=spec).get(shot_id, {})
    width = spec["locked"]["width"] if width is None else width
    height = spec["locked"]["height"] if height is None else height
    if not (4 <= width <= spec["locked"]["width"] and 4 <= height <= spec["locked"]["height"]):
        raise ValueError("Control dimensions must be within the locked film dimensions")
    if width * spec["locked"]["height"] != height * spec["locked"]["width"]:
        raise ValueError("Control layers must use the same aspect ratio as the film")
    frame = (shot["start"] + shot["end"] - 1) // 2 if frame is None else frame
    if not shot["start"] <= frame < shot["end"]:
        raise ValueError("Frame is outside the selected shot")
    blender = work.configured_tools(["blender"])["blender"]
    config = storyboard_renderer.configuration(spec, source, blender, {
        "module_sha256": sha256(Path(storyboard_renderer.__file__)),
    }, resolve_device=False)["plugins"]["renderer"]
    scene, plan_file = config["scene"], config["scene_plan"]
    base_plate = None
    if from_take is not None:
        if [width, height] != [spec["locked"]["width"], spec["locked"]["height"]]:
            raise ValueError("A repair bound to an existing rendered plate uses full film dimensions")
        base_plate = _rendered_plate(work_id, from_take, spec, shot_id, frame, scene["sha256"])

    run.mkdir(parents=True, exist_ok=True)
    with visual.exclusive(run / ".decision.lock"):
        receipt = run / "receipt.json"
        script = Path(__file__).with_name("motion_controls.py")
        protected = scene_state.persistent_ids(plan, props.get("objects", {}))
        strategy = shot.get("production_strategy") or {}
        binding = {"work": work_id, "shot": shot_id, "frame": frame, "world_state_sha256": scene_state.authority(plan),
                   "layer_renderer_sha256": sha256(script), "blender": config["blender"],
                   "scene_sha256": scene["sha256"], "plan_sha256": plan_file["sha256"], "dimensions": [width, height]}
        if props:
            binding["prop_constraints"] = props
        if base_plate:
            binding["source_take"] = {"id": from_take, "path": str(base_plate[0]), "sha256": base_plate[1]}
        if receipt.is_file():
            prior = visual.load(receipt)
            if (prior["binding"] != binding or set(protected) - prior["masks"].keys()
                    or protected and strategy.get("allow") and not ("edit_mask" in prior or "edit_scope" in prior)):
                raise ValueError("Layer run ID is already bound to different inputs")
            _layer_paths(run, prior)
            return prior
        with tempfile.TemporaryDirectory(dir=run, prefix=".layers-") as scratch:
            target = Path(scratch) / "layers"
            command = [blender, "--background", scene["path"], "--disable-autoexec", "--python-exit-code", "1",
                       "--python", str(script), "--", plan_file["path"], shot_id, str(target), str(width),
                       str(height), "layers", str(frame)]
            if props:
                command.append(",".join(sorted(props["objects"])))
            with (run / "blender.log").open("ab") as log:
                code = subprocess.run(headless.command(command, blender=blender), stdout=log, stderr=subprocess.STDOUT,
                                      **headless.options(), check=False).returncode
            if code:
                raise ValueError(f"Blender layer capture failed; see {run / 'blender.log'}")
            data = visual.load(target / "receipt.json")
            if (data["world_state_sha256"] != binding["world_state_sha256"]
                    or data["scene"]["sha256"] != binding["scene_sha256"]
                    or data["scene_plan"]["sha256"] != binding["plan_sha256"]
                    or data["outputs"]["layers"]["frame"] != frame or data["dimensions"] != [width, height]):
                raise ValueError("Blender layer receipt does not match the requested frame and scene")
            if props and (set(data["protected_objects"]) != set(protected)
                          or set(protected) - data["layers"]["masks"].keys()):
                raise ValueError("Blender did not capture the complete persistent prop masks")
            record = {"schema": 1, "kind": "blender-scene-layers", "purpose": visual.CONTROL_VISUAL,
                      "binding": binding, "base": data["outputs"]["layers"],
                      "masks": data["layers"]["masks"], "depth": data["layers"]["depth"]}
            if "transmission" in data["layers"]:
                record["transmission"] = data["layers"]["transmission"]
            _layer_paths(target, record)
            for item in [record["base"], record["depth"], *record["masks"].values(),
                         *record.get("transmission", {}).get("masks", {}).values()]:
                visual.write(run / item["path"], (target / item["path"]).read_bytes())
            if base_plate:
                data = base_plate[0].read_bytes()
                if visual.digest(data) != base_plate[1]:
                    raise ValueError("The rendered base plate changed during layer capture")
                record["control"] = record["base"]
                record["base"] = {"frame": frame, "path": "source-frame.png", "sha256": base_plate[1]}
                visual.write(run / "source-frame.png", data)
            if protected and strategy.get("allow"):
                mask, _ = _edit_scope(run, record, strategy, protected, allow_empty=True)
                if any(mask):
                    mask_path = run / "edit-mask.png"
                    visual.write(mask_path, _encode_png(mask, width, height, "gray"))
                    if pixels(mask_path, width, height, "gray") != mask:
                        raise ValueError("Encoded edit mask changed the authorized pixels")
                    record["edit_mask"] = {"path": mask_path.name, "sha256": sha256(mask_path)}
                else:
                    record["edit_scope"] = {"status": "NO_ALLOWED_PIXELS", "route": "deterministic-first"}
        visual.save(receipt, record)
        return record


def _layer_paths(run, record):
    base = _checked(run, record["base"])
    _checked(run, record["depth"])
    if "control" in record:
        _checked(run, record["control"])
    if "edit_mask" in record:
        _checked(run, record["edit_mask"])
    for mask in record.get("transmission", {}).get("masks", {}).values():
        _checked(run, mask)
    return base, {identity: _checked(run, mask) for identity, mask in record["masks"].items()}


def pixels(path, width, height, pixel_format):
    info = subprocess.check_output([str(FFPROBE), "-v", "error", "-select_streams", "v:0",
                                    "-show_entries", "stream=width,height", "-of", "json", str(path)],
                                   **headless.options())
    stream, = json.loads(info)["streams"]
    if (stream["width"], stream["height"]) != (width, height):
        raise ValueError("Candidate or mask dimensions differ from the original control frame")
    raw = subprocess.check_output([str(FFMPEG), "-nostdin", "-v", "error", "-i", str(path), "-frames:v", "1",
                                   "-pix_fmt", pixel_format, "-f", "rawvideo", "pipe:1"], **headless.options())
    if len(raw) != width * height * (3 if pixel_format == "rgb24" else 1):
        raise ValueError("Incomplete image pixels")
    return raw


def _encode_png(data, width, height, pixel_format):
    return subprocess.check_output([
        str(FFMPEG), "-nostdin", "-v", "error", "-f", "rawvideo", "-pix_fmt", pixel_format, "-s", f"{width}x{height}",
        "-i", "pipe:0", "-frames:v", "1", "-c:v", "png", "-threads", "1", "-f", "image2pipe", "pipe:1",
    ], input=data, **headless.options())


def _edit_scope(directory, record, strategy, protected, *, allow_empty=False):
    width, height = record["binding"]["dimensions"]
    _, masks = _layer_paths(directory, record)
    front = {name: pixels(path, width, height, "gray") for name, path in masks.items()}
    through = {name: pixels(_checked(directory, item), width, height, "gray")
               for name, item in record.get("transmission", {}).get("masks", {}).items()}
    mask = scene_state.scope_mask(strategy, width, height, front, protected, through, allow_empty=allow_empty)
    return mask, scene_state.protected_masks(front, protected, through)


def motion_layers(work_id, shot, plan, props, size, directories, *, scene_sha256=None):
    """Bind one native scene-layer receipt to every frame of the authored shot."""
    frames = range(shot["start"], shot["end"])
    if len(directories) != len(frames):
        raise ValueError("Protected motion requires a native layer capture for every shot frame")
    protected = set(scene_state.persistent_ids(plan, props["objects"]))
    authority = scene_state.authority(plan)
    controls = []
    scene = scene_sha256
    for frame, directory in zip(frames, directories, strict=True):
        path = work.external_path(directory, "receipt.json")
        pin = sha256(path)
        record = visual.load(path)
        binding = record.get("binding", {})
        expected = {"work": work_id, "shot": shot["id"], "frame": frame, "dimensions": list(size),
                    "world_state_sha256": authority, "prop_constraints": props}
        current = binding.get("scene_sha256")
        if (record.get("kind") != "blender-scene-layers" or not current
                or any(binding.get(key) != value for key, value in expected.items())
                or protected - record.get("masks", {}).keys() or (scene is not None and scene != current)):
            raise ValueError(f"Native motion layers do not match protected authority at frame {frame}")
        scene = current
        base, _ = _layer_paths(directory, record)
        if sha256(path) != pin:
            raise ValueError(f"Native motion layer receipt changed at frame {frame}")
        controls.append({"frame": frame, "path": str(path), "sha256": pin,
                         "base": {"path": str(base), "sha256": record["base"]["sha256"]}})
    return controls


def motion_rgb_hashes(video, *, timeout):
    from clapperboard import upscale

    rows = upscale._ffmpeg("-i", video, "-map", "0:v:0", "-pix_fmt", "rgb24",
                           "-f", "framehash", "-hash", "sha256", "-", timeout=timeout)
    return [line.rsplit(",", 1)[-1].strip() for line in rows.decode("ascii").splitlines() if not line.startswith("#")]


def composite_motion(candidate, output, controls, size, strategy, protected, *, timeout, anchors=()):
    """Use the same authored keep-out matte as still repair, then prove RGB readback."""
    from clapperboard import upscale

    frames = len(controls)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".scope-") as scratch:
        stage = Path(scratch)
        upscale._ffmpeg("-i", candidate, "-map", "0:v:0", "-start_number", 0,
                        stage / "%04d.png", timeout=timeout)
        if len(list(stage.glob("*.png"))) != frames:
            raise ValueError("Prepared H3 clip does not match the protected frame span")
        hashes, observations = [], {}
        for index, pin in enumerate(controls):
            path = Path(pin["path"])
            if sha256(path) != pin["sha256"]:
                raise ValueError("Native motion layer receipt changed during composition")
            record = visual.load(path)
            mask, masks = _edit_scope(path.parent, record, strategy, protected, allow_empty=True)
            if index in anchors:
                mask = bytes(len(mask))
            source = _checked(path.parent, record["base"])
            image = stage / f"{index:04d}.png"
            base = pixels(source, *size, "rgb24")
            result, qc = scene_state.composite(base, pixels(image, *size, "rgb24"), mask, masks)
            _layer_paths(path.parent, record)
            if sha256(path) != pin["sha256"]:
                raise ValueError("Native motion layer receipt changed during composition")
            image.write_bytes(_encode_png(result, *size, "rgb24"))
            hashes.append(sha256_bytes(result).hexdigest())
            for identity, values in qc["protected_objects"].items():
                observations[identity] = observations.get(identity, 0) + values["candidate_changed_pixels"]
        joined = stage / "scoped.mp4"
        upscale._ffmpeg("-framerate", 24, "-i", stage / "%04d.png", "-i", candidate,
                        "-map", "0:v:0", "-map", "1:a?", "-c:v", "libx264rgb", "-crf", 0,
                        "-c:a", "copy", joined, timeout=timeout)
        if motion_rgb_hashes(joined, timeout=timeout) != hashes:
            raise ValueError("Encoded protected H3 clip changed scoped RGB pixels")
        joined.replace(output)
    return {"frames": frames, "frame_rgb_sha256": hashes, "output_changes_outside_scope": 0,
            "protected_objects": {identity: {"candidate_changed_pixels": drift, "output_changed_pixels": 0}
                                  for identity, drift in observations.items()}}


def require_layer_inputs(directory, record, work_id, shot_id, inputs):
    """Verify the exact plate and keep-out mask before spending on a candidate."""
    if (record.get("kind") != "blender-scene-layers"
            or (record["binding"]["work"], record["binding"]["shot"]) != (work_id, shot_id)):
        raise ValueError("Layer evidence does not belong to the requested work and shot")
    from clapperboard import theater_semantics

    spec, _, plan, _ = _source(work_id, shot_id)
    if record["binding"]["world_state_sha256"] != scene_state.authority(plan):
        raise ValueError("Layer evidence belongs to a previous scene authority")
    props = theater_semantics.generation_props(work_id, shot_id, spec=spec).get(shot_id, {})
    if props and (record["binding"].get("prop_constraints") != props
                  or set(scene_state.persistent_ids(plan, props["objects"])) - record["masks"].keys()):
        raise ValueError("Capture fresh Blender layers for the current persistent props")
    if props:
        _layer_paths(directory, record)
    required = [record["base"]]
    if props or scene_state.persistent_ids(plan):
        if record.get("edit_scope", {}).get("status") == "NO_ALLOWED_PIXELS":
            raise ValueError("Every candidate pixel is protected or outside scope; use the deterministic shot")
        if "edit_mask" not in record:
            raise ValueError("Capture the persistent prop edit mask with workflow layers first")
        required.append(record["edit_mask"])
    hashes = {item["sha256"] for item in inputs.values()}
    for item in required:
        _checked(directory, item)
        if item["sha256"] not in hashes:
            raise ValueError(f"Workflow inputs must include the exact {item['path']}")


def repair(work_id, layer_dir, candidate_dir, run, candidate_index=0):
    layer_receipt, candidate_receipt = layer_dir / "receipt.json", candidate_dir / "receipt.json"
    layer_record, candidate = map(visual.load, (layer_receipt, candidate_receipt))
    if layer_record.get("kind") != "blender-scene-layers" or candidate.get("kind") != "comfy-workflow-run":
        raise ValueError("Repair requires a Blender layer capture and a ComfyUI workflow execution")
    binding = layer_record["binding"]
    shot_id = binding["shot"]
    if candidate.get("binding_sha256") != digest(candidate["binding"]):
        raise ValueError("Workflow execution binding changed")
    if (layer_pin := candidate["binding"].get("layer")) and layer_pin["sha256"] != sha256(layer_receipt):
        raise ValueError("The candidate used a different layer capture")
    _, _, plan, shot = _source(work_id, shot_id)
    strategy = shot.get("production_strategy")
    if strategy is None or not strategy["allow"]:
        raise ValueError("No director-authored appearance scope for this shot")
    if (binding["work"] != work_id or binding["world_state_sha256"] != scene_state.authority(plan)
            or candidate["binding"]["work"] != work_id or candidate["binding"]["shot"] != shot_id
            or candidate["binding"]["kind"] != "image"):
        raise ValueError("Candidate or layer capture is not bound to the current work and shot")
    if not 0 <= candidate_index < len(candidate["outputs"]):
        raise ValueError("Candidate index is out of range")
    base, _ = _layer_paths(layer_dir, layer_record)
    generated = _checked(candidate_dir, candidate["outputs"][candidate_index])
    # Existing workflow inputs carry source hashes. A candidate must have used
    # this exact unedited plate, not merely the same dimensions or prompt.
    require_layer_inputs(layer_dir, layer_record, work_id, shot_id, candidate["binding"]["inputs"])
    width, height = binding["dimensions"]
    identities = scene_state.persistent_ids(plan, binding.get("prop_constraints", {}).get("objects", {}))
    mask, protected = _edit_scope(layer_dir, layer_record, strategy, identities)
    if "edit_mask" in layer_record and pixels(_checked(layer_dir, layer_record["edit_mask"]), width, height, "gray") != mask:
        raise ValueError("Workflow edit mask differs from the current protected object layers")
    original = pixels(base, width, height, "rgb24")
    changed, qc = scene_state.composite(original, pixels(generated, width, height, "rgb24"), mask, protected)
    graph = visual.load(candidate_dir / "workflow.json")
    if digest(graph) != candidate["binding"]["version"]:
        raise ValueError("Candidate's registered workflow changed")
    test_only = any(node["class_type"].startswith("Krea2Edit") for node in graph.values())
    record = {"schema": 1, "purpose": visual.FORMAL_VISUAL, "engine": "comfyui-workflow",
              "kind": "scoped-image-repair", "binding": binding | {"kind": "image", "count": 1},
              "production_strategy": strategy,
              "layers": {"path": str(layer_receipt), "sha256": sha256(layer_receipt)},
              "candidate": {"path": str(candidate_receipt), "sha256": sha256(candidate_receipt),
                            "index": candidate_index, "output_sha256": sha256(generated)},
              "scope_qc": qc, "decision": {"state": "PENDING", "locks": {}}}
    if test_only:
        record["usage"] = "TEST_ONLY"
        record["license"] = krea_edit.LICENSE
    run.mkdir(parents=True, exist_ok=True)
    with visual.exclusive(run / ".decision.lock"):
        receipt = run / "receipt.json"
        if receipt.exists():
            prior = visual.load(receipt)
            if any(prior.get(key) != record[key] for key in ("binding", "layers", "candidate", "production_strategy")):
                raise ValueError("Repair run ID is already bound to other inputs")
            _checked(run, prior["outputs"][0])
            return prior
        output = run / "image-01.png"
        png = _encode_png(changed, width, height, "rgb24")
        visual.write(output, png)
        if pixels(output, width, height, "rgb24") != changed:
            raise ValueError("Encoded repair did not preserve the scoped RGB result")
        record["outputs"] = [{"path": output.name, "sha256": sha256(output)}]
        visual.save(receipt, record)
        if binding.get("prop_constraints") and any(item["candidate_changed_pixels"]
                                                    for item in qc["protected_objects"].values()):
            from clapperboard import operational_knowledge

            operational_knowledge.note_failure("persistent-prop-scope", "Generated prop pixels differed from the locked plate",
                                               work_id=work_id, fallback="Prop drift discarded by the scoped composite")
        return record


def verify_review_evidence(work_id, record):
    from clapperboard import theater_semantics

    binding = record["binding"]
    spec, _, plan, shot = _source(work_id, binding["shot"])
    if (binding["world_state_sha256"] != scene_state.authority(plan)
            or record["production_strategy"] != shot.get("production_strategy")):
        raise ValueError("Scoped repair belongs to a previous scene authority")
    scope = record["scope_qc"]
    protected = scope.get("protected_objects", {})
    props = theater_semantics.generation_props(work_id, binding["shot"], spec=spec).get(binding["shot"], {})
    if props and binding.get("prop_constraints") != props:
        raise ValueError("Scoped repair belongs to a previous prop authority")
    identities = set(scene_state.persistent_ids(plan, props.get("objects", {})))
    if (scope["output_changes_outside_scope"] != 0 or set(protected) != identities
            or any(item["output_changed_pixels"] != 0 for item in protected.values())):
        raise ValueError("Scoped repair does not preserve the protected pixels")



def _motion_note(binding):
    return (f"Review complete scoped motion for shot {binding['shot']}. "
            f"Scope binding {digest(binding)}. Confirm the action and continuity. {binding.get('description', '')}")


def motion_approval(binding, checksum, key):
    from clapperboard import director_receipts

    work_id, shot_id = binding["work"], binding["shot"]
    signature = {"note": _motion_note(binding), "top_k": 1,
                 "candidates": [{"id": shot_id, "sha256": checksum}]}
    if key != director_receipts.key(work_id, "review_cascade", signature):
        raise ValueError("Scoped motion review binding differs from the reviewed shot, scope or clip")
    receipt = director_receipts.load(work_id, key)
    if not receipt or receipt["task"] != "review_cascade" or receipt["work"] != work_id:
        raise ValueError("Scoped motion needs the completed director review")
    report = receipt["report"]
    metrics = next((row["metrics"] for row in report["T0"]
                    if row["id"] == shot_id and row["status"] == "PASS"), {})
    if metrics.get("outside_mask_delta") != 0:
        raise ValueError("Scoped motion T0 must verify zero changes outside the matte")
    decision = next((row for row in report.get("decisions", ()) if row["id"] == shot_id), {})
    if report["status"] != "COMPLETE" or decision.get("decision") != "ADOPT":
        raise ValueError("Scoped motion requires a T2 ADOPT decision")
    return report["T2"]["key"]


def verify_motion_pixels(original, rendered, mask):
    _, qc = scene_state.composite(original, rendered, mask)
    if qc["candidate_changes_outside_scope"]:
        raise ValueError("Scoped motion changed pixels outside the authored matte")


def motion_patch_mask(strategy, width, height, region):
    x0, y0, x1, y1 = region
    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        raise ValueError("Motion patch rectangle is outside the locked canvas")
    authorized = scene_state.scope_mask(strategy, width, height, {})
    mask = bytearray(width * height)
    for y in range(y0, y1):
        start, end = y * width + x0, y * width + x1
        mask[start:end] = authorized[start:end]
    if not any(mask):
        raise ValueError("Motion patch has no pixels inside the director's scope")
    return bytes(mask)


def _motion_context(work_id, shot_id):
    spec, _, plan, shot = _source(work_id, shot_id)
    strategy = shot.get("production_strategy", {})
    if (strategy.get("mode") != "hybrid" or not strategy.get("allow")
            or any("object" in entry or entry["attributes"] != ["appearance"] for entry in strategy["allow"])):
        raise ValueError("Scoped motion requires director-authorized hybrid appearance regions")
    local = object_continuity.for_shot(plan, shot_id)
    window = {"start_frame": shot["start"], "end_frame": shot["end"] - 1, "object_continuity": local}
    if local or storyboard_renderer.cross_shot_state_sha256(window, object_continuity.for_shot(plan)):
        raise ValueError("Scoped motion conflicts with the current protected prop state in this shot")
    width, height, fps = (spec["locked"][key] for key in ("width", "height", "fps"))
    binding = {"work": work_id, "shot": shot_id, "first": shot["start"], "frames": shot["end"] - shot["start"],
               "width": width, "height": height, "fps": fps, "strategy": strategy,
               "shot_sha256": digest(shot), "description": shot["description"][:1000]}
    return spec, binding


def verify_motion(work_id, shot_id, receipt, frame_hashes):
    from clapperboard import director_receipts

    if receipt.get("kind") != "scoped-motion":
        raise ValueError("Expected a scoped motion receipt for this shot")
    _, current = _motion_context(work_id, shot_id)
    binding = receipt["binding"]
    if (any(binding.get(key) != value for key, value in current.items())
            or binding["outputs"] != list(frame_hashes)
            or len(frame_hashes) != current["frames"]):
        raise ValueError("Scoped motion binding changed since the shot was reviewed")
    key = receipt["review"]
    director = motion_approval(binding, receipt["clip_sha256"], key)
    if director != receipt["director_receipt"]:
        raise ValueError("Scoped motion director receipt changed")
    source = director_receipts.attempt_directory(work_id, key) / "receipt.json"
    return source, sha256(source)


def admit_motion(work_id, shot_id, take, run, frames_dir, *, base_take, base_shot, base_first, crop, mattes=None,
                 retry=(), resume=None, detail_frames=(), patch=None):
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError("Scoped motion requires the installed Pillow analysis dependency") from exc
    from clapperboard import image_first, review_cascade, shot_review, theater_semantics

    spec, binding = _motion_context(work_id, shot_id)
    theater_semantics.generation_props(work_id, shot_id, spec=spec, unscoped=True)
    first, count = binding["first"], binding["frames"]
    width, height, fps = (binding[key] for key in ("width", "height", "fps"))
    mask = scene_state.scope_mask(binding["strategy"], width, height, {})
    if patch is not None:
        if (base_shot != shot_id or base_first != first or tuple(crop) != (0, 0, width, height)):
            raise ValueError("A generated patch requires the same adopted shot, frame span and full canvas")
        mask = motion_patch_mask(binding["strategy"], width, height, patch["region"])
    prior = work.run_dir(work_id, base_take)
    config = shot_review.configuration(prior)
    approval = shot_review.accepted(prior, config, work_id, base_take, base_shot)
    motion = image_first.motion_record(config, base_shot)
    if not approval or not motion:
        raise ValueError("Scoped motion requires an adopted image-first base shot in the same work")
    _, integrity = image_first.published_integrity(prior, config, shot_id=base_shot)
    if integrity["first_error"]:
        raise ValueError(integrity["first_error"])
    index, source_shot = shot_review._shot(config, base_shot)
    low, high = source_shot["start_frame"], source_shot["end_frame"]
    if not low <= base_first <= high - count + 1:
        raise ValueError("Scoped motion span is outside the adopted base shot")
    x0, y0, x1, y1 = crop
    size = config["settings"]
    if not (0 <= x0 < x1 <= size["width"] and 0 <= y0 < y1 <= size["height"]):
        raise ValueError("Scoped motion crop is outside the adopted base plate")
    offset = sum(s["end_frame"]-s["start_frame"]+1 for s in config["plugins"]["renderer"]["shots"][:index])
    output = work.renderer_work_dir(prior)
    first_index = base_first-low
    source_hashes = motion["frames"][first_index:first_index+count]
    source_frames = [_checked(output, {"path": f"frames/{frame:04d}.png", "sha256": checksum})
                     for frame, checksum in enumerate(source_hashes, offset+first_index)]
    run.mkdir(parents=True, exist_ok=True)
    with visual.exclusive(run / ".decision.lock"):
        names = [f"{i:04d}.png" for i in range(count)]
        candidates = [work.external_path(frames_dir.resolve(), name) for name in names]
        rows = [{"path": name, "sha256": sha256(candidate)}
                for name, candidate in zip(names, candidates)]
        matte_paths = [work.external_path(mattes.resolve(), name) for name in names] if mattes is not None else []
        matte_hashes = [sha256(path) for path in matte_paths]
        binding.update(base={"take": base_take, "shot": base_shot, "first": base_first,
                             "crop": list(crop), "frames": source_hashes}, mattes=matte_hashes)
        if patch is not None:
            binding["patch"] = patch | {"generated_frames": [row["sha256"] for row in rows]}
        if detail_frames:
            binding["detail_frames"] = review_cascade._detail_frames({"kind": "video", "detail_frames": detail_frames,
                "metrics": {"width": width, "height": height, "frames": count}})
        intent = run / "binding.json"
        previous = visual.load(intent) if intent.is_file() else None
        if previous is not None and {key: value for key, value in previous.items() if key != "outputs"} != binding:
            raise ValueError("Scoped motion run is already bound to other inputs")
        for i, (source, candidate, row) in enumerate(zip(source_frames, candidates, rows)):
            staged = run / row["path"]
            if patch is None:
                storyboard_renderer.materialize(candidate, staged, row["sha256"])
            with Image.open(source) as base, Image.open(staged if patch is None else candidate) as actual:
                if actual.size != (width, height) or actual.format != "PNG":
                    raise ValueError(f"Scoped motion frame {first + i} has the wrong dimensions or format")
                original = base.convert("RGB").crop(crop).resize((width, height), Image.Resampling.LANCZOS)
                allowed = mask
                if matte_paths:
                    path = matte_paths[i]
                    with Image.open(path) as matte:
                        if matte.size != (width, height) or matte.format != "PNG":
                            raise ValueError(f"Scoped motion matte {first + i} has the wrong dimensions or format")
                        alpha = matte.convert("L").tobytes()
                    if sha256(path) != matte_hashes[i]:
                        raise ValueError("Scoped motion matte changed during verification")
                    allowed = bytes(scope if value else 0 for scope, value in zip(mask, alpha))
                original_rgb, actual_rgb = original.tobytes(), actual.convert("RGB").tobytes()
            if sha256(source) != source_hashes[i] or sha256(candidate) != row["sha256"]:
                raise ValueError("Scoped motion inputs changed during pixel verification")
            if patch is not None:
                actual_rgb, _ = scene_state.composite(original_rgb, actual_rgb, allowed)
                png = _encode_png(actual_rgb, width, height, "rgb24")
                row["sha256"] = visual.digest(png)
                if staged.exists() and sha256(staged) != row["sha256"]:
                    raise ValueError("Saved scoped frame differs from the deterministic composite")
                if not staged.exists():
                    visual.write(staged, png)
            verify_motion_pixels(original_rgb, actual_rgb, allowed)
            if sha256(staged) != row["sha256"]:
                raise ValueError("Scoped motion frame changed during verification")
        binding["outputs"] = [row["sha256"] for row in rows]
        if previous is not None and previous != binding:
            raise ValueError("Scoped motion output differs from its binding")
        if previous is None:
            visual.save(intent, binding)
        clip = run / "review.mkv"
        marker = run / "review-input.json"
        if marker.is_file():
            recorded = visual.load(marker)
            if recorded["binding"] != binding or recorded["clip_sha256"] != sha256(clip):
                raise ValueError("Scoped motion run is already bound to another review")
        else:
            command = [str(FFMPEG), "-nostdin", "-v", "error", "-y", "-framerate", str(fps),
                       "-i", str(run / "%04d.png"), "-frames:v", str(count),
                       "-c:v", "ffv1", "-pix_fmt", "bgr0", str(clip)]
            subprocess.run(command, check=True, timeout=120, **headless.options())
            visual.save(marker, {"binding": binding, "clip_sha256": sha256(clip)})
        if any(sha256(run / row["path"]) != row["sha256"] for row in rows):
            raise ValueError("Scoped motion frames changed while encoding the review")
        checksum = sha256(clip)
        expected = {"width": width, "height": height, "frames": count, "fps": fps,
                    "max_black_seconds": 1/fps, "max_outside_mask_delta": 0}
        report = review_cascade.review(work_id, spec, [{"id": shot_id, "path": str(clip), "sha256": checksum,
            "shot": shot_id, "mode": "scoped_motion", "control_signals": ["base_take", "mask"],
            "kind": "video", "critical": True, "expected": expected,
            "scoped_qc": {"output_changes_outside_scope": 0},
            "detail_frames": binding.get("detail_frames", [])}],
            _motion_note(binding), top_k=1, retry=retry, resume=resume)
        if report["status"] != "COMPLETE":
            return report
        director = motion_approval(binding, checksum, report["key"])
        receipt = {"kind": "scoped-motion", "purpose": visual.FORMAL_VISUAL, "work": work_id, "shot": shot_id,
                   "binding": binding, "clip_sha256": checksum, "outputs": rows, "review": report["key"],
                   "director_receipt": director}
        visual.save(run / "receipt.json", receipt)
        destination = work.run_dir(work_id, take)
        current = image_first.motion_configuration(work_id, work.manifest(work_id))
        if destination.exists():
            config = shot_review.configuration(destination)
            saved = image_first.motion_record(config, shot_id)
            if not saved or saved["receipt_sha256"] != sha256(run / "receipt.json"):
                raise ValueError("Take already exists with a different scoped motion receipt")
            _, integrity = image_first.published_integrity(destination, config, shot_id=shot_id)
            if integrity["first_error"]:
                raise ValueError(integrity["first_error"])
        else:
            image_first.publish_motion_take(destination, spec, current, receipt, run)
            config = shot_review.configuration(destination)
        if not shot_review.accepted(destination, config, work_id, take, shot_id):
            decision = next(row for row in report["decisions"] if row["id"] == shot_id)
            shot_review.review(work_id, take, shot_id, report["T2"]["provider"]["name"], "adopt",
                               f"{decision['note']} (director receipt {director})", respect_lock=True)
        return receipt

def vision_evidence(work_id, key, expected_sha256):
    from clapperboard import director_receipts

    record = director_receipts.load(work_id, key)
    if not record or record["task"] != "vision":
        raise ValueError("Expected a completed visual review for this work")
    provenance = record["report"].get("provenance", {})
    viewed = {image.get("source_sha256") for image in provenance.get("sent_images", {}).values()}
    matches = sorted(viewed & set(expected_sha256))
    if not provenance.get("name") or not matches:
        raise ValueError("Visual review did not read the linked frame")
    path = director_receipts.attempt_directory(work_id, key) / "receipt.json"
    return path, {"key": key, "provider": provenance["name"], "matched_frames": matches,
                  "receipt_sha256": sha256(path), "advisory": True}


def consistency(work_id, layer_dirs, run, vision_key=None):
    rows, proof_inputs, base_hashes = [], [], []
    identity_versions = {}
    authority = None
    for layer_dir in layer_dirs:
        path = layer_dir / "receipt.json"
        record = visual.load(path)
        if record.get("kind") != "blender-scene-layers" or record["binding"]["work"] != work_id:
            raise ValueError("Consistency QC requires registered Blender layers for this work")
        binding = record["binding"]
        shot_id, frame = binding["shot"], binding["frame"]
        _, _, plan, shot = _source(work_id, shot_id)
        world = scene_state.authority(plan)
        if not shot["start"] <= frame < shot["end"] or binding["world_state_sha256"] != world:
            raise ValueError("A layer was captured against another timeline or scene authority")
        if authority is not None and world != authority:
            raise ValueError("Scene changed while verifying consistency")
        authority = world
        _, masks = _layer_paths(layer_dir, record)
        width, height = binding["dimensions"]
        state = object_continuity.at_frame(object_continuity.for_shot(plan), frame)
        view = {}
        for identity in sorted(masks):
            front = pixels(masks[identity], width, height, "gray").count(255)
            behind = record.get("transmission", {}).get("masks", {}).get(identity)
            through = pixels(_checked(layer_dir, behind), width, height, "gray").count(255) if behind else None
            view[identity] = {"front_pixels": front, "transmission_pixels": through,
                              "expected": state.get(identity)}
            if identity in state:
                version = state[identity]["asset_sha256"]
                if identity_versions.setdefault(identity, version) != version:
                    raise ValueError(f"Asset identity changed across checked frames: {identity}")
        rows.append({"shot": shot_id, "frame": frame, "objects": view})
        proof_inputs.append({"path": str(path), "sha256": sha256(path)})
        base_hashes.append(record["base"]["sha256"])

    proof = {"kind": "object-continuity-qc", "work": work_id, "world_state_sha256": authority,
             "checked_frames": rows, "sources": proof_inputs, "visual_review_status": "PENDING"}
    if vision_key is not None:
        _, report = vision_evidence(work_id, vision_key, base_hashes)
        proof.update(vision=report, visual_review_status="ADVISORY_RECORDED")
    run.mkdir(parents=True, exist_ok=True)
    with visual.exclusive(run / ".decision.lock"):
        receipt = run / "receipt.json"
        if receipt.exists() and visual.load(receipt) != proof:
            raise ValueError("QC run ID already belongs to other inputs")
        if not receipt.exists():
            visual.save(receipt, proof)
    return proof
