"""Select immutable pilot evidence and the scene that produced a retained cut."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

if __package__:
    from clapperboard import storyboard_renderer as renderer
else:
    directory = Path(__file__).resolve().parent
    sys.path[:0] = [str(directory), str(directory.parent)]
    from clapperboard import storyboard_renderer as renderer


def prepare(work_id, run, take, shot_ids, spec):
    from clapperboard import shot_review, work
    from clapperboard.produce import ProduceError, digest, sha256

    if not take or not shot_ids or len(set(shot_ids)) != len(shot_ids):
        raise ProduceError("Specify one source take and distinct retained shot IDs")
    base = work.run_dir(work_id, take)
    if base.resolve() == run.resolve() or work.render_alive(base):
        raise ProduceError("Retained shots require a different, inactive source take")
    config = json.loads(work.external_path(base, "render_config.json").read_bytes())
    revision = f"pilot-reel-{digest(config)[:16]}"
    job_path = work.external_path(base, revision + ".job.json")
    job = json.loads(job_path.read_bytes())
    if job["work"] != work_id or job["job_id"] != f"{work_id}-{take}-{revision}":
        raise ProduceError("Source pilot job belongs to another work or take")
    path = work.external_path(work.output_dir(spec, base, job, revision), "receipt.json")
    receipt = json.loads(path.read_bytes())
    if (receipt["work"] != work_id or receipt["job_sha256"] != sha256(job_path)
            or receipt["plugins"] != config["plugins"]):
        raise ProduceError("Source pilot receipt does not match its job and renderer")
    checksum = sha256(path)
    frames = {f["frame"]: f["sha256"] for f in receipt["inputs"]["frames"]["files_sha256"]}
    source = config["plugins"]["renderer"]
    shots = {}
    for name in shot_ids:
        evidence, still = shot_review.evidence(base, config, name)
        if frames.get(str(still)) != evidence["sha256"]:
            raise ProduceError(f"{name}: source pilot receipt disagrees with the shot cache")
        origin = source.get("retained", {}).get("shots", {}).get(name)
        shots[name] = origin or {"receipt": str(path), "receipt_sha256": checksum,
                                 "still": str(still), "still_sha256": evidence["sha256"]}
    return {"take": take, "settings": {k: config["settings"][k] for k in ("width", "height", "fps")},
            "shots": shots}


def _sources(selection):
    """Resolve shot origins from hash-pinned formal pilot receipts (including inherited cuts)."""
    result = {}
    receipts = {}
    for name, ref in selection["shots"].items():
        key = (ref["receipt"], ref["receipt_sha256"])
        if key not in receipts:
            raw = Path(key[0]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != key[1]:
                raise ValueError(f"{name}: retained pilot receipt changed")
            receipt = json.loads(raw)
            renderer = receipt["plugins"]["renderer"]
            shots = {shot["id"]: (i, shot) for i, shot in enumerate(renderer["shots"])}
            frames = {r["frame"]: r["sha256"] for r in receipt["inputs"]["frames"]["files_sha256"]}
            receipts[key] = renderer, shots, frames
        renderer, shots, frames = receipts[key]
        still = Path(ref["still"])
        if (name not in shots or still.name != f"shot_{shots[name][0]:04}.png"
                or frames.get(str(still)) != ref["still_sha256"]
                or hashlib.sha256(still.read_bytes()).hexdigest() != ref["still_sha256"]):
            raise ValueError(f"{name}: retained frame differs from its original pilot")
        result[name] = renderer
    return result


def shot_sources(identity):
    return _sources(identity["retained"]) if "retained" in identity else {}


def needs_gpu(identity):
    origins = shot_sources(identity)
    return any(origins.get(s["id"], identity).get("render_quality", {}).get("effective_device") != "CPU"
               for s in identity["shots"])


def _implementation_hash():
    # Git can check out the same source with LF or CRLF on this host.
    return hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def bind(config, pinned, selection):
    """Bind retained cuts to their original pixels, camera, timing and render identity."""
    if pinned is not None and selection is not None and selection != pinned.get("retained"):
        raise ValueError("Retained shots are pinned at take creation; use a new take for different cuts")
    selection = selection if pinned is None else pinned.get("retained")
    if selection is None:
        return
    if any(config["settings"][k] != selection["settings"][k] for k in ("width", "height", "fps")):
        raise ValueError("Retained shots require the source resolution and frame rate")
    identity = config["plugins"]["renderer"]
    identity["retained"] = selection
    identity["retained_renderer_sha256"] = _implementation_hash()
    shots = identity["shots"]
    by_id = {s["id"]: i for i, s in enumerate(shots)}
    for name, origin in shot_sources(identity).items():
        if name not in by_id or origin["blender"] != identity["blender"]:
            raise ValueError(f"{name}: retained shot or source Blender identity differs")
        original = next(s for s in origin["shots"] if s["id"] == name)
        index = by_id[name]
        if any(shots[index][k] != original[k] for k in ("start_frame", "end_frame")):
            raise ValueError(f"{name}: retained shot timing differs")
        shots[index] = original.copy()


def verify_inputs(identity):
    if _implementation_hash() != identity["retained_renderer_sha256"]:
        raise ValueError("Retained shot renderer changed since pilot")
    originals = shot_sources(identity)
    for origin in {id(v): v for v in originals.values()}.values():
        renderer.verify_inputs(origin)
    return originals


def plan(spec, run_dir, action, tools):
    command = renderer.plan(spec, run_dir, action, tools)
    # Keep the original renderer and its source fingerprint for all ordinary takes.
    command["cmd"][command["cmd"].index("--python") + 1] = str(Path(__file__).resolve())
    return command


def _publish(source, target, checksum):
    """Canonical shot/cache paths share immutable frame bytes with the component renderer."""
    if target.is_file() and renderer.file_hash(target) == checksum:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = renderer.confined(target.parent, target.name + ".part")
    if temporary.exists():
        temporary.unlink()
    try:
        os.link(source, temporary)
    except OSError:
        renderer.materialize(source, target, checksum)
        return
    if renderer.file_hash(temporary) != checksum:
        raise ValueError(f"Source frame changed: {source}")
    temporary.replace(target)


def _publish_cache(image, target, shot, frame, checksum):
    contract = shot.get("object_continuity", {})
    if not renderer.object_continuity.verify_frame(image, contract, frame, checksum):
        raise ValueError(f"{shot['id']}: object evidence differs for frame {frame}")
    _publish(image, target, checksum)
    for suffix in (".png.sha256", ".png.objects.json") if contract else (".png.sha256",):
        record = renderer.confined(image.parent, image.with_suffix(suffix).name)
        destination = renderer.confined(target.parent, target.with_suffix(suffix).name)
        _publish(record, destination, renderer.file_hash(record))


def _cache(root, shot, frame, ref):
    relative = f"cache/{shot['cache_key']}/{frame}.png"
    path = renderer.confined(root, relative)
    source = renderer.confined(Path(ref["still"]).parent.parent, relative)
    checksum = ref["still_sha256"]
    if renderer.verified_hash(source) != checksum:
        raise ValueError(f"{shot['id']}: retained cache differs from its pilot")
    _publish_cache(source, path, shot, frame, checksum)
    return path


def run(action, root, checksum, ffmpeg, base):
    raw = (root.parent / "render_config.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != checksum:
        raise ValueError("Retained render configuration changed")
    config = json.loads(raw)
    identity = config["plugins"]["renderer"]
    renderer.verify_inputs(identity)
    originals = verify_inputs(identity)
    refs = identity["retained"]["shots"]
    groups = {}
    representatives = {}
    positional = {}
    offset = 0
    for i, shot in enumerate(identity["shots"]):
        name = shot["id"]
        middle = (shot["start_frame"] + shot["end_frame"]) // 2
        positional[name] = i, offset
        offset += shot["end_frame"] - shot["start_frame"] + 1
        if name in refs and action == "pilot":
            representatives[i] = (_cache(root, shot, middle, refs[name]), refs[name]["still_sha256"])
            print(f"STAGE reused {name} {middle}", flush=True)
            continue
        key = refs[name]["receipt_sha256"] if name in refs else "current"
        groups.setdefault(key, []).append(shot)
    for shots in groups.values():
        name = shots[0]["id"]
        origin = originals.get(name, identity)
        component = {**config, "plugins": {"renderer": {**origin, "shots": shots}}}
        component["plugins"]["renderer"].pop("retained", None)
        data = json.dumps(component, sort_keys=True).encode("utf-8")
        key = hashlib.sha256(data).hexdigest()
        directory = renderer.confined(root, "cuts/" + key[:16])
        stage = renderer.confined(directory, "w")
        for folder in ("pilot", "review", "delivery", "frames", "cache"):
            renderer.confined(stage, folder).mkdir(parents=True, exist_ok=True)
        scoped_config = renderer.confined(directory, "render_config.json")
        if not scoped_config.is_file():
            from clapperboard.produce import write_bytes
            write_bytes(scoped_config, data)
        if scoped_config.read_bytes() != data:
            raise ValueError("Component render configuration changed")
        source_cache = Path(refs[name]["still"]).parent.parent / "cache" if name in refs else base
        for shot in shots:
            if shot["id"] in refs:
                mid = (shot["start_frame"] + shot["end_frame"]) // 2
                _cache(stage, shot, mid, refs[shot["id"]])
        renderer.run_blender(action, stage, key, ffmpeg, source_cache)
        for shot in shots:
            i, offset = positional[shot["id"]]
            start, end = shot["start_frame"], shot["end_frame"]
            middle = (start + end) // 2
            for frame in ([middle] if action == "pilot" else range(start, end + 1)):
                relative = f"cache/{shot['cache_key']}/{frame}.png"
                image = renderer.confined(stage, relative)
                digest = renderer.verified_hash(image)
                if not digest:
                    raise ValueError(f"{shot['id']}: component render produced an unverified frame")
                target = renderer.confined(root, relative)
                _publish_cache(image, target, shot, frame, digest)
                if action == "render":
                    _publish(image, renderer.confined(root, f"frames/{offset + frame - start:04}.png"), digest)
                if frame == middle:
                    representatives[i] = target, digest
    if action == "pilot":
        for i, (path, digest) in representatives.items():
            _publish(path, renderer.confined(root, f"pilot/shot_{i:04}.png"), digest)
    if action == "render":
        with tempfile.TemporaryDirectory(dir=renderer.confined(root, "review")) as directory:
            for i, (path, digest) in representatives.items():
                _publish(path, Path(directory) / f"{i:04}.png", digest)
            rows = (len(representatives) + 2) // 3
            renderer.jpg(ffmpeg, ["-start_number", "0", "-i", str(Path(directory) / "%04d.png"),
                                  "-vf", f"scale=480:270,tile=3x{rows}"], renderer.confined(root, "review/film.jpg"))
        cover = config["settings"]["cover"]
        w, h = cover["width"], cover["height"]
        renderer.jpg(ffmpeg, ["-i", str(representatives[0][0]), "-vf", f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                              f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"], renderer.confined(root, f"delivery/cover_{w}x{h}.jpg"))
    renderer.verify_inputs(identity)
    verify_inputs(identity)


if __name__ == "__main__":
    action, path, checksum, ffmpeg, base = sys.argv[sys.argv.index("--") + 1:]
    run(action, Path(path), checksum, ffmpeg, Path(base) if base else None)
