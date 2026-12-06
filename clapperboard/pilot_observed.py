"""Measure the projected area and silhouette contrast of subjects in actual pilot RGB frames."""
import hashlib
import io
import json
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from clapperboard import headless, observed_compare, shot_review, storyboard_renderer, work
from clapperboard.produce import ProduceError, _lock_guard, digest, sha256


# SHA-256 of the original integer-mask worker as packaged and as checked out on Windows.
LEGACY_INDEX_WORKERS = (
    "3db822b4e7ca8b1b166da70cd420774c4d9a0171acecd5fa55559364e648363a",
    "761989f346eabc9053bbe7c757bcd0cef75419de9db7672080a4a9e9cf250e73",
)


class MissingObservation(ProduceError):
    """No measured index exists for this exact pilot and worker."""


def _metrics(mask, luma):
    """Mean absolute display-luma difference across local silhouette edges, normalized to [0, 1]."""
    import numpy as np

    # Cross horizontal and vertical edges over a small screen-relative distance.
    # This includes antialiased edges without comparing unrelated distant scenery.
    span = max(1, round(min(mask.shape) / 250))
    contrast_sum, edges = 0.0, 0
    for members, values in ((mask, luma), (mask.T, luma.T)):
        boundary = members[:, :-span] != members[:, span:]
        differences = values[:, :-span] - values[:, span:]
        contrast_sum += np.abs(differences[boundary]).sum(dtype=np.float64)
        edges += int(boundary.sum())
    count = int(mask.sum())
    result = {"full_pixels": count, "area_fraction": count / mask.size,
              "contrast": float(contrast_sum / edges) if edges else 0.0, "boundary_samples": edges}
    if count:
        height, width = mask.shape
        y, x = np.nonzero(mask)
        result["centroid_xy"] = [float((x.mean() + 0.5) / width), float((y.mean() + 0.5) / height)]
        box = [int(x.min()), int(y.min()), int(x.max()) + 1, int(y.max()) + 1]
        result["pixel_bounds"] = {"size": [width, height], "xyxy": box}
        result["box_xyxy"] = [v / n for v, n in zip(box, (width, height, width, height))]
    return result


