"""Run the staged Strata Terminal server in the existing GPU lease."""
from contextlib import contextmanager
from functools import lru_cache
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import socket
import subprocess
import time
from urllib.request import build_opener, ProxyHandler, Request

from clapperboard import ai_review, basalt_integrity, gpu, gpu_process, headless, tool_paths
from clapperboard.produce import ProduceError, sha256, write_json

NAME = "local-qwen4-strata"
BASALT = "local-qwen4-basalt"
VERSION = "0.2.28"
MODEL = "qwen4-35b-a3b-ud-q4_k_xl"
PREFILL = 4096


def selected_provider(*, tools=None):
    provider = tool_paths.settings(tools).get("local_qwen4_provider", BASALT)
    if provider not in (BASALT, NAME):
        raise ProduceError("local_qwen4_provider must select local-qwen4-basalt or local-qwen4-strata")
    return provider


def production_config(config):
    """Apply the production profile to the verified Terminal configuration."""
    profile = json.loads(config.read_bytes())
    for key in ("args", "user_args", "args_written"):
        args = profile[key]
        args[args.index("--prefill") + 1] = str(PREFILL)
    profile.update(drafting="mtp", thinking="off", effort="off", reasoning_effort="off")
    return profile


@lru_cache(maxsize=1)
def installation_root():
    from clapperboard.mesh import shared_root

    return shared_root()


def runtime_root():
    root = installation_root()
    configured = tool_paths.settings().get("strata_runtime", f"runtime/strata-{VERSION}")
    if not isinstance(configured, str) or not configured.strip():
        raise ProduceError("strata_runtime must be a local runtime directory")
    return (root / configured).resolve()


def staged_paths(root):
    terminal = root / "terminal/0.1.75.2"
    return (terminal / "python/python.exe", terminal / "serve/server.py",
            root / "install/strata-qwen4-35b-a3b-ud-q4_k_xl.json",
            root / "schema-dependencies/pins.json")


def missing_paths():
    root = runtime_root()
    return [str(path) for path in (*staged_paths(root), root / "install/integrity.json")
            if not path.is_file()]


def weight_pin():
    path = runtime_root() / "install/integrity.json"
    if not path.is_file():
        raise ProduceError("Strata preflight blocked: staged integrity receipt is missing")
    return sha256(path)


def preflight(root, config):
    pin_path = root / "install/integrity.json"
    pins = json.loads(pin_path.read_bytes())
    if (pins.get("schema") != "clapperboard-strata-stage-integrity/1"
            or pins.get("work_config_sha256") != sha256(config)):
        raise ProduceError("Strata preflight blocked: staged run config SHA-256 mismatch")
    model_root = tool_paths.models_root() / "Qwen/Qwen4-35B-A3B-Strata"
    model_pins = pins.get("models")
    if not isinstance(model_pins, dict) or not model_pins:
        raise ProduceError("Strata preflight blocked: staged model pins are missing")
    cache = root / "verification"
    cache.mkdir(exist_ok=True)
    observed = {}
    for name, expected in model_pins.items():
        path = (model_root / name).resolve()
        if not path.is_relative_to(model_root.resolve()) or not re.fullmatch(r"[a-f0-9]{64}", expected):
            raise ProduceError("Strata preflight blocked: invalid staged model pin")
        result = basalt_integrity.verify(path, expected, cache)
        if result["blocker"] or result["sha256"] != expected:
            raise ProduceError(f"Strata preflight blocked: {result['blocker'] or 'MODEL_SHA256_MISMATCH'}: {path.name}")
        observed[name] = result
    return observed


@contextmanager
def server(directory, provenance, *, gpu_wait_seconds=gpu.PATIENT, port=0, engine="strata"):
    root = runtime_root()
    python, entry, config, schema_pin = staged_paths(root)
    terminal = entry.parent.parent
    schema_libraries = schema_pin.parent
    if not all(path.is_file() for path in (python, entry, config, schema_pin)):
        raise ProduceError("Strata preflight blocked: staged Terminal, run config, or JSON Schema validator missing")
    engine_manifest = root / "components/shapes/q4_lite/engine/0.1.75.1-windows-x86_64-cuda-cuda13/engine-component.json"
    if not engine_manifest.is_file() or sha256(engine_manifest) != (
        "88c1672f600cb39c937aad4e8f1650341429a460cfb89294616ceb8b5e03a68b"
    ):
        raise ProduceError("Strata preflight blocked: signed engine manifest SHA-256 mismatch")
    verification = preflight(root, config)
    provenance["weight_verification"] = verification
    provenance["weight_sha256"] = weight_pin()
    token = token_hex(24)
    env = dict(os.environ, STRATA_COMPONENTS_DIR=str(root / "components"),
               STRATA_DATA_DIR=str(root), STRATA_INSTALL_DIR=str(config.parent),
               STRATA_PROFILE_DIR=str(root / "profiles"), STRATA_RUNTIME_DIR=str(root / "state"),
               STRATA_SETTINGS_FILE=str(root / "settings.json"), STRATA_API_KEY=token,
               STRATA_NO_ACQUIRE="1", PYTHONNOUSERSITE="1", PYTHONPATH=str(schema_libraries))
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / "strata.log"
    profile = directory / "strata-config.json"
    write_json(profile, production_config(config))
    started = time.monotonic()
    resources = provenance.setdefault("resources", {})
    with gpu_process.guarded_process(engine=engine, timeout=gpu_wait_seconds, metrics=resources) as lease:
        if not all(basalt_integrity.identity_matches(row["identity"]) for row in verification.values()):
            raise ProduceError("Strata preflight blocked: MODEL_CHANGED_DURING_VERIFICATION")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        provenance.update(endpoint=ai_review.validate_endpoint(base), runtime=str(root),
                          run_config_sha256=sha256(profile), staged_config_sha256=sha256(config),
                          gpu_wait_seconds=lease.metrics["wait_s"],
                          guard_pid=lease.metrics["guard_pid"])
        request = Request(base + "/health", headers={"Authorization": f"Bearer {token}"})
        opener = build_opener(ProxyHandler({}), ai_review._NoRedirect())
        command = [str(python), str(entry), "--engine", "strata", "--config", str(profile),
                   "--host", "127.0.0.1", "--port", str(port)]
        with log_path.open("ab") as log:
            child = lease.popen(headless.command(command), cwd=terminal, env=env, stdout=log,
                                stderr=subprocess.STDOUT, **headless.options())
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline and child.poll() is None:
                try:
                    with opener.open(request, timeout=2) as response:
                        health = json.load(response)
                except (OSError, HTTPException, ValueError):
                    time.sleep(0.5)
                    continue
                if health.get("loaded"):
                    if (health.get("service"), health.get("model"), health.get("images"), health.get("api_key")) != (
                        "strata", MODEL, True, True
                    ):
                        raise ProduceError("Strata did not start the expected authenticated vision model")
                    provenance.update(max_context=health["max_context"], vision_enabled=True, kv="int8",
                                      server_pid=child.pid)
                    break
                time.sleep(0.5)
            else:
                raise ProduceError(f"Strata startup failed. See {log_path}")
            with ai_review.managed_endpoint(provenance["endpoint"]):
                yield token

    resources["wall_seconds"] = round(time.monotonic() - started, 3)
