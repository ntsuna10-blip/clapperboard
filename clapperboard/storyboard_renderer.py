"""Plan a storyboard take and execute that plan inside headless Blender."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from clapperboard import headless, object_continuity
else:
    # Blender runs this trusted script by filename.
    sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]
    import headless
    import object_continuity


def shot_ranges(storyboard: dict, frame_count: int) -> list[dict]:
    if not isinstance(storyboard, dict) or not isinstance(storyboard.get("shots"), list):
        raise ValueError("Storyboard must contain a shots array")
    shots = []
    seen = set()
    for shot in storyboard["shots"]:
        if not isinstance(shot, dict):
            raise ValueError("Each storyboard shot must be an object")
        name = shot.get("id")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name) or name in seen:
            raise ValueError(f"Invalid or duplicate shot id: {name!r}")
        selector = [key for key in ("camera", "marker") if key in shot]
        if len(selector) != 1 or not isinstance(shot[selector[0]], str) or not shot[selector[0]].strip():
            raise ValueError(f"{name}: specify exactly one camera or marker name")
        start, end = shot.get("start_frame"), shot.get("end_frame")
        if type(start) is not int or type(end) is not int or not 0 <= start <= end <= 1048574:
            raise ValueError(f"{name}: invalid inclusive start_frame/end_frame")
        seen.add(name)
        shots.append({key: shot[key] for key in ("id", selector[0], "start_frame", "end_frame")})
    if not shots or sum(s["end_frame"] - s["start_frame"] + 1 for s in shots) != frame_count:
        raise ValueError(f"Storyboard shots must add up to the locked {frame_count} frames")
    return shots


def version(blender: str) -> dict:
    result = subprocess.run([blender, "--background", "--version"], capture_output=True, check=True, timeout=20,
                            text=True, encoding="utf-8", errors="replace", **headless.options())
    lines = result.stdout.splitlines()
    # Some versions emit a startup banner ahead of the regular version report.
    if len(lines) > 1 and lines[1].startswith("Blender "):
        lines = lines[1:]
    if not lines or not lines[0].startswith("Blender "):
        raise ValueError("Cannot identify Blender version")
    build = next((line.partition(":")[2].strip() for line in lines if line.strip().startswith("build hash:")), "")
    return {"path": blender, "version": lines[0], "build_hash": build}


def source_file(directory: Path, value: str, suffix: str) -> Path:
    if not isinstance(value, str) or Path(value).is_absolute():
        raise ValueError(f"Expected a relative {suffix} path in the work directory")
    path = (directory / value).resolve()
    if not path.is_relative_to(directory) or path.suffix.lower() != suffix or not path.is_file():
        raise ValueError(f"Missing or invalid {suffix} file in the work directory: {value}")
    return path


def cross_shot_state_sha256(shot, scene_objects):
    """Pin scene-wide render changes absent from the shot's protection contract."""
    if not scene_objects:
        return None
    start, end = shot["start_frame"], shot["end_frame"]
    local = shot.get("object_continuity", {})
    state = {}
    for identity, item in scene_objects.items():
        if identity in local:
            continue
        motion = item.get("base", {}).get("motion", {})
        animated = {"bob_float": "location", "drift": "location", "sway": "rotation_deg"}.get(motion.get("kind"))
        changes = {}
        for event in item["changes"]:
            frame = event["frame"]
            for field in ("visible", "location", "rotation_deg"):
                if field not in event:
                    continue
                # The Blender worker resets an animated channel before its first override.
                if field == animated and motion.get("amplitude"):
                    changes.setdefault(start, {}).setdefault(field, None)
                if frame <= end:
                    changes.setdefault(max(start, frame), {})[field] = event[field]
        if changes:
            state[identity] = changes
    if state:
        data = json.dumps(state, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(data).hexdigest()
    return None


def verify_cross_shot_state(shot, scene_objects):
    if shot.get("cross_shot_state_sha256") != cross_shot_state_sha256(shot, scene_objects):
        raise ValueError(f"{shot['id']}: cross-shot render state changed or was not pinned; start a new take")


def built_scene_source(directory, production, scene, storyboard, data, shots, locked, source, shared, pinned=None):
    from clapperboard import scene_builder, scene_plan, scene_state

    plan_path = source_file(directory, production["scene_plan"], ".json")
    build_path = source_file(directory, str((plan_path.parent / scene_builder.BUILD).relative_to(directory)), ".json")
    raw_plan, raw_build = plan_path.read_bytes(), build_path.read_bytes()
    plan = scene_plan.validate(json.loads(raw_plan), locked)
    object_continuity.verify_approvals(plan, directory)
    record = json.loads(raw_build)
    plan_hash = scene_plan.checksum(plan)
    plan_file_hash = hashlib.sha256(raw_plan).hexdigest()
    files = {scene_builder.PLAN: plan_file_hash, scene_builder.SCENE: source["scene"]["sha256"],
             scene_builder.STORYBOARD: hashlib.sha256(data).hexdigest()}
    if (not isinstance(record, dict) or record.get("schema") != "clapperboard-scene-build/1"
            or record.get("files") != files or record.get("plan_sha256") != plan_hash
            or json.loads(data) != scene_plan.storyboard(plan)):
        raise ValueError("Generated scene, plan and storyboard do not match the scene build record; rebuild with direct")
    if record.get("blender") != source["blender"]:
        raise ValueError("Generated scene was built with a different Blender; rebuild with direct")
    if scene_state.is_authored(plan):
        world_hash = scene_state.authority(plan)
        if record.get("world_state_sha256") != world_hash or production.get("world_state_sha256", world_hash) != world_hash:
            raise ValueError("The registered world state differs from the scene build")
        source["world_state_sha256"] = world_hash
    builder_hash = record.get("builder_sha256")
    if not isinstance(builder_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", builder_hash):
        raise ValueError("Generated scene build record has no valid builder checksum")
    source.update({
        "scene_plan": {"path": str(plan_path), "sha256": plan_file_hash},
        "scene_build": {"path": str(build_path), "sha256": hashlib.sha256(raw_build).hexdigest()},
        "plan_sha256": plan_hash, "builder_sha256": builder_hash,
        "shared_sha256": scene_plan.shared_checksum(plan),
    })
    if "art_direction_sha256" in plan:
        source["art_direction_sha256"] = plan["art_direction_sha256"]
    assets = {}
    for item in plan["objects"]:
        if "asset" in item:
            asset_path = scene_builder.asset_snapshot(plan_path.parent, item["id"], item["asset"]).resolve()
            if not asset_path.is_relative_to(plan_path.parent) or not asset_path.is_file():
                raise ValueError(f"Missing asset snapshot: {item['id']}")
            assets[item["id"]] = {**item["asset"], "sha256": file_hash(asset_path)}
    if assets != record.get("assets", {}):
        raise ValueError("Asset snapshots do not match the scene build record")
    if assets:
        source["assets"] = assets
        shared["asset_sha256"] = {key: asset["sha256"] for key, asset in assets.items()}
    scene_objects = object_continuity.for_shot(plan)
    if scene_objects:
        source["object_continuity"] = scene_objects
    del shared["scene_sha256"]
    shared.update({"scene_plan_shared_sha256": source["shared_sha256"], "builder_sha256": builder_hash})
    previous_shots = {row["id"]: row for row in (pinned or {}).get("shots", ())}
    for shot, plan_shot in zip(shots, plan["shots"]):
        shot["plan_sha256"] = scene_plan.checksum(plan_shot)
        if "production_strategy" in plan_shot:
            shot["production_strategy"] = plan_shot["production_strategy"]
        if objects := object_continuity.for_shot(plan, shot["id"]):
            shot["object_continuity"] = objects
            previous = previous_shots.get(shot["id"], {}).get("object_continuity_implementation_sha256")
            shot["object_continuity_implementation_sha256"] = object_helper_hash(objects, previous)
        if state_hash := cross_shot_state_sha256(shot, scene_objects):
            shot["cross_shot_state_sha256"] = state_hash
    return plan


def configuration(spec: dict, directory: Path, blender: str, identity: dict,
                  *, pinned: dict | None = None, resolve_device=True) -> dict:
    from clapperboard import art_direction, plugins, render_quality
    from clapperboard.produce import digest, sha256
    from clapperboard.scene_plan import audio_intent, transition

    if pinned is not None:
        identity = identity | {"module_sha256": plugins.render_source_hash(
            Path(__file__), pinned.get("module_sha256"))}
    production = spec["production"]
    scene = source_file(directory, production.get("scene"), ".blend")
    storyboard = source_file(directory, production.get("storyboard", "storyboard.json"), ".json")
    data = storyboard.read_bytes()
    locked = spec["locked"]
    document = json.loads(data)
    shots = shot_ranges(document, locked["frames"])
    source = {"scene": {"path": str(scene), "sha256": sha256(scene)},
              "blender": version(blender)}
    settings = {key: locked[key] for key in ("width", "height", "fps")}
    shared = {"scene_sha256": source["scene"]["sha256"], "blender": source["blender"],
              "module_sha256": identity["module_sha256"], "settings": settings}
    scene_plan = {}
    if "scene_plan" in production:
        scene_plan = built_scene_source(directory, production, scene, storyboard, data, shots, locked, source, shared,
                                       pinned=pinned)
        if source.get("art_direction_sha256") != art_direction.version_hash(art_direction.active(spec)):
            raise ValueError("Work art direction changed; run direct --refresh-art before starting a new take")
    if resolve_device and (scene_plan or "render_quality" in spec):
        authored = render_quality.settings(spec.get("render_quality", {})) | scene_plan.get("render_quality", {})
        helper_hash = headless.render_source_hash(
            Path(render_quality.__file__), (pinned or {}).get("render_quality_sha256"))
        source["render_quality"] = render_quality.resolve(
            blender, source["blender"]["build_hash"], authored, scene_plan.get("engine"))
        source["render_quality_sha256"] = helper_hash
        shared["render_quality"] = source["render_quality"]
        shared["render_quality_sha256"] = helper_hash
    if source.get("render_quality", {}).get("effective_device") in ("CUDA", "OPTIX", "EEVEE"):
        from clapperboard import gpu

        if pinned is None or "cache_device" in pinned:
            source["cache_device"] = json.loads(json.dumps(gpu.device_fingerprint()))
            shared["device"] = source["cache_device"]
    for shot in shots:
        shot["cache_key"] = digest({"shared": shared, "shot": shot})
    provenance = identity | source | {
        "storyboard": {"path": str(storyboard), "sha256": hashlib.sha256(data).hexdigest()},
        "shots": shots,
    }
    authored = {shot["id"]: shot for shot in document["shots"]}
    for i, shot in enumerate(shots):
        if "transition_out" in authored[shot["id"]]:
            following = shots[i + 1] if i + 1 < len(shots) else None
            shot["transition_out"] = transition(
                authored[shot["id"]]["transition_out"], shot["end_frame"] - shot["start_frame"] + 1,
                following["end_frame"] - following["start_frame"] + 1 if following else 0,
            )
    if "audio_cues" in document:
        provenance["audio_cues"] = audio_intent(document["audio_cues"], locked["frames"])
    return {"plugins": {"renderer": provenance}, "spec_sha256": digest(spec),
            "settings": settings | {"cover": locked["cover"]}}


def object_helper_hash(contract, pinned=None):
    helper = Path(object_continuity.__file__)
    if any("product" in item["base"] for item in contract.values()):
        return file_hash(helper)
    return headless.render_source_hash(helper, pinned)


def verify_inputs(identity: dict) -> None:
    for key in ("scene", "storyboard", "scene_plan", "scene_build"):
        if key not in identity:
            continue
        source = identity[key]
        if file_hash(Path(source["path"])) != source["sha256"]:
            raise ValueError(f"{key} changed since render")
    if identity.get("assets"):
        from clapperboard.scene_builder import asset_snapshot

        directory = Path(identity["scene_plan"]["path"]).parent
        for object_id, asset in identity["assets"].items():
            snapshot = asset_snapshot(directory, object_id, asset).resolve()
            if (not snapshot.is_relative_to(directory) or not snapshot.is_file()
                    or file_hash(snapshot) != asset["sha256"]):
                raise ValueError(f"Asset changed since render: {object_id}")
    if "render_quality_sha256" in identity and headless.render_source_hash(
            Path(__file__).with_name("render_quality.py"), identity["render_quality_sha256"]) != identity["render_quality_sha256"]:
        raise ValueError("Render quality implementation changed since render")
    for shot in identity.get("shots", ()):
        verify_cross_shot_state(shot, identity.get("object_continuity", {}))
        if contract := shot.get("object_continuity"):
            pinned = shot["object_continuity_implementation_sha256"]
            if object_helper_hash(contract, pinned) != pinned:
                raise ValueError("Object continuity implementation changed since render")
    if identity.get("cache_device"):
        from clapperboard import gpu

        # JSON stores device tuples as lists. Compare the serialized representation.
        if json.dumps(gpu.device_fingerprint(), sort_keys=True) != json.dumps(identity["cache_device"], sort_keys=True):
            raise ValueError("Blender device or driver changed since render")
    if version(identity["blender"]["path"]) != identity["blender"]:
        raise ValueError("Blender version changed since render")


def plan(spec: dict, run_dir: Path, action: str, tools: dict) -> dict:
    cmd = [tools["blender"], "--background", "--factory-startup", "--disable-autoexec",
           "--python-exit-code", "1", "--python", str(Path(__file__).resolve()), "--",
           action, str(run_dir), tools["config_sha256"], tools["ffmpeg"], tools.get("base_cache", "")]
    if "frame_range" in tools:
        cmd.extend(map(str, tools["frame_range"]))
    return {"cmd": cmd, "cwd": Path(__file__).resolve().parent, "env": {}, "progress_spec": {"stage_prefix": "STAGE"}}


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def confined(root: Path, relative: str) -> Path:
    path = root / relative
    if path.resolve() != path:
        raise ValueError(f"Unexpected linked renderer path: {path}")
    return path


def verified_hash(path: Path) -> str | None:
    record = confined(path.parent, path.name + ".sha256")
    if record.is_file() and path.is_file() and path.stat().st_size:
        checksum = file_hash(path)
        if checksum == record.read_text(encoding="ascii", errors="replace").strip():
            return checksum
    return None


def materialize(source: Path, target: Path, checksum: str) -> None:
    if target.is_file() and file_hash(target) == checksum:
        return
    temporary = confined(target.parent, target.name + ".part")
    shutil.copyfile(source, temporary)
    if file_hash(temporary) != checksum:
        raise ValueError(f"Frame changed while copying {source}")
    temporary.replace(target)


def cached_frame(cache, shot, frame):
    path = confined(cache, f"{shot['cache_key']}/{frame}.png")
    checksum = verified_hash(path)
    if checksum and object_continuity.verify_frame(path, shot.get("object_continuity", {}), frame, checksum):
        return checksum
    return None


_STATE_KEYS = ("object_continuity", "cross_shot_state_sha256", "cache_key", "plan_sha256")


def dirty_frame_span(base, current):
    """Frames whose per-frame state changed between two renderer configs.

    Only state-only revisions return a partial span. Any other input change returns the
    whole timeline so callers fall back to a full render instead of reusing stale pixels.
    """
    from clapperboard.produce import digest

    old = (base or {}).get("plugins", {}).get("renderer")
    new = (current or {}).get("plugins", {}).get("renderer")
    if not old or not new or set(old) != set(new):
        return None
    if base.get("spec_sha256") != current.get("spec_sha256"):
        return None
    total = max(shot["end_frame"] for shot in new["shots"]) + 1
    if ({key: value for key, value in old.items() if key != "shots"}
            != {key: value for key, value in new.items() if key != "shots"}):
        return (0, total - 1)
    previous = {shot["id"]: shot for shot in old["shots"]}
    if {shot["id"] for shot in new["shots"]} != set(previous):
        return (0, total - 1)
    first = last = None
    for shot in new["shots"]:
        prior = previous[shot["id"]]
        unchanged = {key: value for key, value in prior.items() if key not in _STATE_KEYS}
        wanted = {key: value for key, value in shot.items() if key not in _STATE_KEYS}
        if unchanged != wanted:
            first = shot["start_frame"] if first is None else min(first, shot["start_frame"])
            last = shot["end_frame"] if last is None else max(last, shot["end_frame"])
            continue
        before, after = prior.get("object_continuity") or {}, shot.get("object_continuity") or {}
        for frame in range(shot["start_frame"], shot["end_frame"] + 1):
            if digest(object_continuity.at_frame(before, frame)) != digest(
                    object_continuity.at_frame(after, frame)):
                first = frame if first is None else min(first, frame)
                last = frame if last is None else max(last, frame)
    return None if first is None else (first, last)


def full_cache(action, root, config, base, frame_range=None):
    """Check all source frames before GPU admission, including unselected patch frames."""
    identity = config["plugins"]["renderer"]
    if identity.get("retained"):
        return False
    quality = identity.get("render_quality", {})
    if quality.get("effective_device") in ("CUDA", "OPTIX", "EEVEE") and not identity.get("cache_device"):
        return False
    cache = confined(root, "cache")
    complete = True
    index = 0
    for shot in identity["shots"]:
        start, end = shot["start_frame"], shot["end_frame"]
        frames = [(start + end) // 2] if action == "pilot" else range(start, end + 1)
        for frame in frames:
            selected = frame_range is not None and frame_range[0] <= index <= frame_range[1]
            if not cached_frame(cache, shot, frame) and (
                    base is None or selected or not cached_frame(base, shot, frame)):
                if frame_range is not None and not selected:
                    raise ValueError(f"{shot['id']} frame {frame}: outside the requested range and no compatible cache")
                complete = False
                if frame_range is None:
                    return False
            index += 1
    return complete


def shot_frame(bpy, scene, root: Path, base: Path | None, shot: dict, frame: int,
               scene_objects=None, *, allow_render=True) -> tuple[Path, str]:
    filename = f"{shot['cache_key']}/{frame}.png"
    path = confined(root, filename)
    contract = shot.get("object_continuity", {})
    checksum = cached_frame(root, shot, frame)
    if checksum:
        print(f"STAGE reused {shot['id']} {frame}", flush=True)
        return path, checksum
    path.parent.mkdir(parents=True, exist_ok=True)
    previous = confined(base, filename) if base else None
    checksum = cached_frame(base, shot, frame) if previous else None
    if checksum:
        materialize(previous, path, checksum)
        stage = "reused"
    else:
        if not allow_render:
            raise ValueError(f"{shot['id']} frame {frame}: outside the requested range and no compatible cache")
        scene.frame_set(frame)
        object_continuity.apply_frame(scene, scene_objects or contract, frame)
        temporary = confined(path.parent, path.stem + ".part.png")
        scene.render.filepath = str(temporary)
        if bpy.ops.render.render(write_still=True) != {"FINISHED"}:
            raise RuntimeError(f"Blender could not render {shot['id']} frame {frame}")
        checksum = file_hash(temporary)
        temporary.replace(path)
        stage = "rendered"
    record = confined(path.parent, path.name + ".sha256.part")
    record.write_text(checksum + "\n", encoding="ascii")
    record.replace(confined(path.parent, path.name + ".sha256"))
    if contract:
        data = confined(path.parent, path.name + ".objects.json.part")
        data.write_text(json.dumps(object_continuity.frame_record(contract, frame, checksum)), encoding="utf-8")
        data.replace(confined(path.parent, path.name + ".objects.json"))
    print(f"STAGE {stage} {shot['id']} {frame}", flush=True)
    return path, checksum


def bind_cameras(scene, shots: list[dict]) -> list:
    cameras = []
    for shot in shots:
        if "marker" in shot:
            marker = scene.timeline_markers.get(shot["marker"])
            camera = marker.camera if marker else None
        else:
            camera = scene.objects.get(shot["camera"])
        if camera is None or camera.type != "CAMERA":
            raise ValueError(f"{shot['id']}: camera or camera-bound marker not found")
        cameras.append(camera)
    return cameras


def jpg(ffmpeg: str, args: list[str], out: Path) -> None:
    temporary = confined(out.parent, out.stem + ".part.jpg")
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args,
                    "-frames:v", "1", "-q:v", "3", str(temporary)],
                   stdin=subprocess.DEVNULL, check=True, **headless.options())
    temporary.replace(out)


def run_blender(action: str, root: Path, config_hash: str, ffmpeg: str, base: Path | None,
                frame_range=None, *, cache_only=False) -> None:

    raw = (root.parent / "render_config.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != config_hash:
        raise ValueError("Renderer configuration changed before Blender started")
    config = json.loads(raw)
    identity = config["plugins"]["renderer"]
    verify_inputs(identity)
    settings = config["settings"]
    shots = identity["shots"]
    bpy = scene = None
    cameras = [None] * len(shots)
    if not cache_only:
        import bpy

        bpy.ops.wm.open_mainfile(filepath=identity["scene"]["path"], use_scripts=False)
        scene = bpy.context.scene
        cameras = bind_cameras(scene, shots)
        if "render_quality" in identity:
            import render_quality

            render_quality.apply(bpy, scene, identity["render_quality"])
        scene.render.resolution_x, scene.render.resolution_y = settings["width"], settings["height"]
        scene.render.resolution_percentage = 100
        scene.render.fps, scene.render.fps_base = settings["fps"], 1
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGB"
        scene.render.use_multiview = False
        scene.render.use_file_extension = True
        scene.render.use_sequencer = False
        scene.render.use_border = False
    cache = confined(root, "cache")
    representatives = []
    index = 0
    if scene is not None:
        default_blur = scene.render.use_motion_blur, scene.render.motion_blur_shutter
    for shot, camera in zip(shots, cameras):
        start, end = shot["start_frame"], shot["end_frame"]
        middle = (start + end) // 2
        if scene is not None:
            scene.timeline_markers.clear()
            scene.timeline_markers.new(shot["id"], frame=start).camera = camera
            scene.camera = camera
            angle = camera.get("clapperboard_shutter_angle")
            scene.render.use_motion_blur, scene.render.motion_blur_shutter = (
                default_blur if angle is None else (angle > 0, angle / 360)
            )
            scene.frame_start, scene.frame_end = start, end
        frames = [middle] if action == "pilot" else range(start, end + 1)
        for frame in frames:
            selected = frame_range is None or frame_range[0] <= index <= frame_range[1]
            source = base if frame_range is None or not selected else None
            image, checksum = shot_frame(bpy, scene, cache, source, shot, frame, identity.get("object_continuity"),
                                         allow_render=selected and not cache_only)
            if action == "render":
                materialize(image, confined(root, f"frames/{index:04}.png"), checksum)
                index += 1
            if frame == middle:
                representatives.append((image, checksum))
    if action == "pilot":
        for number, (image, checksum) in enumerate(representatives):
            materialize(image, confined(root, f"pilot/shot_{number:04}.png"), checksum)
        for file in confined(root, "pilot").glob("shot_*.png"):
            if file.stem[4:].isdigit() and int(file.stem[4:]) >= len(representatives):
                file.unlink()
    else:
        with tempfile.TemporaryDirectory(dir=confined(root, "review")) as directory:
            for number, (image, _) in enumerate(representatives):
                shutil.copyfile(image, Path(directory) / f"{number:04}.png")
            rows = -(-len(representatives) // 3)
            jpg(ffmpeg, ["-start_number", "0", "-i", str(Path(directory) / "%04d.png"),
                         "-vf", f"scale=480:270,tile=3x{rows}"], confined(root, "review/film.jpg"))
        cover = settings["cover"]
        width, height = cover["width"], cover["height"]
        jpg(ffmpeg, ["-i", str(representatives[0][0]), "-vf",
                     f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                     f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"],
            confined(root, f"delivery/cover_{width}x{height}.jpg"))
    verify_inputs(identity)


if __name__ == "__main__":
    action, output, checksum, ffmpeg, base_cache, *frames = sys.argv[sys.argv.index("--") + 1:]
    cache_only = "--cache-only" in frames
    if cache_only:
        frames.remove("--cache-only")
    run_blender(action, Path(output), checksum, ffmpeg, Path(base_cache) if base_cache else None,
                tuple(map(int, frames)) if frames else None, cache_only=cache_only)
