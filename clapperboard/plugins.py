"""Entry-point contracts for trusted, explicitly selected installed packages.

Entry points in clapperboard.renderers and clapperboard.mesh_generators use
plan(spec, run_dir, action, tools). The result is a command plan, validated by
plan() below. The director group instead uses plan(task, context, schema, options)
and returns a structured result. Installed modules declare API_VERSION = 1.

Set production.renderer in work.json to select a renderer entry point. Renderers
receive renderer-work inside the take. The pilot action writes pilot/*.png.
The render action writes zero-based frames/0000.png, review/film.jpg and
delivery/cover_<width>x<height>.jpg. External renderer delivery is silent.
Mesh generators receive input and output paths from the core in tools.
Plugins write their own artifacts. The core owns locks, lifecycle and receipts.
"""
from __future__ import annotations

import os
import subprocess
import sys
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

from clapperboard import headless
from clapperboard.headless import render_source_hash
from clapperboard.produce import ProduceError, sha256, write_json

GROUP = "clapperboard.renderers"
DIRECTOR_GROUP = "clapperboard.directors"
MESH_GROUP = "clapperboard.mesh_generators"
AUDIO_GROUP = "clapperboard.audio_generators"
BUILTIN = "blender"
STORYBOARD = "blender-storyboard"
API_VERSION = 1


def provider_entry(name: str, group: str, builtins, kind: str) -> metadata.EntryPoint | None:
    candidates = list(metadata.entry_points(group=group).select(name=name))
    builtin = name in builtins
    if len(candidates) + builtin > 1:
        raise ProduceError(f"Multiple {kind} entry points named {name!r}")
    if builtin:
        return None
    if not candidates:
        raise ProduceError(f"{kind.capitalize()} entry point not found: {name!r}")
    return candidates[0]


def entry_point(name: str) -> metadata.EntryPoint | None:
    return provider_entry(name, GROUP, (BUILTIN, STORYBOARD), "renderer")


def builtin_identity(path: Path, name: str = BUILTIN,
                     entry: str = "clapperboard.work:entry") -> dict:
    try:
        version = metadata.version("clapperboard")
    except metadata.PackageNotFoundError:
        version = None  # source checkout
    return {"group": GROUP, "name": name, "entry_point": entry,
            "dist_name": "clapperboard", "dist_version": version, "api_version": API_VERSION,
            "module_sha256": sha256(path)}


def load(ep: metadata.EntryPoint, *, kind: str = "renderer") -> tuple:
    try:
        planner = ep.load()
        module = sys.modules[ep.module]
        api = getattr(module, "API_VERSION", None)
        if type(api) is not int or api != API_VERSION or not callable(planner):
            raise ValueError(f"expected callable planner and API_VERSION = {API_VERSION}")
        if ep.dist is None or not ep.dist.name or not ep.dist.version:
            raise ValueError("missing distribution name or version")
        identity = {
            "group": ep.group, "name": ep.name, "entry_point": ep.value,
            "dist_name": ep.dist.name, "dist_version": ep.dist.version, "api_version": api,
            "module_sha256": sha256(Path(module.__file__)),
        }
    except Exception as exc:
        raise ProduceError(f"Cannot load {kind} {ep.name!r}: {exc}") from exc
    return planner, identity


@dataclass
class Plan:
    cmd: list[str]
    cwd: Path
    env: dict[str, str] | None = None
    progress_spec: dict | None = None


def plan(planner, spec: dict, run_dir: Path, action: str, tools: dict) -> Plan:
    """Progress may label log lines; completion and output paths are set by the core."""
    try:
        result = planner(deepcopy(spec), run_dir, action, deepcopy(tools))
        if not isinstance(result, dict) or set(result) != {"cmd", "cwd", "env", "progress_spec"}:
            raise ValueError("expected cmd, cwd, env and progress_spec")
        cmd, cwd, env, progress = (result[key] for key in ("cmd", "cwd", "env", "progress_spec"))
        if (not isinstance(cmd, list) or not cmd or not cmd[0]
                or any(not isinstance(arg, str) or "\0" in arg for arg in cmd)):
            raise ValueError("cmd must be a nonempty argv list of strings")
        if not isinstance(cwd, Path) or not cwd.is_absolute() or not cwd.is_dir():
            raise ValueError("cwd must be an existing absolute Path")
        if not isinstance(env, dict) or any(
            not isinstance(key, str) or not key or "=" in key or "\0" in key
            or not isinstance(value, str) or "\0" in value for key, value in env.items()
        ):
            raise ValueError("env must map environment names to strings")
        if progress is not None and (
            not isinstance(progress, dict) or set(progress) != {"stage_prefix"}
            or not isinstance(progress["stage_prefix"], str) or not progress["stage_prefix"]
            or any(c in progress["stage_prefix"] for c in "\r\n\0")
        ):
            raise ValueError("progress_spec must be None or contain a stage_prefix string")
        return Plan(list(cmd), cwd.resolve(), os.environ | env, progress)
    except Exception as exc:
        raise ProduceError(f"Invalid renderer {action} plan: {exc}") from exc


def supervise(result: str, cwd: str, *cmd: str, gpu=None, timeout=900) -> None:
    """Run a detached render and record its exit and resource measurements."""
    from clapperboard.gpu import gpu_lease, GPUQueueTimeout

    def queued(reason):
        write_json(Path(result), {"state": "QUEUED", "resources": reason})

    import time

    metrics = {}
    started = time.monotonic()
    try:
        if gpu is None:
            gpu = headless.is_blender(cmd[0])
        guard = gpu_lease("blender", timeout=timeout, metrics=metrics, on_wait=queued) if gpu else nullcontext()
        with guard as lease:
            if lease:
                write_json(Path(result), {"state": "RUNNING", "resources": lease.metrics})
            options = dict(cwd=cwd, stdout=sys.stdout, stderr=sys.stderr, **(
                headless.blender_options() if gpu else headless.options()))
            command = headless.command(cmd)
            code = lease.popen(command, **options).wait() if lease else subprocess.run(command, **options).returncode
        record = {"exit_code": code}
    except (OSError, ProduceError) as exc:
        print(exc, file=sys.stderr)
        record = {"error": str(exc)}
        if isinstance(exc, GPUQueueTimeout):
            record["state"] = "QUEUED"
    metrics.setdefault("gpu_seconds", 0 if not gpu else None)
    metrics.setdefault("peak_vram_mib", 0 if not gpu else None)
    metrics.update(elapsed_seconds=round(time.monotonic() - started, 3), tokens=0, retries=0)
    record["resources"] = metrics
    write_json(Path(result), record)
