"""Resolve and apply Blender storyboard render quality before hashing the take."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

if __package__:
    from clapperboard import headless

DEFAULT = {"samples": 32, "denoise": True, "device": "AUTO"}
DEVICES = ("AUTO", "CPU", "OPTIX", "CUDA")


def settings(value):
    if (not isinstance(value, dict) or value.keys() - DEFAULT.keys()
            or ("samples" in value and (type(value["samples"]) is not int or not 1 <= value["samples"] <= 4096))
            or ("denoise" in value and type(value["denoise"]) is not bool)
            or ("device" in value and value["device"] not in DEVICES)):
        raise ValueError("render_quality: expected samples 1-4096, boolean denoise and device AUTO/CPU/OPTIX/CUDA")
    return value


def enable_device(bpy, backend, *, rtx_only=False):
    preferences = bpy.context.preferences.addons["cycles"].preferences
    preferences.compute_device_type = backend
    devices = preferences.get_devices_for_type(backend)
    candidates = [device for device in devices if device.type == backend
                  and (not rtx_only or "RTX" in device.name.upper())]
    for device in devices:
        device.use = device in candidates
    return bool(candidates)


def _cache_path(blender, identity, requested):
    from clapperboard import gpu, mesh
    from clapperboard.integrity import digest, sha256
    # Custom Blender distributions can report a version without a source revision.
    if not isinstance(identity, str) or not re.fullmatch(r"[0-9a-fA-F]{7,64}", identity) or not identity.strip("0"):
        return None
    fingerprint = gpu.device_fingerprint()
    if fingerprint is None:
        return None
    executable = os.path.normcase(str(Path(shutil.which(blender) or blender).resolve()))
    key = digest({"implementation": sha256(Path(__file__)), "engine": [executable, identity],
                  "requested": requested, "fingerprint": fingerprint})
    return mesh.shared_root() / "runs" / "cycles-probe-cache" / (key + ".json")


def _cached_device(path, candidates):
    if path is not None:
        try:
            record = json.loads(path.read_bytes())
            if record["key"] == path.stem and record["effective_device"] in (*candidates, "CPU"):
                return record["effective_device"]
        except (OSError, ValueError, TypeError, KeyError):
            pass
    return None


def probe(blender, identity, requested):
    if requested == "CPU":
        return "CPU"
    from clapperboard.gpu_process import guarded_process
    from clapperboard.produce import write_json

    candidates = ("OPTIX", "CUDA") if requested == "AUTO" else (requested,)
    cached = _cached_device(_cache_path(blender, identity, requested), candidates)
    if cached is not None:
        return cached
    with guarded_process(engine="blender") as lease:
        # Another process may have completed the probe while this one waited.
        path = _cache_path(blender, identity, requested)
        cached = _cached_device(path, candidates)
        if cached is not None:
            return cached
        effective = "CPU"
        conclusive = True
        for backend in candidates:
            try:
                with lease.popen(
                    [blender, "-b", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
                     "--python", str(Path(__file__).resolve()), "--", backend, requested],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                    **headless.blender_options(),
                ) as process:
                    output, _ = process.communicate(timeout=45)
            except (OSError, subprocess.TimeoutExpired):
                conclusive = False
                continue
            markers = output.splitlines()
            if process.returncode == 0 and "CLAPPERBOARD_GPU_OK" in markers:
                effective = backend
                break
            if process.returncode != 0 or "CLAPPERBOARD_GPU_UNAVAILABLE" not in markers:
                conclusive = False
        if conclusive and path is not None:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                write_json(path, {"key": path.stem, "effective_device": effective})
            except OSError:
                pass  # A read-only cache still allows the measured result.
        return effective


def resolve(blender, identity, authored, engine):
    result = DEFAULT | settings(authored)
    if engine == "BLENDER_EEVEE":
        return {**result, "effective_device": "EEVEE", "denoiser": None}
    return {**result, "effective_device": probe(blender, identity, result["device"]),
            "denoiser": "OPENIMAGEDENOISE" if result["denoise"] else None}


def apply(bpy, scene, quality):
    if scene.render.engine == "BLENDER_EEVEE":
        scene.eevee.taa_render_samples = quality["samples"]
    elif scene.render.engine == "CYCLES":
        cycles = scene.cycles
        backend = quality["effective_device"]
        if backend != "CPU" and not enable_device(bpy, backend, rtx_only=quality["device"] == "AUTO"):
            raise RuntimeError(f"Pinned Blender device {backend} is unavailable")
        cycles.device = "CPU" if backend == "CPU" else "GPU"
        cycles.samples = quality["samples"]
        cycles.use_denoising = quality["denoise"]
        if quality["denoise"]:
            cycles.denoiser = "OPENIMAGEDENOISE"


def check_device(backend, requested):
    import bpy

    if not enable_device(bpy, backend, rtx_only=requested == "AUTO"):
        print("CLAPPERBOARD_GPU_UNAVAILABLE", flush=True)
        return
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device, scene.cycles.samples = "GPU", 1
    scene.cycles.use_denoising = False
    scene.render.resolution_x = scene.render.resolution_y = 16
    if bpy.ops.render.render() == {"FINISHED"}:
        print("CLAPPERBOARD_GPU_OK", flush=True)


if __name__ == "__main__":
    check_device(*sys.argv[sys.argv.index("--") + 1:])
