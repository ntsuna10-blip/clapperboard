"""Render scene layers and constrain an existing workflow result to the authored scope."""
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
    spec, source, plan, shot = _source(work_id, shot_id)
    blender = work.configured_tools(["blender"])["blender"]
    config = storyboard_renderer.configuration(spec, source, blender, {
        "module_sha256": sha256(Path(storyboard_renderer.__file__)),
    })["plugins"]["renderer"]
    scene, plan_file = config["scene"], config["scene_plan"]
    width = spec["locked"]["width"] if width is None else width
    height = spec["locked"]["height"] if height is None else height
    if not (4 <= width <= spec["locked"]["width"] and 4 <= height <= spec["locked"]["height"]):
        raise ValueError("Control dimensions must be within the locked film dimensions")
    if width * spec["locked"]["height"] != height * spec["locked"]["width"]:
        raise ValueError("Control layers must use the same aspect ratio as the film")
    frame = (shot["start"] + shot["end"] - 1) // 2 if frame is None else frame
    if not shot["start"] <= frame < shot["end"]:
        raise ValueError("Frame is outside the selected shot")
    base_plate = None
    if from_take is not None:
        if [width, height] != [spec["locked"]["width"], spec["locked"]["height"]]:
            raise ValueError("A repair bound to an existing rendered plate uses full film dimensions")
        base_plate = _rendered_plate(work_id, from_take, spec, shot_id, frame, scene["sha256"])

    run.mkdir(parents=True, exist_ok=True)
    with visual.exclusive(run / ".decision.lock"):
        receipt = run / "receipt.json"
        script = Path(__file__).with_name("motion_controls.py")
        binding = {"work": work_id, "shot": shot_id, "frame": frame, "world_state_sha256": scene_state.authority(plan),
                   "layer_renderer_sha256": sha256(script),
                   "scene_sha256": scene["sha256"], "plan_sha256": plan_file["sha256"], "dimensions": [width, height]}
        if base_plate:
            binding["source_take"] = {"id": from_take, "path": str(base_plate[0]), "sha256": base_plate[1]}
        if receipt.is_file():
            prior = visual.load(receipt)
            if prior["binding"] != binding:
                raise ValueError("Layer run ID is already bound to different inputs")
            _layer_paths(run, prior)
            return prior
        with tempfile.TemporaryDirectory(dir=run, prefix=".layers-") as scratch:
            target = Path(scratch) / "layers"
            command = [blender, "--background", scene["path"], "--disable-autoexec", "--python-exit-code", "1",
                       "--python", str(script), "--", plan_file["path"], shot_id, str(target), str(width),
                       str(height), "layers", str(frame)]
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
        visual.save(receipt, record)
        return record


def _layer_paths(run, record):
    base = _checked(run, record["base"])
    _checked(run, record["depth"])
    if "control" in record:
        _checked(run, record["control"])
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


def repair(work_id, layer_dir, candidate_dir, run, candidate_index=0):
    layer_receipt, candidate_receipt = layer_dir / "receipt.json", candidate_dir / "receipt.json"
    layer_record, candidate = map(visual.load, (layer_receipt, candidate_receipt))
    if layer_record.get("kind") != "blender-scene-layers" or candidate.get("kind") != "comfy-workflow-run":
        raise ValueError("Repair requires a Blender layer capture and a ComfyUI workflow execution")
    binding = layer_record["binding"]
    shot_id = binding["shot"]
    if candidate.get("binding_sha256") != digest(candidate["binding"]):
        raise ValueError("Workflow execution binding changed")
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
    base, masks = _layer_paths(layer_dir, layer_record)
    generated = _checked(candidate_dir, candidate["outputs"][candidate_index])
    # Existing workflow inputs carry source hashes. A candidate must have used
    # this exact unedited plate, not merely the same dimensions or prompt.
    if layer_record["base"]["sha256"] not in {
            item["sha256"] for item in candidate["binding"]["inputs"].values()}:
        raise ValueError("Workflow inputs do not contain the exact Blender control plate")
    width, height = binding["dimensions"]
    protected = object_continuity.for_shot(plan, shot_id)
    selected = {identity: pixels(path, width, height, "gray") for identity, path in masks.items()}
    through = {identity: pixels(_checked(layer_dir, layer), width, height, "gray")
               for identity, layer in layer_record.get("transmission", {}).get("masks", {}).items()}
    mask = scene_state.scope_mask(strategy, width, height, selected, protected, through)
    original = pixels(base, width, height, "rgb24")
    changed, qc = scene_state.composite(original, pixels(generated, width, height, "rgb24"), mask)
    graph = visual.load(candidate_dir / "workflow.json")
    if digest(graph) != candidate["binding"]["version"]:
        raise ValueError("Candidate's registered workflow changed")
    test_only = any(node["class_type"].startswith("Krea2Edit") for node in graph.values())
    record = {"schema": 1, "purpose": visual.FORMAL_VISUAL, "engine": "comfyui-workflow",
              "kind": "scoped-image-repair", "binding": binding, "production_strategy": strategy,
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
        png = subprocess.check_output([
            str(FFMPEG), "-nostdin", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
            "-i", "pipe:0", "-frames:v", "1", "-c:v", "png", "-threads", "1", "-f", "image2pipe", "pipe:1",
        ], input=changed, **headless.options())
        visual.write(output, png)
        if pixels(output, width, height, "rgb24") != changed:
            raise ValueError("Encoded repair did not preserve the scoped RGB result")
        record["outputs"] = [{"path": output.name, "sha256": sha256(output)}]
        visual.save(receipt, record)
        return record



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
        state = object_continuity.at_frame(object_continuity.for_shot(plan, shot_id), frame)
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
