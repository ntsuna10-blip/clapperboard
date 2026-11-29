"""Verify the local files named by an operator's sealed Comfy execution package."""
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
from stat import S_ISDIR, S_ISREG

from episode_library import plain_entry


# ComfyUI v0.45.0 folder_paths.supported_pt_extensions plus model configs.
WEIGHTS = {".safetensors", ".ckpt", ".pt", ".pt2", ".pth", ".bin", ".pkl", ".sft", ".gguf", ".yaml", ".yml"}
MAX_MANIFEST_BYTES = 1024 * 1024
NIGHT_HASH_LIMIT = 8 * 1024 * 1024


def file_path(root, name):
    candidate = PurePosixPath(name)
    if (candidate.is_absolute() or candidate.as_posix() != name or not candidate.parts
            or any(part in {".", ".."} or not re.fullmatch(r"[A-Za-z0-9_ .()-]+", part)
                   or part.endswith((".", " ")) for part in candidate.parts)):
        raise ValueError("Invalid execution package path")
    current = root
    for part in candidate.parts[:-1]:
        current = current / part
        if plain_entry(current, S_ISDIR) is None:
            raise ValueError("Unsafe execution package directory")
    path = current / candidate.parts[-1]
    if plain_entry(path, S_ISREG) is None:
        raise ValueError("Unsafe execution package file")
    return path


def document(root, name, digest):
    with file_path(root, name).open("rb") as stream:
        body = stream.read(MAX_MANIFEST_BYTES + 1)
    if not body or len(body) > MAX_MANIFEST_BYTES or sha256(body).hexdigest() != digest:
        raise ValueError("Execution package document changed")
    return body


def verify_identity(root, approval, weight_names, *, quiet):
    if root is None:
        raise ValueError("Execution package required")
    root = Path(root).absolute()
    if any(plain_entry(parent, S_ISDIR) is None for parent in (root, *root.parents)):
        raise ValueError("Unsafe execution package root")
    context = approval.reuse_context
    document(root, "story.json", context.story_revision_sha256)
    models = json.loads(document(root, "models.json", context.model_manifest_sha256))
    runtime = json.loads(document(root, "runtime.json", context.runtime_manifest_sha256))
    if (set(models) != {"files"} or set(runtime) != {"comfyui_version", "files"}
            or runtime["comfyui_version"] != approval.comfyui_version
            or approval.comfyui_version != "0.45.0"
            or not isinstance(models["files"], dict) or not isinstance(runtime["files"], dict)
            or not {"main.py", "nodes.py"} <= runtime["files"].keys()):
        raise ValueError("Invalid execution package manifest")
    model_paths = models["files"]
    runtime_paths = runtime["files"]
    if (not weight_names or {Path(p).name for p in model_paths} != set(weight_names)
            or len(model_paths) != len(weight_names) or model_paths.keys() & runtime_paths.keys()
            or len(model_paths) + len(runtime_paths) > 3000):
        raise ValueError("Execution package does not cover selected weight names")
    verified = []
    for name, digest in {**model_paths, **runtime_paths}.items():
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Invalid execution package digest")
        path = file_path(root, name)
        verified.append((path, digest, path.stat().st_size))
    large = sum(size for _, _, size in verified) > NIGHT_HASH_LIMIT
    for path, expected, size in verified:
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            if before.st_size != size:
                raise ValueError("Execution package file changed")
            observed = sha256()
            remaining = size
            while remaining:
                if large and quiet():
                    raise ValueError("Execution package verification exceeds quiet-hours limit")
                chunk = stream.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise ValueError("Execution package file changed")
                observed.update(chunk)
                remaining -= len(chunk)
            after = os.fstat(stream.fileno())
            if (observed.hexdigest() != expected or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns or not os.path.samestat(after, path.stat())):
                raise ValueError("Execution package file changed")