def _observations(directory, frames, dimensions, expected, asset_bounds):
    import numpy as np
    from PIL import Image

    if sha256(directory / "frames.json") != expected["frames_sha256"]:
        raise ProduceError("Pilot frame manifest changed")
    manifest_path = directory / "frames.index.json"
    manifest_bytes = manifest_path.read_bytes()
    if hashlib.sha256(manifest_bytes).hexdigest() != (directory / "index.sha256").read_text(encoding="utf-8").strip():
        raise ProduceError("Pilot object index receipt changed")
    manifest = json.loads(manifest_bytes)
    if any(manifest.get(k) != v for k, v in expected.items()):
        raise ProduceError("Pilot index pass provenance differs from its inputs")
    ids = expected["object_ids"]
    result, checked_bounds = {}, {}
    for row, record in zip(frames, manifest["records"], strict=True):
        if (record["shot"], record["frame"], record["rgb_sha256"]) != (row["shot"], row["frame"], row["sha256"]):
            raise ProduceError("Object index and pilot frame differ")
        data = Path(row["path"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise ProduceError("Pilot RGB changed during measurement")
        with Image.open(io.BytesIO(data)) as rgb:
            if rgb.format != "PNG" or rgb.size != dimensions:
                raise ProduceError("Pilot RGB size or format differs from the locked configuration")
            pixels = np.asarray(rgb.convert("RGB"), dtype=np.float32) / 255
        luma = pixels @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
        labels = observed_compare.pixels(directory, record, dimensions)
        if int(labels.max()) > len(ids):
            raise ProduceError("Unexpected object index in observed pass")
        subjects = {}
        for subject, members in row["subjects"].items():
            metrics = _metrics(np.isin(labels, [ids[name] for name in members]), luma)
            if subject in record["subject_bounds_world"]:
                box = record["subject_bounds_world"][subject]
                metrics["bbox_world"] = box
                metrics["center_world"] = [(a + b) / 2 for a, b in zip(*box, strict=True)]
            subjects[subject] = metrics
        result[row["shot"]] = subjects
        bounds = record["static_asset_bounds_world"]
        for name, box in bounds.items():
            if (name not in row["clearance_assets"] or np.shape(box) != (2, 3)
                    or not np.isfinite(box).all() or not np.all(np.asarray(box[0]) <= box[1])):
                raise ProduceError("Invalid evaluated asset bounding box")
        checked_bounds[row["shot"]] = bounds
    if asset_bounds is not None:
        asset_bounds.update(checked_bounds)
    return result


def _geometry(directory, record, dimensions):
    from PIL import Image

    if record.get("format") != "clapperboard-pilot-passes/1":
        raise ProduceError("Unknown pilot geometry evidence version")

    def bind(row, suffix):
        file = row["file"]
        path = work.external_path(directory, file)
        if Path(file).name != file or path.suffix.lower() != suffix or sha256(path) != row["sha256"]:
            raise ProduceError("Pilot geometry artifact differs from its receipt")
        if suffix == ".png":
            with Image.open(path) as image:
                if image.format != "PNG" or image.size != dimensions:
                    raise ProduceError("Unexpected dimensions or format for geometry control")
                image.verify()
        if suffix == ".exr":
            with path.open("rb") as artifact:
                if artifact.read(4) != bytes.fromhex("762f3101"):
                    raise ProduceError("Pilot geometry is not OpenEXR")
        return {**row, "path": str(path)}

    return {**record, "native": bind(record["native"], ".exr"),
            "depth": bind(record["depth"], ".png"), "normal": bind(record["normal"], ".png"),
            "pose": bind(record["pose"], ".json"),
            "masks": {name: bind(row, ".png") for name, row in record["masks"].items()},
            "ray_method": "sampled evaluated mesh surface, first geometric hit; ignores material cutouts",
            "coordinates": "normalized, top-left origin; projected vertex bounds are unclamped"}


def read_geometry(run, config, shot, measurement):
    """Read verified optional geometry for an existing pilot without launching Blender."""
    root = work.external_path(run, "review/observed")
    if not root.is_dir():
        return None
    config_path = work.external_path(run, "render_config.json")
    checksum = sha256(config_path)
    dimensions = config.get("settings", {}).get("width"), config.get("settings", {}).get("height")
    worker = Path(__file__).with_name("observed_index_pass.py")
    pins = {"config_sha256": checksum, "worker_sha256": sha256(worker),
            "geometry_worker_sha256": sha256(worker.with_name("observed_geometry_passes.py"))}
    for candidate in sorted(root.glob("*/frames.index.json")):
        try:
            directory = work.external_path(root, candidate.parent.name)
            raw = work.external_path(directory, candidate.name).read_bytes()
            manifest = json.loads(raw)
            if any(manifest.get(key) != expected for key, expected in pins.items()):
                continue
            if (hashlib.sha256(raw).hexdigest() != work.external_path(directory, "index.sha256").read_text(encoding="utf-8").strip()
                    or sha256(work.external_path(directory, "frames.json")) != manifest["frames_sha256"]
                    or digest({key: value for key, value in manifest.items() if key != "records"}) != directory.name):
                continue
            for row in manifest["records"]:
                if (row["shot"], row["frame"], row["rgb_sha256"]) == (shot, measurement["frame"], measurement["sha256"]):
                    return _geometry(directory, row["geometry_passes"], dimensions)
        except (OSError, ProduceError, ValueError, KeyError, TypeError):
            continue
    return None


def measure(run: Path, config: dict, frames: list[dict], blender: str, *, cached_only=False, asset_bounds=None,
            passes=None, depth_range=None) -> dict:
    """Compare actual RGB to a pinhole surface ID mask; optionally return verified asset bounds over each shot."""
    if depth_range is not None and (passes is None or len(depth_range) != 2
            or not all(math.isfinite(value) for value in depth_range)
            or not 0 < depth_range[0] < depth_range[1]):
        raise ProduceError("Depth export requires 0 < near < far")
    run = run.resolve()
    config_path = work.external_path(run, "render_config.json")
    config_data = config_path.read_bytes()
    if json.loads(config_data) != config:
        raise ProduceError("Pilot configuration changed before measurement")
    identity = config["plugins"]["renderer"]
    if not frames or len({f["shot"] for f in frames}) != len(frames):
        raise ProduceError("Expected one representative RGB per selected shot")
    from clapperboard import retained_shots

    origins = retained_shots.shot_sources(identity) if "retained" in identity else {}
    source = origins.get(frames[0]["shot"], identity)
    if any(origins.get(row["shot"], identity) is not source for row in frames):
        combined = {}
        for row in frames:
            combined.update(measure(run, config, [row], blender, cached_only=cached_only, asset_bounds=asset_bounds,
                                    passes=passes, depth_range=depth_range))
        return combined
    if Path(blender).resolve() != Path(source["blender"]["path"]).resolve():
        raise ProduceError("Pilot observation needs the same Blender binary")
    storyboard_renderer.verify_inputs(identity)
    if source is not identity:
        storyboard_renderer.verify_inputs(source)
    shots = {s["id"]: s for s in source["shots"]}
    plan = json.loads(Path(source["scene_plan"]["path"]).read_bytes())
    objects = {obj["id"]: obj for obj in plan["objects"]}
    clearance_assets = sorted(name for name, obj in objects.items() if "asset" in obj
                              and obj.get("camera_space") != "visible_interior")
    selected = set(clearance_assets)
    rows = []
    for row in frames:
        shot_id = row["shot"]
        evidence, still = shot_review.evidence(run, config, shot_id)
        if (Path(row["path"]).resolve() != still or row["frame"] != evidence["frame"]
                or row["sha256"] != evidence["sha256"]):
            raise ProduceError(f"{shot_id}: observation requires the verified pilot still")
        groups = row["subjects"]
        if not groups or any(not members or not isinstance(members, list) or not set(members) <= objects.keys()
                             for members in groups.values()):
            raise ProduceError(f"{shot_id}: each observed subject must name existing scene objects")
        selected.update(name for members in groups.values() for name in members)
        item = {"shot": shot_id, "frame": evidence["frame"], "path": str(still),
                "sha256": evidence["sha256"], "subjects": groups, "clearance_assets": clearance_assets}
        if shots[shot_id].get("object_continuity"):
            state = f"cache/{evidence['cache_key']}/{evidence['frame']}.png.objects.json"
            item["state_receipt"] = str(work.external_path(work.renderer_work_dir(run), state))
        if passes is not None:
            item["geometry_passes"] = depth_range
        rows.append(item)
    worker = Path(__file__).with_name("observed_index_pass.py")
    payload = json.dumps(rows, sort_keys=True, ensure_ascii=False).encode("utf-8")
    expected = {"config_sha256": hashlib.sha256(config_data).hexdigest(),
                "frames_sha256": hashlib.sha256(payload).hexdigest(), "worker_sha256": sha256(worker),
                "camera_visible_subset": [], "object_ids": {s: i for i, s in enumerate(sorted(selected), 1)}}
    if passes is not None:
        expected["geometry_worker_sha256"] = sha256(worker.with_name("observed_geometry_passes.py"))
    key = digest(expected)
    root = work.external_path(run, "review/observed")
    directory = work.external_path(root, key)
    dimensions = (config["settings"]["width"], config["settings"]["height"])

    def read_measurements(location, pins=expected):
        from clapperboard import geometry_visibility, shot_bounds

        bounds = {} if asset_bounds is not None else None
        measured = _observations(location, rows, dimensions, pins, bounds)
        if passes is not None:
            index = json.loads((location / "frames.index.json").read_bytes())
            passes.update({row["shot"]: _geometry(location, row["geometry_passes"], dimensions)
                           for row in index["records"]})
        if bounds is not None and clearance_assets:
            authored = {s["id"]: s for s in plan["shots"]}
            for name, boxes in bounds.items():
                required = geometry_visibility.clearance_assets(plan, authored[name])
                missing = [asset for asset, moving in required.items() if moving or asset not in boxes]
                if missing:
                    boxes.update(shot_bounds.measure(run, source, shots[name], missing, blender, cached_only=cached_only))
        if bounds is not None:
            asset_bounds.update(bounds)
        return measured

    if passes is None and not directory.is_dir():
        for worker_sha in LEGACY_INDEX_WORKERS:
            legacy = {**expected, "worker_sha256": worker_sha}
            fallback = work.external_path(root, digest(legacy))
            if fallback.is_dir():
                return read_measurements(fallback, legacy)
    if cached_only:
        if not directory.is_dir():
            raise MissingObservation("Pilot observation is missing for these inputs")
        return read_measurements(directory)
    root.mkdir(parents=True, exist_ok=True)
    with work.external_path(root, key + ".guard").open("a+b") as guard:
        try:
            _lock_guard(guard)
        except OSError as exc:
            raise ProduceError("This pilot observation is already running; retry when it completes") from exc
        if directory.exists():
            return read_measurements(directory)
        with TemporaryDirectory(dir=root) as temporary:
            inputs = Path(temporary) / "frames.json"
            inputs.write_bytes(payload)
            stage = Path(temporary) / "index"
            command = [blender, "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
                       "--python", str(worker), "--", str(config_path), str(inputs), str(stage), str(worker.parent)]
            log = work.external_path(root, key + ".log")
            with log.open("wb") as log_file:
                result = subprocess.run(command, stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                        env=headless.environment(), **headless.options())
            if result.returncode:
                raise ProduceError(f"Pilot object index failed (exit {result.returncode}): {log}")
            inputs.rename(stage / "frames.json")
            (stage / "index.sha256").write_text(sha256(stage / "frames.index.json") + "\n", encoding="utf-8")
            measurements = read_measurements(stage)
            if config_path.read_bytes() != config_data:
                raise ProduceError("Pilot configuration changed during observation")
            storyboard_renderer.verify_inputs(identity)
            if source is not identity:
                storyboard_renderer.verify_inputs(source)
            stage.rename(directory)
            if passes is not None:
                # Staging paths are never published to callers.
                index = json.loads((directory / "frames.index.json").read_bytes())
                passes.update({row["shot"]: _geometry(directory, row["geometry_passes"], dimensions)
                               for row in index["records"]})
            return measurements
