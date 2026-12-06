"""Generate and approve work-scoped 3D asset candidates."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time

from clapperboard import director_providers, gpu, headless, plugins, scene_builder, scene_plan, visual, work
from clapperboard.mesh_stage_worker import STAGES
from clapperboard.produce import ProduceError, digest as record_digest, sha256, write_json

ENGINES = {
    "triposr": ("VAST-AI-Research/TripoSR", "stabilityai/TripoSR"),
    "triposg": ("VAST-AI-Research/TripoSG", "VAST-AI/TripoSG"),
}
SCHEMA = "clapperboard-mesh-receipt/1"
ASSET_ID = re.compile(r"[A-Za-z0-9_-]{1,96}")
MESH_FILE = "mesh.glb"
PREVIEW = "preview.png"
BLEND_FILE = "asset.blend"
COMPLETED = {"CANDIDATE", "DIRECTOR_ADOPTED", "USER_ACCEPTED"}


def entry_point(engine):
    return plugins.provider_entry(engine, plugins.MESH_GROUP, ENGINES, "mesh generator")


def asset_runs(work_id):
    work.manifest_path(work_id)
    work_root = work.ROOT.resolve()
    root = work_root / "runs" / "works" / work_id / "mesh"
    if root.resolve() != root:
        raise ProduceError("Mesh runs root must not redirect outside its directory")
    return root


def asset_run(work_id, run_id):
    if not ASSET_ID.fullmatch(run_id):
        raise ProduceError("Invalid mesh run ID")
    root = asset_runs(work_id)
    run = root / run_id
    if run.resolve() != root.resolve() / run_id:
        raise ProduceError("Mesh run must not redirect outside its directory")
    return run


def file_in_run(run, name):
    return work.external_path(run, name)


def _read(work_id, run_id):
    run = asset_run(work_id, run_id)
    value = json.loads(file_in_run(run, "receipt.json").read_bytes())
    if (value.get("schema"), value.get("purpose"), value.get("work"), value.get("id")) != (
        SCHEMA, "ASSET_3D", work_id, run_id,
    ):
        raise ProduceError("Invalid mesh receipt")
    return run, value


def artifact(run, receipt):
    name = receipt.get("artifact", MESH_FILE)
    if name not in {MESH_FILE, BLEND_FILE}:
        raise ProduceError("Unknown mesh artifact format")
    return file_in_run(run, name)


def _confirmed_asset(run, receipt):
    path = artifact(run, receipt)
    if receipt["state"] not in COMPLETED:
        raise ProduceError("Only a completed mesh can be used")
    if not path.is_file() or sha256(path) != receipt.get("sha256"):
        raise ProduceError("Source mesh hash changed or differs from its receipt")
    return path


def asset_version(receipt):
    """Stable across review-state updates."""
    return record_digest({key: receipt.get(key) for key in
                          ("work", "id", "sha256", "stage", "collection", "source")})


def version_row(work_id, run_id, *, verify=True):
    from clapperboard.context_refs import reference

    run, receipt = _read(work_id, run_id)
    if receipt["state"] not in COMPLETED or "stage" not in receipt:
        return None
    if verify:
        _confirmed_asset(run, receipt)
    parents = [reference("asset", receipt["sha256"])]
    if receipt.get("source_id"):
        parents.append(reference("asset-version", work_id, receipt["source_id"]))
    return {"ref": reference("asset-version", work_id, run_id), "kind": "asset-version",
            "sha256": asset_version(receipt), "relations": parents, "field": "",
            "path": str(file_in_run(run, "receipt.json")),
            "value": {key: receipt[key] for key in ("stage", "state", "asset", "source", "worker_metrics")
                      if key in receipt}}


def assets(work_id):
    """Return checked preview paths only from work-scoped candidate receipts."""
    result = []
    try:
        root = asset_runs(work_id)
    except ProduceError:
        return result
    for path in sorted(root.glob("*/receipt.json")):
        try:
            run, receipt = _read(work_id, path.parent.name)
            if receipt["state"] not in COMPLETED:
                continue
            preview = file_in_run(run, PREVIEW)
            digest = receipt.get("preview_sha256")
            if not digest or not preview.is_file() or sha256(preview) != digest:
                preview, digest = None, None
            result.append({"id": run.name, "state": receipt["state"], "preview": preview, "preview_sha256": digest,
                           **({"source_id": receipt["source_id"]} if "source_id" in receipt else {}),
                           **({"stage": receipt["stage"], "version": asset_version(receipt)} if "stage" in receipt else {})})
        except (OSError, ProduceError, ValueError, TypeError, KeyError, AttributeError):
            continue
    return result


def shared_root():
    if (visual.ROOT / ".git").is_file():
        common = subprocess.check_output(
            ["git", "-C", str(visual.ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            encoding="utf-8", **headless.options()).strip()
        return Path(common).parent
    return visual.ROOT


def system_guard():
    directory = visual.RUNTIME
    # Linked worktrees may have separate runtime copies but use one physical GPU.
    runtime = visual.ROOT / "runtime"
    if directory.is_relative_to(runtime):
        directory = shared_root() / directory.relative_to(visual.ROOT)
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    return (directory / ".clapperboard-gpu.guard").open("a+b")


def gpu_lease():
    return gpu.gpu_lease("blender")


def _same_process(record):
    started = work.process_started(record["pid"])
    return started is not None and abs(started - record["started_epoch"]) < 1


def _terminate(record):
    if _same_process(record):
        subprocess.run(["taskkill", "/PID", str(record["pid"]), "/T", "/F"],
                       capture_output=True, check=False, **headless.options())
        if _same_process(record):
            raise ProduceError("Cannot stop the mesh worker process tree")


def cancel(work_id, run_id):
    path = file_in_run(asset_run(work_id, run_id), "launch.json")
    launch = json.loads(path.read_bytes())
    active = _same_process(launch)
    if not active:
        raise ProduceError("Mesh worker is not running")
    _terminate(launch)
    return {"id": run_id, "stopped": True}


def run_process(plan, run, *, lease=None):
    with (run / "worker.log").open("wb") as log:
        launch_process = lease.popen if lease else subprocess.Popen
        proc = launch_process(plan.cmd, cwd=plan.cwd, env=plan.env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, **headless.options(group=True))
        launch = {"pid": proc.pid, "started_epoch": work.process_started(proc.pid) or time.time()}
        try:
            write_json(run / "launch.json", launch)
            return proc.wait()
        except BaseException:
            _terminate(launch)
            proc.wait()
            raise


def _builtin(engine, run, python, upstream, weights, dino_config, model_revision):
    from clapperboard import dependencies

    worker = Path(__file__).with_name("mesh_worker.py")
    if engine not in {candidate["id"] for candidate in dependencies.CAPABILITIES["mesh_3d"]}:
        raise ProduceError(f"Unsupported built-in mesh capability: {engine}")
    if not all((python, upstream, weights)):
        raise ProduceError("Built-in mesh generators need --python, --upstream and --weights")
    dependencies.safe_model_path(weights)
    if not python.is_file() or not upstream.is_dir() or not weights.is_dir():
        raise ProduceError("Mesh generator paths must be an existing interpreter and directories")
    if engine == "triposr" and (not dino_config or not dino_config.is_file()):
        raise ProduceError("TripoSR needs a local --dino-config")
    code_repo, model_repo = ENGINES[engine]
    commit = subprocess.check_output(["git", "-C", str(upstream), "rev-parse", "HEAD"],
                                     text=True, **headless.options()).strip()
    changed = subprocess.check_output(["git", "-C", str(upstream), "status", "--porcelain", "--untracked-files=no"],
                                      text=True, **headless.options())
    if changed:
        raise ProduceError("Model checkout has tracked local changes")
    files = sorted(p for p in weights.rglob("*") if p.is_file() and p.suffix in {".ckpt", ".safetensors", ".json", ".yaml"})
    if not files:
        raise ProduceError("No local model files found")
    identity = plugins.builtin_identity(worker, engine, "clapperboard.mesh_worker:main") | {
        "group": plugins.MESH_GROUP, "code_repository": code_repo, "model_repository": model_repo,
        "upstream_commit": commit, "model_revision": model_revision, "license": "MIT",
        "files_sha256": {p.relative_to(weights).as_posix(): sha256(p) for p in files},
    }
    cmd = [str(python), "-B", str(worker), engine, str(run / "input.png"), str(run / MESH_FILE),
           "--upstream", str(upstream), "--weights", str(weights), "--metrics", str(run / "worker.json")]
    if engine == "triposr":
        cmd += ["--dino-config", str(dino_config)]
        identity["dino_config_sha256"] = sha256(dino_config)
    return plugins.Plan(cmd, run, os.environ | {"HF_HOME": str(run / "hf-cache")}), identity


def mesh_metadata(path):
    document = scene_builder.validate_glb(path)
    accessors = document.get("accessors", [])
    meshes = document.get("meshes", [])
    has_colors = False
    vertices, faces = 0, 0
    for mesh in meshes:
        for primitive in mesh["primitives"]:
            attributes = primitive["attributes"]
            vertex_count = accessors[attributes["POSITION"]]["count"]
            vertices += vertex_count
            has_colors |= "COLOR_0" in attributes
            if primitive.get("mode", 4) == 4:
                faces += (accessors[primitive["indices"]]["count"] if "indices" in primitive else vertex_count) // 3
    if not vertices or not faces:
        raise ProduceError("Mesh output contains no triangle geometry")
    return {"vertices": vertices, "faces": faces, "vertex_colors": has_colors,
            "materials": len(document.get("materials", [])), "textures": len(document.get("textures", []))}


def _preview(run, mesh):
    blender = work.configured_tools(["blender"])["blender"]
    script = Path(__file__).with_name("mesh_preview.py")
    command = [
        blender, "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
        "--python", str(script), "--", str(mesh), str(run / PREVIEW),
    ]
    with (run / "preview.log").open("wb") as log:
        subprocess.run(command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                       check=True, timeout=120, **headless.options())
    return sha256(file_in_run(run, PREVIEW))


def generate(work_id, engine, source, run_id, *, python=None, upstream=None, weights=None, dino_config=None,
             preview=False, model_revision=None):
    spec = work.manifest(work_id)
    ep = entry_point(engine)
    run = asset_run(work_id, run_id)
    source = source.resolve(strict=True)
    if source.suffix.lower() != ".png" or not source.is_file():
        raise ProduceError("Mesh generation expects a local PNG input")
    run.mkdir(parents=True)
    receipt = {"schema": SCHEMA, "purpose": "ASSET_3D", "work": work_id, "id": run_id,
               "state": "FAILED", "events": [], "source": {"path": str(source)}}
    try:
        shutil.copyfile(source, run / "input.png")
        receipt["source"]["sha256"] = sha256(run / "input.png")
        if ep is None:
            paths = [p.resolve() if p is not None else None for p in (python, upstream, weights, dino_config)]
            plan, identity = _builtin(engine, run, *paths, model_revision)
        else:
            planner, identity = plugins.load(ep, kind="mesh generator")
            plan = plugins.plan(planner, spec, run, "mesh", {
                "input": str(run / "input.png"), "output": str(run / MESH_FILE), "python": sys.executable,
            })
        receipt["generator"] = identity
        start = time.perf_counter()
        metrics = receipt["metrics"] = {}
        with gpu.gpu_lease("mesh", metrics=metrics) as lease:
            code = run_process(plan, run, lease=lease)
        metrics.update(wall_s=time.perf_counter() - start, gpu_baseline_mib=metrics["initial_vram_mib"],
                       gpu_after_mib=metrics.get("final_vram_mib"))
        receipt["exit_code"] = code
        if code:
            raise ProduceError(f"Mesh worker exited with code {code}; see {run / 'worker.log'}")
        mesh = file_in_run(run, MESH_FILE)
        receipt["geometry"] = mesh_metadata(mesh)
        receipt["sha256"] = sha256(mesh)
        metrics = file_in_run(run, "worker.json")
        if metrics.is_file():
            receipt["worker_metrics"] = json.loads(metrics.read_bytes())
        if preview:
            try:
                receipt["preview_sha256"] = _preview(run, mesh)
            except (OSError, ProduceError, subprocess.SubprocessError) as exc:
                receipt["preview_error"] = str(exc)
        receipt.update(state="CANDIDATE", stage="ai_mesh")
    except (OSError, ProduceError, ValueError, subprocess.SubprocessError) as exc:
        receipt["error"] = str(exc)
        if isinstance(exc, gpu.GPUQueueTimeout):
            receipt["state"] = "QUEUED"
        raise
    finally:
        write_json(run / "receipt.json", receipt)
    return receipt


def _embedded_base_color(path, expected_size):
    document = scene_builder.validate_glb(path)
    images = set()
    for material in document.get("materials", []):
        texture = material.get("pbrMetallicRoughness", {}).get("baseColorTexture")
        if texture is not None:
            images.add(document["textures"][texture["index"]]["source"])
    if len(images) != 1:
        raise ProduceError("Finished GLB needs one shared base-color atlas")
    image = document["images"][images.pop()]
    if image.get("mimeType") != "image/png" or "bufferView" not in image:
        raise ProduceError("Finished GLB base color must be an embedded PNG")
    view = document["bufferViews"][image["bufferView"]]
    offset, length = view.get("byteOffset", 0), view["byteLength"]
    with path.open("rb") as handle:
        handle.seek(12)
        json_length = struct.unpack("<I", handle.read(4))[0]
        handle.seek(20 + json_length)
        binary_length, binary_type = struct.unpack("<I4s", handle.read(8))
        if (binary_type != b"BIN\0" or view["buffer"] != 0 or offset < 0 or length < 24
                or offset + length > binary_length or handle.tell() + binary_length > path.stat().st_size):
            raise ProduceError("Finished GLB base-color buffer is invalid")
        handle.seek(offset, os.SEEK_CUR)
        encoded = handle.read(length)
    if encoded[:8] != b"\x89PNG\r\n\x1a\n" or encoded[12:16] != b"IHDR":
        raise ProduceError("Finished GLB base color is not a PNG")
    width, height = struct.unpack(">II", encoded[16:24])
    if (width, height) != (expected_size, expected_size):
        raise ProduceError("Finished GLB atlas dimensions differ from the requested size")
    return {"width": width, "height": height, "sha256": hashlib.sha256(encoded).hexdigest()}


def _finish_parameters(mode, target_tris, texture_size, image, camera, voxel_size, quad_faces):
    if mode not in {"vertex", "projection"}:
        raise ProduceError("Use vertex colors or an explicit image projection")
    if not 4 <= target_tris <= 1_000_000 or not 128 <= texture_size <= 4096:
        raise ProduceError("Target must be 4-1000000 triangles and texture size 128-4096 pixels")
    if mode == "projection" and (image is None or camera is None):
        raise ProduceError("Image projection needs both a PNG and a camera JSON")
    if mode == "vertex" and (image is not None or camera is not None):
        raise ProduceError("Vertex-color baking does not use an image or camera")
    if voxel_size is not None and (not math.isfinite(voxel_size) or voxel_size <= 0):
        raise ProduceError("Voxel size must be positive and finite")
    if quad_faces is not None and not 4 <= quad_faces <= target_tris // 2:
        raise ProduceError("Quad remesh target must be at least 4 and fit the triangle budget")
    if voxel_size is not None and quad_faces is not None:
        raise ProduceError("Select at most one remesh method")


def finish(work_id, source_id, run_id, *, mode="vertex", target_tris=50000, texture_size=1024,
           image=None, camera=None, voxel_size=None, quad_faces=None):
    """Create a new candidate from a verified GLB using Blender on the CPU."""
    _finish_parameters(mode, target_tris, texture_size, image, camera, voxel_size, quad_faces)
    source_run, source = _read(work_id, source_id)
    source_mesh = _confirmed_asset(source_run, source)
    if source_mesh.suffix != ".glb":
        raise ProduceError("Mesh finish takes a GLB. Use mesh checkpoint for Blender asset stages")
    checksum = source["sha256"]
    if image is not None:
        image = image.resolve(strict=True)
        camera = camera.resolve(strict=True)
        if image.suffix.lower() != ".png" or not image.is_file() or not camera.is_file():
            raise ProduceError("Use a local PNG and camera JSON for projection")
    blender = work.configured_tools(["blender"])["blender"]
    worker = Path(__file__).with_name("mesh_finish_worker.py")
    run = asset_run(work_id, run_id)
    run.mkdir(parents=True)
    receipt = {
        "schema": SCHEMA, "purpose": "ASSET_3D", "work": work_id, "id": run_id,
        "state": "FAILED", "events": [], "generator": source["generator"], "source_id": source_id,
        "source": {"sha256": checksum, "receipt_sha256": sha256(file_in_run(source_run, "receipt.json"))},
        "finish": {"mode": mode, "target_tris": target_tris, "texture_size": texture_size,
                   "voxel_size": voxel_size, "quad_faces": quad_faces, "worker_sha256": sha256(worker)},
    }
    staged = run / "source.glb"
    try:
        shutil.copyfile(source_mesh, staged)
        if sha256(staged) != checksum:
            raise ProduceError("Source mesh changed while copying")
        args = ["--target-tris", str(target_tris), "--texture-size", str(texture_size), "--mode", mode]
        if image is not None:
            for source_file, name, option in (
                (image, "projection.png", "--image"), (camera, "camera.json", "--camera"),
            ):
                copied = run / name
                shutil.copyfile(source_file, copied)
                receipt["finish"][name] = {"path": str(source_file), "sha256": sha256(copied)}
                args.extend([option, str(copied)])
        if voxel_size is not None:
            args.extend(["--voxel-size", str(voxel_size)])
        if quad_faces is not None:
            args.extend(["--quad-faces", str(quad_faces)])
        metrics = run / "worker.json"
        output = run / MESH_FILE
        command = [blender, "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
                   "--python", str(worker), "--", str(staged), str(output), *args, "--metrics", str(metrics)]
        start = time.perf_counter()
        code = run_process(plugins.Plan(command, run), run)
        receipt["metrics"] = {"wall_s": time.perf_counter() - start}
        receipt["exit_code"] = code
        if code:
            raise ProduceError(f"Blender mesh finish exited with code {code}; see {run / 'worker.log'}")
        receipt["worker_metrics"] = json.loads(file_in_run(run, "worker.json").read_bytes())
        output = file_in_run(run, MESH_FILE)
        receipt["geometry"] = mesh_metadata(output)
        if receipt["geometry"]["faces"] > target_tris or not receipt["geometry"]["textures"]:
            raise ProduceError("Finished GLB exceeds the triangle target or has no embedded texture")
        receipt["sha256"] = sha256(output)
        receipt["texture"] = _embedded_base_color(output, texture_size)
        try:
            receipt["preview_sha256"] = _preview(run, output)
        except (OSError, ProduceError, subprocess.SubprocessError) as exc:
            receipt["preview_error"] = str(exc)
        receipt.update(state="CANDIDATE", stage="uv_pbr")
    except (OSError, ProduceError, ValueError, IndexError, KeyError, struct.error, subprocess.SubprocessError) as exc:
        receipt["error"] = str(exc)
        raise
    finally:
        write_json(run / "receipt.json", receipt)
    return receipt


def _asset_entry(mesh, checksum, generator, collection=None):
    return {"path": f"assets/ai3d/{checksum}{mesh.suffix}",
            "source": generator.get("model_repository", generator["name"]),
            "license": generator.get("license", "external-plugin"), "sha256": checksum,
            **({"collection": collection} if collection else {})}


def _publish_bytes(folder, mesh, entry):
    checksum = entry["sha256"]
    destination = work.external_path(folder, entry["path"])
    if not destination.is_file():
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as temporary:
            stage = Path(temporary.name)
        try:
            shutil.copyfile(mesh, stage)
            if sha256(stage) != checksum:
                raise ProduceError("Mesh output changed while copying")
            stage.replace(destination)
        finally:
            stage.unlink(missing_ok=True)
    if sha256(destination) != checksum:
        raise ProduceError("Pinned asset hash changed")


@director_providers.exclusive
def checkpoint(work_id, run_id, stage, *, source_id=None, source=None, collection=None,
               license_id=None, operation=None, rig_file=None):
    """Save authored geometry or perform a targeted supported Blender operation into a new candidate."""
    if stage not in STAGES or (source is None and source_id is None):
        raise ProduceError("A lifecycle stage and source asset are required")
    if operation not in {None, "rig", "weights"} or (operation is not None and operation != stage):
        raise ProduceError("Automatic operations are available only at their rig or weights stage")
    if (rig_file is not None) != (operation == "rig"):
        raise ProduceError("The rig operation needs a JSON bone map")
    parent, source_ref = None, {}
    if source_id is not None:
        parent_run, parent = _read(work_id, source_id)
        verified = _confirmed_asset(parent_run, parent)
        source_ref = {"id": source_id, "sha256": parent["sha256"], "version": asset_version(parent)}
        if source is None:
            source = verified
    if not isinstance(source, Path):
        raise ProduceError("Use a local asset path")
    source = source.resolve(strict=True)
    if source.suffix.lower() not in {".glb", ".blend"} or not source.is_file():
        raise ProduceError("A packed .blend or self-contained .glb asset is required")
    collection = collection or (parent or {}).get("collection") or ("Asset" if source.suffix.lower() == ".glb" else None)
    if not isinstance(collection, str) or not collection.strip() or len(collection.encode()) > 63:
        raise ProduceError("Specify the collection to stage from the Blender asset")
    if source_id is not None and source == verified and collection != (parent.get("collection") or collection):
        raise ProduceError("Use the source receipt's collection for that immutable asset")
    if source_id is not None and source == verified:
        generator = parent["generator"]
    else:
        if not isinstance(license_id, str) or not license_id.strip():
            raise ProduceError("Declare the third-party or project license for the input asset")
        generator = {"name": "blender-authored", "license": license_id.strip()}
    source_sha = sha256(source)
    if source_id is not None and source == verified and source_sha != parent["sha256"]:
        raise ProduceError("Mesh source changed after verifying the parent")
    run = asset_run(work_id, run_id)
    worker = Path(__file__).with_name("mesh_stage_worker.py")
    blender = work.configured_tools(["blender"])["blender"]
    run.mkdir(parents=True)
    receipt = {"schema": SCHEMA, "purpose": "ASSET_3D", "id": run_id, "work": work_id,
               "artifact": BLEND_FILE, "collection": collection, "stage": stage, "state": "FAILED",
               "generator": generator, "events": [], "source": {"path": str(source), "sha256": source_sha,
                                                                  **({"parent": source_ref} if parent else {})},
               "worker_sha256": sha256(worker)}
    if parent is not None:
        receipt["source_id"] = source_id
    try:
        with tempfile.TemporaryDirectory(dir=run) as temporary:
            staging = Path(temporary)
            input_path = staging / ("source" + source.suffix.lower())
            shutil.copyfile(source, input_path)
            if sha256(input_path) != source_sha:
                raise ProduceError("Mesh source changed while staging")
            output_path, metrics = staging / BLEND_FILE, staging / "worker.json"
            command = [blender, "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
                       "--python", str(worker), "--", str(input_path), collection, stage, str(output_path), str(metrics)]
            if operation:
                command.append(operation)
            if rig_file:
                rig_path = staging / "bones.json"
                rig_path.write_bytes(rig_file.read_bytes())
                receipt["bone_map_sha256"] = sha256(rig_path)
                command.append(str(rig_path))
            start = time.monotonic()
            receipt["exit_code"] = run_process(plugins.Plan(command, run), run)
            receipt["metrics"] = {"wall_s": time.monotonic() - start}
            if receipt["exit_code"]:
                raise ProduceError(f"Blender asset checkpoint failed; see {run / 'worker.log'}")
            receipt["worker_metrics"] = json.loads(metrics.read_bytes())
            receipt["sha256"] = sha256(output_path)
            output_path.replace(artifact(run, receipt))
        receipt["state"] = "CANDIDATE"
    except (OSError, ValueError, ProduceError, subprocess.SubprocessError) as exc:
        receipt["error"] = str(exc)
        raise
    finally:
        write_json(run / "receipt.json", receipt)
    return receipt


@director_providers.exclusive
def rollback(work_id, source_id, run_id):
    """Restore an earlier revision as a new candidate; adoption and acceptance still apply."""
    old_run, old = _read(work_id, source_id)
    old_path = _confirmed_asset(old_run, old)
    run = asset_run(work_id, run_id)
    run.mkdir(parents=True)
    receipt = {key: old[key] for key in ("schema", "purpose", "work", "generator", "sha256",
                                        "stage", "artifact", "collection", "geometry", "worker_metrics") if key in old}
    receipt.update(id=run_id, state="FAILED", events=[], source_id=source_id,
                   source={"action": "rollback", "sha256": old["sha256"], "version": asset_version(old)})
    try:
        path = artifact(run, receipt)
        shutil.copyfile(old_path, path)
        if sha256(path) != old["sha256"]:
            raise ProduceError("Historical asset changed during rollback")
        receipt["state"] = "CANDIDATE"
    except (OSError, ProduceError) as exc:
        receipt["error"] = str(exc)
        raise
    finally:
        write_json(run / "receipt.json", receipt)
    return receipt


def _pin(work_id, object_id, mesh, checksum, generator, collection=None):
    scene_plan._validate_shape(object_id, scene_plan._ID, "scene object ID")
    folder = work.manifest_path(work_id).parent
    path = work.external_path(folder, "scene-assets.json")
    entries = json.loads(path.read_bytes()) if path.exists() else {}
    if not isinstance(entries, dict):
        raise ProduceError("scene-assets.json must map object IDs to asset entries")
    entry = _asset_entry(mesh, checksum, generator, collection)
    if object_id in entries and entries[object_id] != entry:
        raise ProduceError("The scene object already has a pinned asset")
    _publish_bytes(folder, mesh, entry)
    return entry, path, {**entries, object_id: entry} if object_id not in entries else None


@director_providers.exclusive
def decide(work_id, run_id, action, actor, object_id=None):
    if not actor.strip() or action not in {"adopt", "accept"}:
        raise ProduceError("A valid mesh decision and actor are required")
    run, receipt = _read(work_id, run_id)
    mesh = _confirmed_asset(run, receipt)
    state = receipt["state"]
    if action == "adopt" and state not in {"CANDIDATE", "DIRECTOR_ADOPTED"}:
        raise ProduceError("Only a candidate can be adopted")
    if action == "accept" and state not in {"DIRECTOR_ADOPTED", "USER_ACCEPTED"}:
        raise ProduceError("Director adoption is required before acceptance")
    publish = None
    if object_id is not None:
        if action != "accept":
            raise ProduceError("Only an accepted mesh can be pinned")
        entry, path, publish = _pin(work_id, object_id, mesh, receipt["sha256"], receipt["generator"],
                                    receipt.get("collection"))
        receipt.setdefault("pinned", {})[object_id] = entry
    if action == "accept" and "stage" in receipt:
        version = _asset_entry(mesh, receipt["sha256"], receipt["generator"], receipt.get("collection"))
        if object_id is None:
            _publish_bytes(work.manifest_path(work_id).parent, mesh, version)
        receipt["asset"] = version
    next_state = {"adopt": "DIRECTOR_ADOPTED", "accept": "USER_ACCEPTED"}[action]
    if state != next_state:
        receipt["state"] = next_state
        receipt["events"].append({"action": action, "actor": actor, "time": time.time()})
    write_json(run / "receipt.json", receipt)
    if publish is not None:
        write_json(path, publish)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="clapperboard mesh", description="生成、整理與採納作品的 3D 素材",
        epilog="本機模型環境及基準見 knowledge/research/ai3d/README.md。",
    )
    commands = parser.add_subparsers(dest="action", required=True, metavar="COMMAND")
    commands.add_parser("list", help="列出作品的 3D 素材").add_argument("work")
    build = commands.add_parser("generate", help="從圖像生成 3D 候選")
    build.add_argument("work")
    build.add_argument("engine", help=f"生成器名稱（內建 {', '.join(ENGINES)} 或已安裝的 {plugins.MESH_GROUP} 插件）")
    build.add_argument("input", type=Path, help="來源圖像路徑")
    build.add_argument("--run", required=True)
    for option in ("python", "upstream", "weights", "dino-config"):
        build.add_argument("--" + option, type=Path)
    build.add_argument("--model-revision")
    build.add_argument("--preview", action="store_true")
    process = commands.add_parser("finish", help="整理網格與材質，產出新的候選")
    process.add_argument("work")
    process.add_argument("source")
    process.add_argument("--run", required=True)
    process.add_argument("--mode", choices=("vertex", "projection"), default="vertex")
    process.add_argument("--target-tris", type=int, default=50000)
    process.add_argument("--texture-size", type=int, default=1024)
    process.add_argument("--image", type=Path)
    process.add_argument("--camera", type=Path)
    remesh = process.add_mutually_exclusive_group()
    remesh.add_argument("--voxel-size", type=float)
    remesh.add_argument("--quad-faces", type=int)
    save = commands.add_parser("checkpoint", help="驗證並保存新的 Blender 素材階段")
    save.add_argument("work")
    save.add_argument("stage", choices=STAGES)
    save.add_argument("--run", required=True)
    save.add_argument("--source", help="來源素材收據 ID")
    save.add_argument("--input", type=Path, help="既有 .blend 或 .glb 檔案")
    save.add_argument("--collection", help="Blender 資產集合名稱")
    save.add_argument("--license", dest="license_id", help="本機來源素材的實際授權")
    save.add_argument("--operation", choices=("rig", "weights"))
    save.add_argument("--bones", type=Path, help="依資產座標指定骨架的 JSON")
    restore = commands.add_parser("rollback", help="將歷史資產復原為新的候選版本")
    restore.add_argument("work")
    restore.add_argument("source")
    restore.add_argument("--run", required=True)
    for action, description in (
        ("adopt", "記錄導演採納"),
        ("accept", "記錄使用者驗收並可指定要替換的物件"),
        ("cancel", "停止正在生成的候選"),
        ("status", "查看素材狀態與收據"),
    ):
        command = commands.add_parser(action, help=description, description=description)
        command.add_argument("work")
        command.add_argument("run")
        if action in {"adopt", "accept"}:
            command.add_argument("--actor", required=True)
        if action == "accept":
            command.add_argument("--object")
    args = parser.parse_args(argv)
    try:
        if args.action == "generate":
            result = generate(args.work, args.engine, args.input, args.run, python=args.python,
                              upstream=args.upstream, weights=args.weights, dino_config=args.dino_config,
                              preview=args.preview, model_revision=args.model_revision)
        elif args.action == "finish":
            result = finish(args.work, args.source, args.run, mode=args.mode, target_tris=args.target_tris,
                            texture_size=args.texture_size, image=args.image, camera=args.camera,
                            voxel_size=args.voxel_size, quad_faces=args.quad_faces)
        elif args.action == "checkpoint":
            result = checkpoint(args.work, args.run, args.stage, source_id=args.source, source=args.input,
                                collection=args.collection, license_id=args.license_id,
                                operation=args.operation, rig_file=args.bones)
        elif args.action == "rollback":
            result = rollback(args.work, args.source, args.run)
        elif args.action in {"adopt", "accept"}:
            result = decide(args.work, args.run, args.action, args.actor, getattr(args, "object", None))
        elif args.action == "cancel":
            result = cancel(args.work, args.run)
        elif args.action == "status":
            launch = file_in_run(asset_run(args.work, args.run), "launch.json")
            result = {"id": args.run, "state": "RUNNING"} if launch.is_file() and _same_process(
                json.loads(launch.read_bytes())) else _read(args.work, args.run)[1]
        else:
            result = assets(args.work)
    except (ProduceError, OSError, ValueError, IndexError, KeyError, struct.error, subprocess.SubprocessError) as exc:
        print(f"mesh: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0
