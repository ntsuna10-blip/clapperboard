"""Minimal versioned plugin registry for 拍板 (manifest, lifecycle, discovery).

Design rules (2026-11-29 EXTENSIBLE PLUGIN ARCHITECTURE):
- A plugin is a data directory with a manifest; no plugin code runs in the core.
- The registry only owns <data>/plugins/<id>/versions/<version>/ plus state.json.
- Core source never changes to add a data plugin; the catalog merges enabled plugins.
- Manifests are validated before install; archives are extracted with path traversal checks.
- Compatibility is one deterministic resolver: manifests may declare requires_core,
  contracts, platform and conflicts, and deploy() refuses with concrete reasons.
- Zero-touch deployment plans dependencies offline (production/plugin_deps.py), validates
  the plan before any write, caches pinned artifacts, and only then installs the root
  plugin; update_plugin stages the new version and rolls back on any late failure.
- install/deploy/update/remove are serialised by <data>/plugins/.install.lock (O_CREAT|O_EXCL,
  owner PID + timestamp, bounded wait, stale reclaim). Every transaction stages into its own
  .stage-<uuid> directory and state.json is written under the same lock, so a version
  directory never appears half-copied and concurrent transactions never delete each other's
  staging.
- User control is additive and never silently overridden: every plugin runs in auto, hybrid
  or manual mode, individual settings keys can be locked, and stored settings can be
  snapshotted and restored without touching the version, priority, mode or locks.
- L0/L1 content packs are read-only data. A skill-pack/workflow-template/model-pack/ui-pack
  may declare JSON assets in an optional manifest `data` block; resolve_content()/load_pack()
  enforce kind, licence, installed version, file digest and role schema without importing or
  executing plugin code, and consumers read structured content by role (never a raw document).
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import functools
import hashlib
import json
import math
import os
import platform
from pathlib import Path
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from production import plugin_resources

SCHEMA = "ls5-plugin/1"
STATE_SCHEMA = "ls5-plugin-state/1"
PLUGIN_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
KINDS = ("workflow-template", "model-pack", "capability-adapter", "ui-pack", "skill-pack")
PERMISSIONS = ("fs", "net", "exec")
CORE_VERSION = "2.0.0"
CONTRACTS = {"plugin_api": "1.0.0", "capability": "1.0.0", "data": "1.0.0"}
PLATFORM_OS = ("windows", "linux", "darwin")
PLATFORM_ARCH = ("x86_64", "arm64")
MAX_SETTINGS_SNAPSHOTS = 5
# Bounded plugin-archive extraction (store-style caps, not a disk-space budget):
# a small upload may not expand into an unbounded number of files or bytes, and a
# member that lies about its size is still stopped by the copy-time counters.
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 48 * 1024 * 1024
MAX_ARCHIVE_FILE_BYTES = 512 * 1024
MAX_ARCHIVE_ENTRIES = 256
MAX_ARCHIVE_COMPRESSION_RATIO = 200
_ARCHIVE_COPY_CHUNK = 64 * 1024
# L0/L1 declarative content pack contract (read-only data, no plugin code). The existing
# kinds plus permissions.exec=false / no entry express "data-only"; no new kind or level is
# added. Content is resolved by a role the core consumer declares, never by raw documents.
DATA_KINDS = ("skill-pack", "workflow-template", "model-pack", "ui-pack")
CONTENT_SCHEMA = "ls5-content-pack/1"
CONTENT_ROLE_ID = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
CONTENT_SELECTOR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CONTENT_MEDIA_TYPES = ("application/json",)
MAX_CONTENT_ASSET_BYTES = 256 * 1024
CONTENT_DATA_KEYS = frozenset({"assets"})
CONTENT_ASSET_KEYS = frozenset({"path", "role", "media_type", "schema", "sha256", "selector"})
#: Role id -> the capability that supplies it and the schema its payload must satisfy.
CONTENT_ROLES: dict[str, dict[str, str]] = {
    "style_profile": {"capability": "content.style-profiles",
                      "schema": "ls5-style-profile/1"},
}
#: Role id -> the pack setting that selects an asset (declarative packs, no data block).
CONTENT_ROLE_SETTINGS: dict[str, str] = {"style_profile": "style"}
#: Role id -> the shipped pack path layout, used only when a pack declares no data block
#: (content.ls5-core 1.0.0 ships style/<style-id>.json with the selector in settings.style).
CONTENT_ROLE_PATHS: dict[str, tuple[str, ...]] = {
    "style_profile": ("style/{selector}.json", "styles/{selector}.json"),
}
# Declarative media output contract (optional manifest `output`, additive to ls5-plugin/1).
# The generic JSON-Schema subset already validates shape; these field names also carry
# generated-media meaning that production/output_sanity.py enforces: a declared rate,
# channel count or container must agree with the generated file, not only with the adapter
# reply. Declaring nothing keeps the pre-contract behaviour exactly as it was.
OUTPUT_MEDIA_FIELDS: dict[str, str] = {
    "sample_rate": "integer", "rate": "integer", "channels": "integer",
    "samples": "integer", "format": "string", "wav": "string", "sha256": "string",
}
OUTPUT_RATE_RANGE = (1000, 1_000_000)
OUTPUT_CHANNELS_RANGE = (1, 64)


class PluginError(ValueError):
    """Manifest or lifecycle rejection."""


class ContentPackError(PluginError):
    """An eligible content pack exists but its asset/digest/schema/licence/version is unusable.

    Absence of content is not an error (a consumer no-ops); this exception is the
    fail-closed path for a pack that would otherwise be read.
    """


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def current_platform() -> dict[str, Any]:
    """Probe the host platform in the vocabulary used by manifest.platform."""
    system = sys.platform
    if system == "win32":
        os_name = "windows"
    elif system == "darwin":
        os_name = "darwin"
    elif system.startswith("linux"):
        os_name = "linux"
    else:
        os_name = system
    machine = platform.machine().strip().lower()
    if machine in {"amd64", "x86_64", "x64"}:
        arch = "x86_64"
    elif machine in {"arm64", "aarch64"}:
        arch = "arm64"
    else:
        arch = machine or None
    return {"os": os_name, "arch": arch}


def _parse_specifier(value: Any) -> SpecifierSet | None:
    if not isinstance(value, str):
        return None
    try:
        return SpecifierSet(value)
    except InvalidSpecifier:
        # A bare version is a common manifest shorthand for an exact pin.
        try:
            Version(value)
        except InvalidVersion:
            return None
        return SpecifierSet(f"=={value}")


def _satisfies(version: Any, specifier: SpecifierSet) -> bool:
    try:
        return specifier.contains(Version(str(version)))
    except InvalidVersion:
        return False


def plugins_root(data_dir: Path) -> Path:
    return Path(data_dir) / "plugins"


def _state_path(data_dir: Path) -> Path:
    return plugins_root(data_dir) / "state.json"


def _load_state(data_dir: Path) -> dict[str, Any]:
    path = _state_path(data_dir)
    if not path.is_file():
        return {"schema": STATE_SCHEMA, "revision": 0, "plugins": {}}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PluginError(f"plugin state unreadable: {type(exc).__name__}") from exc
    if state.get("schema") != STATE_SCHEMA:
        raise PluginError("plugin state schema mismatch")
    state.setdefault("plugins", {})
    return state


INSTALL_LOCK_NAME = ".install.lock"
INSTALL_LOCK_TIMEOUT = 30.0
INSTALL_LOCK_STALE_SECONDS = 600.0
INSTALL_LOCK_RELEASE_RETRY_SECONDS = 5.0
_LOCK_HELD = threading.local()


def _pid_alive(pid: Any) -> bool:
    """Best-effort liveness probe for the process that wrote an install lock.

    Windows must use OpenProcess: os.kill(pid, 0) maps to signal.CTRL_C_EVENT there and
    would send Ctrl+C to the console of a live process instead of probing it.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong(0)
                if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == 259  # STILL_ACTIVE
                return True
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _lock_path(data_dir: Path) -> Path:
    return plugins_root(data_dir) / INSTALL_LOCK_NAME


def _lock_owner_is_stale(path: Path) -> bool:
    """A lock is stale when its PID is gone or it is older than the stale window."""
    try:
        stat = path.stat()
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        owner = json.loads(raw)
    except ValueError:
        owner = None
    if isinstance(owner, dict):
        created = owner.get("created_at")
        if isinstance(created, (int, float)) and time.time() - float(created) > INSTALL_LOCK_STALE_SECONDS:
            return True
        return not _pid_alive(owner.get("pid"))
    return time.time() - stat.st_mtime > INSTALL_LOCK_STALE_SECONDS


def _break_stale_lock(path: Path) -> bool:
    """Remove a stale lock file; only the caller that still sees the same bytes deletes it."""
    try:
        observed = path.read_bytes()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not _lock_owner_is_stale(path):
        return False
    try:
        if path.read_bytes() != observed:
            return False
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def _acquire_install_lock(path: Path, timeout: float) -> str:
    """Create <data>/plugins/.install.lock exclusively, breaking a proven stale owner."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        token = f"{os.getpid()}-{uuid.uuid4().hex}"
        payload = json.dumps({"pid": os.getpid(), "token": token,
                              "created_at": time.time()}, sort_keys=True)
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if _break_stale_lock(path):
                continue
            if time.monotonic() >= deadline:
                raise PluginError(f"plugin install lock is busy: {path}")
            time.sleep(0.05)
            continue
        # The exclusive create already proved ownership: never re-read the file to confirm,
        # because a transient Windows read error (antivirus, sharing) would otherwise turn
        # the winner into a waiter on its own lock file.
        try:
            try:
                body = payload.encode("utf-8")
                while body:
                    body = body[os.write(handle, body):]
            finally:
                os.close(handle)
        except OSError:
            try:
                path.unlink()
            except OSError:
                pass
            raise
        return token


def _release_install_lock(path: Path, token: str) -> None:
    """Delete the lock file we own; retry transient Windows sharing violations.

    A waiter may hold the lock file open for a few microseconds while reading its owner, and
    Windows refuses the delete then. Retrying briefly guarantees a successful transaction
    never leaves a live-PID lock file behind for the next 30 s waiter.
    """
    deadline = time.monotonic() + INSTALL_LOCK_RELEASE_RETRY_SECONDS
    while True:
        try:
            owner = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            owner = None
        if isinstance(owner, dict) and owner.get("token") != token:
            return
        try:
            path.unlink()
            return
        except FileNotFoundError:
            return
        except OSError:
            if time.monotonic() >= deadline:
                return
            time.sleep(0.02)


@contextmanager
def _install_lock(data_dir: Path, *, timeout: float = INSTALL_LOCK_TIMEOUT):
    """Serialise plugin install/deploy/update/remove and every state.json writer.

    The lock is reentrant per thread, so a transaction (deploy, update_plugin) can call the
    smaller staged steps without deadlocking while other threads and processes wait. The
    lock file records the owner PID and creation time; a lock whose owner is gone or that is
    older than INSTALL_LOCK_STALE_SECONDS is reclaimed instead of blocking forever.
    """
    path = _lock_path(Path(data_dir))
    # A filesystem-resolved key is unstable on Windows (Path.resolve() may return the
    # extended \\?\\ form only once the lock file exists), which would break reentrancy.
    key = os.path.normcase(os.path.abspath(os.fspath(path)))
    owners = getattr(_LOCK_HELD, "owners", None)
    if owners is None:
        owners = _LOCK_HELD.owners = {}
    if key in owners:
        owners[key] += 1
        try:
            yield
        finally:
            owners[key] -= 1
            if owners[key] <= 0:
                owners.pop(key, None)
        return
    token = _acquire_install_lock(path, timeout)
    owners[key] = 1
    try:
        yield
    finally:
        owners.pop(key, None)
        _release_install_lock(path, token)


def _locked_mutation(function):
    """Hold the install lock across one complete state read-modify-write transaction."""
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        data_dir = args[0] if args else kwargs.get("data_dir")
        with _install_lock(Path(data_dir)):
            return function(*args, **kwargs)
    return wrapper


def _save_state(data_dir: Path, state: dict[str, Any]) -> None:
    with _install_lock(data_dir):
        root = plugins_root(data_dir)
        root.mkdir(parents=True, exist_ok=True)
        state["revision"] = int(state.get("revision", 0)) + 1
        state["updated_at"] = _now()
        temporary = _state_path(data_dir).with_suffix(".json.tmp")
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                             encoding="utf-8", newline="\n")
        os.replace(temporary, _state_path(data_dir))


@_locked_mutation
def record_outcome(data_dir: Path, plugin_id: str, outcome: dict[str, Any]) -> None:
    """Store the last completed invocation outcome on the installed plugin.

    P3 keeps this additive on purpose: the outcome dict may carry an effect-shaped field
    (for example loaded/settings_sha256) without a state schema bump, and the run receipt's
    ls5-plugin-effectiveness-v1 ledger remains the effect authority. No table or column is
    added here.
    """
    state = _load_state(data_dir)
    record = state["plugins"].get(plugin_id)
    if record:
        record["last_outcome"] = outcome
        _save_state(data_dir, state)


def installed_versions(data_dir: Path) -> dict[str, str]:
    """Map every installed plugin id to its current version (compatibility input)."""
    state = _load_state(data_dir)
    versions: dict[str, str] = {}
    for plugin_id, record in state["plugins"].items():
        current = record.get("current")
        if isinstance(current, str) and current:
            versions[plugin_id] = current
    return versions


def installed_manifest(data_dir: Path, plugin_id: str) -> dict[str, Any]:
    """Read one installed plugin's validated manifest; plugin code never runs.

    This is the supported way for the execution path to learn declared policies that
    are not part of the selection row shape (for example dispatch's idempotent retry
    contract). An unknown plugin raises PluginError like every other registry read.
    """
    record = _load_state(data_dir)["plugins"].get(plugin_id)
    if not record:
        raise PluginError(f"plugin not installed: {plugin_id}")
    manifest = record.get("manifest")
    return dict(manifest) if isinstance(manifest, dict) else {}


def _validate_output_schema(schema: Any, *, root: bool = False) -> None:
    types = {"object", "array", "string", "number", "integer", "boolean", "null"}
    if not isinstance(schema, dict) or set(schema) - {"type", "required", "properties", "items", "enum"}:
        raise PluginError("invalid output schema")
    kind = schema.get("type")
    if not isinstance(kind, str) or kind not in types or (root and kind != "object"):
        raise PluginError("invalid output schema type")
    if "required" in schema:
        required = schema["required"]
        if kind != "object" or not isinstance(required, list) or not all(isinstance(x, str) for x in required) or len(set(required)) != len(required):
            raise PluginError("invalid output schema required")
    if "properties" in schema:
        properties = schema["properties"]
        if kind != "object" or not isinstance(properties, dict) or not all(isinstance(x, str) for x in properties):
            raise PluginError("invalid output schema properties")
        for child in properties.values():
            _validate_output_schema(child)
    if "items" in schema:
        if kind != "array":
            raise PluginError("invalid output schema items")
        _validate_output_schema(schema["items"])
    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        raise PluginError("invalid output schema enum")
    if root:
        _validate_media_output(schema)


def _validate_media_output(schema: dict[str, Any]) -> None:
    """Validate generated-media semantics declared by a root manifest `output` block.

    A declaration is optional: the generic JSON-Schema subset alone still validates the
    adapter reply. When a known media field is declared, its type and enum are checked here
    at install so a typo (for example a string "48000" for the sample rate) cannot silently
    disable the deterministic gate. The rate/channel enums must be positive and sane, and
    sample_rate/rate must agree when both are declared.
    """
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return
    rate_enums: list[list[int]] = []
    for name, expected_type in OUTPUT_MEDIA_FIELDS.items():
        child = properties.get(name)
        if child is None:
            continue
        if not isinstance(child, dict) or child.get("type") != expected_type:
            raise PluginError(
                f"output property {name!r} must declare type {expected_type}")
        declared = child.get("enum")
        if declared is None:
            continue
        if not isinstance(declared, list) or not declared:
            raise PluginError(f"output property {name!r} enum must be a non-empty list")
        if expected_type == "integer":
            values = [value for value in declared
                      if isinstance(value, int) and not isinstance(value, bool)]
            if len(values) != len(declared):
                raise PluginError(f"output property {name!r} enum must be integers")
            if name in ("sample_rate", "rate"):
                low, high = OUTPUT_RATE_RANGE
                if not all(low <= value <= high for value in values):
                    raise PluginError(
                        f"output property {name!r} enum must be {low}..{high} Hz")
                rate_enums.append(values)
            elif name == "channels":
                low, high = OUTPUT_CHANNELS_RANGE
                if not all(low <= value <= high for value in values):
                    raise PluginError(
                        f"output property {name!r} enum must be {low}..{high} channels")
            elif not all(value > 0 for value in values):
                raise PluginError(f"output property {name!r} enum must be positive")
        elif not all(isinstance(value, str) and value.strip() for value in declared):
            raise PluginError(f"output property {name!r} enum must be non-empty strings")
    if len(rate_enums) > 1 and any(values != rate_enums[0] for values in rate_enums[1:]):
        raise PluginError("output sample_rate and rate enums must agree")


def _matches_output(value: Any, schema: dict[str, Any]) -> bool:
    kind = schema["type"]
    matches = {"object": lambda x: isinstance(x, dict), "array": lambda x: isinstance(x, list),
               "string": lambda x: isinstance(x, str), "number": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool),
               "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
               "boolean": lambda x: isinstance(x, bool), "null": lambda x: x is None}
    if not matches[kind](value):
        return False
    if "enum" in schema and not any(type(value) is type(item) and value == item for item in schema["enum"]):
        return False
    if kind == "object":
        return all(key in value for key in schema.get("required", [])) and all(
            key not in value or _matches_output(value[key], child)
            for key, child in schema.get("properties", {}).items())
    if kind == "array" and "items" in schema:
        return all(_matches_output(item, schema["items"]) for item in value)
    return True


def validate_content_data(raw: Any) -> dict[str, Any]:
    """Validate the optional manifest `data` block of a declarative content pack.

    The block is additive to ls5-plugin/1 (no schema bump): a data-only pack may declare
    JSON assets with a role, an optional media type/schema id and an optional pinned
    sha256. Paths are confined to the package, only JSON objects are loadable, and a role
    may not appear twice with the same selector. Whether the declared files exist and
    match their digest is verified when a consumer reads them (load_pack/resolve_content),
    so an install never has to read content it will not use.
    """
    if not isinstance(raw, dict) or set(raw) - CONTENT_DATA_KEYS:
        raise PluginError("manifest data must be an object with an assets list")
    assets = raw.get("assets", [])
    if not isinstance(assets, list):
        raise PluginError("manifest data.assets must be a list")
    clean: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None]] = set()
    for index, asset in enumerate(assets):
        label = f"manifest data.assets[{index}]"
        if not isinstance(asset, dict) or set(asset) - CONTENT_ASSET_KEYS:
            raise PluginError(f"{label} must be an object with known keys")
        path = asset.get("path")
        relative = Path(path) if isinstance(path, str) else None
        if (relative is None or relative.is_absolute() or ".." in relative.parts
                or not relative.parts or relative.suffix.lower() != ".json"):
            raise PluginError(f"{label}.path must be a relative .json path inside the pack")
        role = asset.get("role")
        if not isinstance(role, str) or not CONTENT_ROLE_ID.match(role):
            raise PluginError(f"{label}.role must match [a-z][a-z0-9_]{{0,63}}")
        media_type = asset.get("media_type", "application/json")
        if media_type not in CONTENT_MEDIA_TYPES:
            raise PluginError(f"{label}.media_type must be one of {CONTENT_MEDIA_TYPES}")
        schema_id = asset.get("schema")
        if schema_id is not None and (not isinstance(schema_id, str) or not schema_id.strip()):
            raise PluginError(f"{label}.schema must be a non-empty schema id")
        digest = asset.get("sha256")
        if digest is not None and (not isinstance(digest, str) or not SHA256.match(digest.lower())):
            raise PluginError(f"{label}.sha256 must be 64 hex characters")
        selector = asset.get("selector")
        if selector is not None and (not isinstance(selector, str)
                                     or not CONTENT_SELECTOR.match(selector)):
            raise PluginError(f"{label}.selector is not a valid content selector")
        key = (role, selector)
        if key in seen:
            raise PluginError(f"duplicate data asset for role {role!r} and selector {selector!r}")
        seen.add(key)
        entry: dict[str, Any] = {"path": relative.as_posix(), "role": role,
                                 "media_type": media_type}
        if schema_id is not None:
            entry["schema"] = schema_id
        if digest is not None:
            entry["sha256"] = digest.lower()
        if selector is not None:
            entry["selector"] = selector
        clean.append(entry)
    return {"assets": clean}


def validate_manifest(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise PluginError("manifest must be a JSON object")
    if raw.get("schema") != SCHEMA:
        raise PluginError(f"manifest schema must be {SCHEMA}")
    plugin_id = raw.get("id")
    if not isinstance(plugin_id, str) or not PLUGIN_ID.match(plugin_id):
        raise PluginError("manifest id must match [a-z0-9][a-z0-9._-]{1,63}")
    version = raw.get("version")
    if not isinstance(version, str) or not VERSION.match(version):
        raise PluginError("manifest version must be semver (x.y.z)")
    for field in ("name", "author", "license"):
        value = raw.get(field)
        if not isinstance(value, str) or not value.strip():
            raise PluginError(f"manifest {field} is required")
    source = raw.get("source")
    if not isinstance(source, dict) or not isinstance(source.get("kind"), str):
        raise PluginError("manifest source{kind,...} is required")
    digest = source.get("sha256")
    if digest is not None and (not isinstance(digest, str) or not SHA256.match(digest)):
        raise PluginError("source.sha256 must be 64 lowercase hex characters")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise PluginError(f"manifest kind must be one of {KINDS}")
    compat = raw.get("compat") or {}
    if not isinstance(compat, dict) or not isinstance(compat.get("core_min", ""), str):
        raise PluginError("manifest compat{core_min} must be an object with a string core_min")
    settings = raw.get("settings") or {}
    if not isinstance(settings, dict) or not isinstance(settings.get("schema", {}), dict):
        raise PluginError("manifest settings{schema} must be an object")
    permissions = raw.get("permissions") or {}
    if not isinstance(permissions, dict):
        raise PluginError("manifest permissions must be an object")
    for key, value in permissions.items():
        if key not in PERMISSIONS or not isinstance(value, bool):
            raise PluginError(f"manifest permission {key!r} must be a boolean fs/net/exec entry")
    capabilities = raw.get("capabilities") or []
    if not isinstance(capabilities, list) or not all(isinstance(item, str) for item in capabilities):
        raise PluginError("manifest capabilities must be a list of capability ids")
    # P1 identity gate: a retired/incompatible plugin or capability can never be (re)installed.
    # The catalog is a read-only normalisation layer; the manifest itself keeps its raw fields.
    from production import capability_catalog  # local import: registry stays importable without it
    retired_plugin = capability_catalog.plugin_retirement_reason(plugin_id)
    if retired_plugin:
        raise PluginError(retired_plugin)
    retired_capabilities = [reason for reason in
                            (capability_catalog.retirement_reason(capability)
                             for capability in capabilities) if reason]
    if retired_capabilities:
        raise PluginError("retired capability cannot be installed: "
                          + "; ".join(retired_capabilities))
    i18n = raw.get("i18n") or {}
    if not isinstance(i18n, dict):
        raise PluginError("manifest i18n must be an object")
    if kind == "capability-adapter":
        entry = raw.get("entry")
        if not isinstance(entry, str) or not entry.strip():
            raise PluginError("capability-adapter requires entry (relative .py)")
        relative = Path(entry)
        if relative.is_absolute() or ".." in relative.parts or relative.suffix.lower() != ".py":
            raise PluginError("entry must be a relative .py path inside the plugin")
        protocol = raw.get("protocol", "stdin-json/1")
        if protocol != "stdin-json/1":
            raise PluginError(f"unsupported protocol: {protocol}")
    resources = raw.get("resources") or {}
    if not isinstance(resources, dict):
        raise PluginError("manifest resources must be an object")
    for key in ("cpu_s", "max_mem_mb", "timeout_s"):
        value = resources.get(key)
        if value is not None and (not isinstance(value, (int, float)) or value <= 0):
            raise PluginError(f"resources.{key} must be a positive number")
    # Hardware contract (G13): requires.vram_gib is the declared peak device memory. It is
    # validated here so a typo cannot silently disable the admission check; the measured
    # floor and the rest of the contract live in production/plugin_resources.py.
    requires = raw.get("requires")
    if requires is not None:
        if not isinstance(requires, dict):
            raise PluginError("manifest requires must be an object")
        unknown = sorted(str(key) for key in requires
                         if key not in plugin_resources.REQUIRES_KEYS)
        if unknown:
            raise PluginError(f"manifest requires has unknown keys: {unknown}")
        for key in plugin_resources.REQUIRES_KEYS:
            value = requires.get(key)
            if value is None:
                continue
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value < 0):
                raise PluginError(f"requires.{key} must be a non-negative finite number")
    failure_class = raw.get("failure_class") or []
    if not isinstance(failure_class, list) or not all(isinstance(item, str) for item in failure_class):
        raise PluginError("manifest failure_class must be a list of strings")
    if "resume" in raw and not isinstance(raw["resume"], bool):
        raise PluginError("manifest resume must be a boolean")
    # Retry policy for dispatch: only a plugin that explicitly declares idempotent=true
    # may be called again after a timeout; every other failure is never retried blindly.
    if "idempotent" in raw and not isinstance(raw["idempotent"], bool):
        raise PluginError("manifest idempotent must be a boolean")
    alternatives = raw.get("alternatives") or []
    if not isinstance(alternatives, list) or not all(isinstance(item, str) for item in alternatives):
        raise PluginError("manifest alternatives must be a list of capability ids")
    requires_core = raw.get("requires_core")
    if requires_core is not None and (not isinstance(requires_core, str)
                                      or _parse_specifier(requires_core) is None):
        raise PluginError("manifest requires_core must be a PEP 440 version specifier")
    declared_contracts = raw.get("contracts")
    if declared_contracts is not None:
        if not isinstance(declared_contracts, dict):
            raise PluginError("manifest contracts must be an object")
        for name, specifier in declared_contracts.items():
            if not isinstance(name, str) or not name:
                raise PluginError("manifest contracts keys must be non-empty strings")
            if name not in CONTRACTS:
                raise PluginError(f"unknown contract: {name}")
            if not isinstance(specifier, str) or _parse_specifier(specifier) is None:
                raise PluginError(f"manifest contract {name!r} must be a PEP 440 version specifier")
    declared_platform = raw.get("platform")
    if declared_platform is not None:
        if not isinstance(declared_platform, dict):
            raise PluginError("manifest platform must be an object")
        unknown = sorted(str(key) for key in declared_platform if key not in {"os", "arch"})
        if unknown:
            raise PluginError(f"manifest platform has unknown keys: {unknown}")
        oses = declared_platform.get("os")
        if (not isinstance(oses, list) or not oses
                or not all(isinstance(item, str) and item in PLATFORM_OS for item in oses)):
            raise PluginError(f"manifest platform.os must be a list of {PLATFORM_OS}")
        arches = declared_platform.get("arch")
        if arches is not None and (not isinstance(arches, list) or not arches
                                   or not all(isinstance(item, str) and item in PLATFORM_ARCH
                                              for item in arches)):
            raise PluginError(f"manifest platform.arch must be a list of {PLATFORM_ARCH}")
    conflicts = raw.get("conflicts")
    if conflicts is not None and (not isinstance(conflicts, list)
                                  or not all(isinstance(item, str) and PLUGIN_ID.match(item)
                                             for item in conflicts)):
        raise PluginError("manifest conflicts must be a list of plugin ids")
    deps = raw.get("deps")
    if deps is not None:
        if not isinstance(deps, list):
            raise PluginError("manifest deps must be a list")
        for dep in deps:
            if isinstance(dep, str):
                if not PLUGIN_ID.match(dep):
                    raise PluginError("manifest deps entries must be plugin ids")
                continue
            if (not isinstance(dep, dict) or not isinstance(dep.get("id"), str)
                    or not PLUGIN_ID.match(dep["id"])):
                raise PluginError("manifest deps entries must carry a plugin id")
            specifier = dep.get("version")
            if specifier is not None and (not isinstance(specifier, str)
                                          or _parse_specifier(specifier) is None):
                raise PluginError(f"manifest dependency {dep['id']!r} version must be a PEP 440 specifier")
    if "output" in raw:
        _validate_output_schema(raw["output"], root=True)
    clean = dict(raw)
    if "data" in raw:
        clean["data"] = validate_content_data(raw["data"])
    clean["compat"] = {**compat, "core_min": compat.get("core_min", "0.0.0")}
    clean["permissions"] = {key: bool(permissions.get(key, False)) for key in PERMISSIONS}
    clean["capabilities"] = sorted(set(capabilities))
    clean["i18n"] = {str(key): str(value) for key, value in i18n.items()}
    clean["idempotent"] = bool(raw.get("idempotent", False))
    return clean


def _read_manifest(directory: Path) -> dict[str, Any]:
    path = directory / "manifest.json"
    if not path.is_file():
        raise PluginError("manifest.json is missing")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PluginError(f"manifest unreadable: {type(exc).__name__}") from exc
    return validate_manifest(raw)


def _peek_manifest(source: Path) -> dict[str, Any]:
    """Validate a package manifest without installing it (directory or .zip source)."""
    source = Path(source)
    if source.is_dir():
        return _read_manifest(source)
    if source.is_file() and source.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(source) as bundle:
                raw = json.loads(bundle.read("manifest.json").decode("utf-8"))
        except KeyError as exc:
            raise PluginError("manifest.json is missing") from exc
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            raise PluginError(f"manifest unreadable: {type(exc).__name__}") from exc
        return validate_manifest(raw)
    raise PluginError("plugin source must be a directory or a .zip archive")


def check_compatibility(manifest: dict[str, Any], *, contracts: dict[str, str] = CONTRACTS,
                        core_version: str = CORE_VERSION,
                        platform: dict[str, Any] | str | None = None,
                        installed: dict[str, str] | None = None) -> dict[str, Any]:
    """Check one manifest against the core, contract, platform and installed-plugin state.

    The checks run in a fixed order (core range, contract ranges, platform, conflicts,
    installed dependency versions) so every caller sees the same concrete reasons.
    """
    if not isinstance(manifest, dict):
        manifest = {}
    reasons: list[str] = []
    declared_core = manifest.get("requires_core")
    if declared_core is not None:
        specifier = _parse_specifier(declared_core)
        if specifier is None:
            reasons.append(f"invalid requires_core specifier: {declared_core!r}")
        elif not _satisfies(core_version, specifier):
            reasons.append(f"requires core {declared_core}, running {core_version}")
    else:
        legacy_min = (manifest.get("compat") or {}).get("core_min")
        if isinstance(legacy_min, str) and legacy_min and legacy_min != "0.0.0":
            try:
                minimum = Version(legacy_min)
            except InvalidVersion:
                specifier = _parse_specifier(legacy_min)
                if specifier is None:
                    reasons.append(f"invalid compat.core_min: {legacy_min!r}")
                elif not _satisfies(core_version, specifier):
                    reasons.append(f"core {core_version} does not satisfy compat.core_min {legacy_min}")
            else:
                try:
                    current_core = Version(str(core_version))
                except InvalidVersion:
                    reasons.append(f"invalid core version: {core_version!r}")
                else:
                    if current_core < minimum:
                        reasons.append(f"requires core >= {legacy_min}, running {core_version}")

    declared_contracts = manifest.get("contracts")
    if declared_contracts is not None:
        if not isinstance(declared_contracts, dict):
            reasons.append("contracts must be an object")
        else:
            for name in sorted(declared_contracts, key=str):
                if name not in contracts:
                    reasons.append(f"unknown contract: {name}")
                    continue
                specifier = _parse_specifier(declared_contracts[name])
                if specifier is None:
                    reasons.append(f"invalid contract {name} specifier: {declared_contracts[name]!r}")
                elif not _satisfies(contracts[name], specifier):
                    reasons.append(f"contract {name} {contracts[name]} "
                                   f"does not satisfy {declared_contracts[name]}")

    declared_platform = manifest.get("platform")
    if declared_platform:
        current = current_platform()
        if isinstance(platform, str):
            current = {**current, "os": platform}
        elif isinstance(platform, dict):
            current = {**current, **{key: value for key, value in platform.items() if value is not None}}
        if not isinstance(declared_platform, dict):
            reasons.append("platform must be an object")
        else:
            oses = declared_platform.get("os")
            if isinstance(oses, list) and oses and current.get("os") not in oses:
                reasons.append(f"platform os {current.get('os')} is not one of {oses}")
            arches = declared_platform.get("arch")
            if isinstance(arches, list) and arches and current.get("arch") not in arches:
                reasons.append(f"platform arch {current.get('arch')} is not one of {arches}")

    conflicts = manifest.get("conflicts")
    if isinstance(conflicts, list):
        known = installed or {}
        for conflict_id in conflicts:
            if isinstance(conflict_id, str) and conflict_id in known:
                reasons.append(f"conflicts with installed plugin: {conflict_id} {known[conflict_id]}")

    if installed:
        for dep in manifest.get("deps") or []:
            if not isinstance(dep, dict):
                continue
            dep_id, required = dep.get("id"), dep.get("version")
            if not isinstance(dep_id, str) or not isinstance(required, str):
                continue
            current_version = installed.get(dep_id)
            specifier = _parse_specifier(required)
            if current_version is None or specifier is None:
                continue
            if not _satisfies(current_version, specifier):
                reasons.append(f"dependency {dep_id} {current_version} does not satisfy {required}")

    return {"ok": not reasons, "reasons": reasons}


def resolve_candidate(entries: list[dict[str, Any]], *, contracts: dict[str, str] = CONTRACTS,
                      core_version: str = CORE_VERSION,
                      platform: dict[str, Any] | str | None = None,
                      installed: dict[str, str] | None = None) -> dict[str, Any]:
    """Pick the newest compatible stable entry, falling back to older compatible ones.

    Stable releases are ranked first; pre-releases become candidates only when no
    stable entry exists. Rejected candidates are reported in skipped and their reasons
    in reasons, so a fallback is never silent and an empty result always explains why.
    """
    ranked: list[tuple[Version, dict[str, Any]]] = []
    skipped: list[dict[str, Any]] = []
    reasons: list[str] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            skipped.append({"id": None, "version": None, "reasons": ["entry must be an object"]})
            reasons.append("candidate entry must be an object")
            continue
        plugin_id, version_text = entry.get("id"), entry.get("version")
        try:
            version = Version(str(version_text))
        except InvalidVersion:
            problems = [f"invalid version: {version_text!r}"]
            skipped.append({"id": plugin_id, "version": version_text, "reasons": problems})
            reasons.extend(f"{plugin_id}@{version_text}: {problem}" for problem in problems)
            continue
        ranked.append((version, entry))
    stable = [row for row in ranked if not row[0].is_prerelease]
    ordered = stable or ranked
    ordered.sort(key=lambda row: (row[0], str(row[1].get("id") or "")), reverse=True)
    chosen: dict[str, Any] | None = None
    for _version, entry in ordered:
        declared = entry.get("manifest")
        verdict = check_compatibility(declared if isinstance(declared, dict) else {},
                                      contracts=contracts, core_version=core_version,
                                      platform=platform, installed=installed)
        if verdict["ok"]:
            chosen = entry
            break
        label = f"{entry.get('id')}@{entry.get('version')}"
        skipped.append({"id": entry.get("id"), "version": entry.get("version"),
                        "reasons": verdict["reasons"]})
        reasons.extend(f"{label}: {reason}" for reason in verdict["reasons"])
    if chosen is None and not reasons:
        reasons.append("no compatible candidate")
    return {"entry": chosen, "reasons": reasons, "skipped": skipped}


def _archive_member_mode(member: zipfile.ZipInfo) -> int:
    """Unix file-type bits in the high 16 bits of external_attr (0 when not recorded)."""
    return (member.external_attr >> 16) & 0o170000


def _archive_member_path(member: zipfile.ZipInfo) -> Path | None:
    """Validate one member name and return its relative target path (None for the root)."""
    normalized = member.filename.replace("\\", "/")
    path = Path(normalized)
    if path.is_absolute() or re.match(r"^[A-Za-z]:", normalized) or ".." in path.parts:
        raise PluginError("archive contains an unsafe path")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if not parts:
        if member.is_dir():
            return None
        raise PluginError("archive contains an unsafe path")
    return Path(*parts)


def _safe_extract(archive: Path, target: Path) -> None:
    """Extract a plugin ZIP inside fixed caps; every check runs before any file is written.

    The metadata pass rejects path escapes, symbolic links and special files, duplicate
    names, more than MAX_ARCHIVE_ENTRIES members, a declared per-file or total size above
    the caps, and any member whose declared compression ratio exceeds
    MAX_ARCHIVE_COMPRESSION_RATIO. Only then does the bounded copy run; its counters also
    stop a member that understates its size in the central directory. The caller owns the
    private staging directory, so a rejected archive leaves no version directory behind.
    """
    try:
        bundle = zipfile.ZipFile(archive)
    except (OSError, zipfile.BadZipFile) as exc:
        raise PluginError(f"archive is unreadable: {type(exc).__name__}") from exc
    with bundle:
        members = bundle.infolist()
        if len(members) > MAX_ARCHIVE_ENTRIES:
            raise PluginError(
                f"archive has {len(members)} entries; the limit is {MAX_ARCHIVE_ENTRIES}")
        seen: set[str] = set()
        declared_total = 0
        planned: list[tuple[zipfile.ZipInfo, Path | None]] = []
        for member in members:
            kind = _archive_member_mode(member)
            if kind == 0o120000:
                raise PluginError(f"archive contains a symbolic link: {member.filename}")
            if kind not in (0, 0o040000, 0o100000):
                raise PluginError(f"archive contains a special file: {member.filename}")
            relative = _archive_member_path(member)
            if relative is not None:
                key = relative.as_posix().casefold()
                if key in seen:
                    raise PluginError(
                        f"archive contains a duplicate path: {relative.as_posix()}")
                seen.add(key)
            size, compressed = member.file_size, member.compress_size
            if size < 0 or compressed < 0:
                raise PluginError(f"archive member has an invalid size: {member.filename}")
            if size > MAX_ARCHIVE_FILE_BYTES:
                raise PluginError(
                    f"archive member is {size} bytes; the per-file limit is "
                    f"{MAX_ARCHIVE_FILE_BYTES}: {member.filename}")
            declared_total += size
            if declared_total > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                raise PluginError(
                    f"archive expands to at least {declared_total} bytes; the limit is "
                    f"{MAX_ARCHIVE_UNCOMPRESSED_BYTES}")
            if size and size > MAX_ARCHIVE_COMPRESSION_RATIO * max(compressed, 1):
                raise PluginError(
                    f"archive member exceeds the {MAX_ARCHIVE_COMPRESSION_RATIO}:1 "
                    f"compression ratio: {member.filename}")
            planned.append((member, relative))
        target = Path(target)
        target.mkdir(parents=True, exist_ok=True)
        written_total = 0
        try:
            for member, relative in planned:
                if relative is None:
                    continue
                destination = target / relative
                if member.is_dir():
                    destination.mkdir(parents=True, exist_ok=True)
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                member_written = 0
                with bundle.open(member) as source, destination.open("wb") as sink:
                    while True:
                        chunk = source.read(_ARCHIVE_COPY_CHUNK)
                        if not chunk:
                            break
                        member_written += len(chunk)
                        written_total += len(chunk)
                        if (member_written > MAX_ARCHIVE_FILE_BYTES
                                or written_total > MAX_ARCHIVE_UNCOMPRESSED_BYTES):
                            raise PluginError("archive expands beyond the extraction limits")
                        sink.write(chunk)
        except (OSError, EOFError, zipfile.BadZipFile, NotImplementedError) as exc:
            raise PluginError(f"archive could not be extracted: {type(exc).__name__}") from exc


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _record_install(data_dir: Path, manifest: dict[str, Any], digest: str | None) -> dict[str, Any]:
    """Write the versioned state record after the plugin files are in place."""
    state = _load_state(data_dir)
    plugin_id, version = manifest["id"], manifest["version"]
    record = state["plugins"].get(plugin_id) or {}
    previous = record.get("current")
    state["plugins"][plugin_id] = {
        "current": version,
        "previous": previous if previous and previous != version else record.get("previous"),
        "enabled": True,
        "installed_at": _now(),
        "manifest": manifest,
        "sha256": digest,
        "locked": bool(record.get("locked", False)),
        "priority": int(record.get("priority", 0)),
        "mode": record.get("mode") or "auto",
        "locked_settings": sorted(record.get("locked_settings") or []),
        "settings_snapshots": list(record.get("settings_snapshots") or []),
        "settings_snapshot_seq": int(record.get("settings_snapshot_seq") or 0),
    }
    _save_state(data_dir, state)
    return {"plugin": plugin_id, "version": version,
            "previous": state["plugins"][plugin_id]["previous"], "enabled": True}


def install(data_dir: Path, source: Path, *, expected_sha256: str | None = None) -> dict[str, Any]:
    """Install a plugin from a directory or zip; keeps the previous version for rollback.

    This is the historical public entry point for one staged transaction: the package is
    copied into a private staging directory, validated, and only then moved into place with
    one atomic rename, so no version directory ever appears half-copied. The return shape is
    unchanged. For a ZIP source the archive digest is compared with expected_sha256 when the
    caller supplies one; a mismatch refuses the install.
    """
    return staged_install(data_dir, source, expected_sha256=expected_sha256)


@_locked_mutation
def staged_install(data_dir: Path, source: Path, *, expected_sha256: str | None = None) -> dict[str, Any]:
    """Extract and validate a package in a private staging dir, then move it into place.

    Each transaction owns a unique <data>/plugins/.stage-<uuid> directory, so concurrent
    installs never share or delete each other's staging. The version directory appears with
    one atomic rename only after the manifest and the optional archive digest are verified.
    A failure before the state record commit removes the new version directory (or restores
    the files already installed for that exact version) and re-raises, so the previous
    version keeps running and stays the one listed in state.json.
    """
    data = Path(data_dir)
    source = Path(source)
    if expected_sha256 is not None:
        if not isinstance(expected_sha256, str) or not SHA256.match(expected_sha256.lower()):
            raise PluginError("expected_sha256 must be 64 hex characters")
        expected_sha256 = expected_sha256.lower()
    root = plugins_root(data)
    _cleanup_legacy_staging(data)
    stage = root / f".stage-{uuid.uuid4().hex}"
    stage.mkdir(parents=True, exist_ok=False)
    staged = stage / "package"
    destination: Path | None = None
    moved_aside: Path | None = None
    keep_stage = False
    try:
        if source.is_dir():
            shutil.copytree(source, staged)
        elif source.is_file() and source.suffix.lower() == ".zip":
            _safe_extract(source, staged)
        else:
            raise PluginError("plugin source must be a directory or a .zip archive")
        manifest = _read_manifest(staged)
        digest = file_digest(source) if source.is_file() else None
        # A manifest cannot contain the digest of the archive that contains it, so
        # ZIP integrity always comes from the caller (trusted index or download record).
        if digest is not None and expected_sha256 is not None and expected_sha256 != digest:
            raise PluginError("archive digest does not match the expected sha256")
        destination = root / manifest["id"] / "versions" / manifest["version"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            if destination.exists():
                moved_aside = stage / "previous"
                os.replace(destination, moved_aside)
            os.replace(staged, destination)
        except Exception:
            if moved_aside is not None and not destination.exists():
                try:
                    os.replace(moved_aside, destination)
                except OSError:
                    keep_stage = True
            raise
        try:
            return _record_install(data, manifest, digest)
        except Exception:
            if moved_aside is not None:
                try:
                    os.replace(destination, stage / "failed")
                    os.replace(moved_aside, destination)
                except OSError:
                    keep_stage = True
            else:
                shutil.rmtree(destination, ignore_errors=True)
            raise
    finally:
        if not keep_stage:
            shutil.rmtree(stage, ignore_errors=True)


@_locked_mutation
def set_enabled(data_dir: Path, plugin_id: str, enabled: bool) -> dict[str, Any]:
    state = _load_state(data_dir)
    record = state["plugins"].get(plugin_id)
    if not record:
        raise PluginError(f"plugin not installed: {plugin_id}")
    record["enabled"] = bool(enabled)
    _save_state(data_dir, state)
    return {"plugin": plugin_id, "enabled": record["enabled"], "version": record["current"]}


@_locked_mutation
def rollback(data_dir: Path, plugin_id: str) -> dict[str, Any]:
    state = _load_state(data_dir)
    record = state["plugins"].get(plugin_id)
    if not record:
        raise PluginError(f"plugin not installed: {plugin_id}")
    previous = record.get("previous")
    if not previous:
        raise PluginError("no previous version to roll back to")
    current = record["current"]
    # The state manifest must describe the version that becomes current. Older installs
    # kept the newer manifest here, so a rolled-back content pack failed its identity
    # check and a rolled-back adapter advertised the wrong settings/capabilities. The
    # target version directory is the source of truth; a missing/invalid manifest fails
    # closed before any state change.
    version_dir = plugins_root(Path(data_dir)) / plugin_id / "versions" / str(previous)
    try:
        manifest = _read_manifest(version_dir)
    except PluginError as exc:
        raise PluginError(
            f"previous version {plugin_id}@{previous} has no valid manifest: {exc}") from exc
    if manifest.get("id") != plugin_id or manifest.get("version") != previous:
        raise PluginError(
            f"previous version manifest identity mismatch: {plugin_id}@{previous}")
    record["current"], record["previous"] = previous, current
    record["manifest"] = manifest
    record["enabled"] = True
    _save_state(data_dir, state)
    return {"plugin": plugin_id, "version": previous, "previous": current}


@_locked_mutation
def remove(data_dir: Path, plugin_id: str, *, missing_ok: bool = False) -> dict[str, Any]:
    """Remove a plugin from state while keeping every version directory on disk.

    Nothing is deleted before the state commit, so an interrupted remove leaves the previous
    version listed and runnable. missing_ok=True makes a repeated remove idempotent instead
    of raising PluginError.
    """
    state = _load_state(data_dir)
    versions = plugins_root(data_dir) / plugin_id / "versions"
    kept = sorted(path.name for path in versions.glob("*")) if versions.is_dir() else []
    record = state["plugins"].pop(plugin_id, None)
    if record is None:
        if not missing_ok:
            raise PluginError(f"plugin not installed: {plugin_id}")
        return {"plugin": plugin_id, "removed": False, "versions_kept": kept}
    _save_state(data_dir, state)
    return {"plugin": plugin_id, "removed": True, "versions_kept": kept}


def _defaults(manifest: dict[str, Any]) -> dict[str, Any]:
    properties = ((manifest.get("settings") or {}).get("schema") or {}).get("properties") or {}
    return {name: schema["default"] for name, schema in properties.items()
            if isinstance(schema, dict) and "default" in schema}


def _settings_view(record: dict[str, Any]) -> dict[str, Any]:
    """Read-only defaults/overrides/effective/locked/mode view of one plugin record."""
    defaults = _defaults(record.get("manifest") or {})
    overrides = dict(record.get("settings") or {})
    return {"defaults": defaults, "overrides": overrides,
            "effective": {**defaults, **overrides},
            "locked": sorted(record.get("locked_settings") or []),
            "mode": record.get("mode") or "auto"}


def _check_value(name: str, property_schema: dict[str, Any], value: Any) -> Any:
    expected = property_schema.get("type")
    checks = {
        "string": lambda item: isinstance(item, str),
        "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
        "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
        "boolean": lambda item: isinstance(item, bool),
    }
    if expected in checks and not checks[expected](value):
        raise PluginError(f"setting {name} must be {expected}")
    options = property_schema.get("enum")
    if options is not None and value not in options:
        raise PluginError(f"setting {name} must be one of {options}")
    return value


def _resolved_request_settings(plugin_id: str, manifest: dict[str, Any],
                               request: dict[str, Any],
                               stored: dict[str, Any]) -> dict[str, Any]:
    """Merge stored resolved settings with optional caller hints, then validate them.

    The stored effective map (schema defaults under configured values) is authoritative:
    a caller-provided settings key only fills a name the stored map does not define, so
    configure()/control() locks cannot be bypassed through a request. Every resulting key
    must exist in the manifest's settings schema and satisfy its type/enum check;
    otherwise the plugin run fails closed before the isolated host is started.
    """
    supplied = request.get("settings")
    if supplied is None:
        supplied = {}
    elif not isinstance(supplied, dict):
        raise PluginError("request settings must be an object")
    settings = {**supplied, **stored}
    properties = ((manifest.get("settings") or {}).get("schema") or {}).get("properties") or {}
    unknown = sorted(set(settings) - set(properties))
    if unknown:
        raise PluginError(f"plugin {plugin_id} has unknown settings: {unknown}")
    for name, value in settings.items():
        try:
            _check_value(name, properties.get(name) or {}, value)
        except PluginError as exc:
            raise PluginError(f"plugin {plugin_id} settings are invalid: {exc}") from exc
    return settings


def _check_locked_settings(record: dict[str, Any], names: Any) -> list[str]:
    """Validate a requested per-key lock set against the installed manifest's schema."""
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise PluginError("locked_settings must be a list of setting names")
    manifest = record.get("manifest") or {}
    properties = ((manifest.get("settings") or {}).get("schema") or {}).get("properties") or {}
    unknown = sorted({name for name in names if name not in properties})
    if unknown:
        raise PluginError(f"unknown settings to lock: {unknown}")
    return sorted(set(names))


@_locked_mutation
def control(data_dir: Path, plugin_id: str, *, locked: bool | None = None,
            priority: int | None = None, mode: str | None = None,
            locked_settings: list[str] | None = None) -> dict[str, Any]:
    """Set the user's manual controls: version lock, priority, mode and per-key locks.

    Modes:
    - auto: the registry may optimize, select and update this plugin autonomously.
    - manual: only the user changes it; autonomous optimization must not touch it.
    - hybrid: unlocked items (the plugin version when locked is false, and every settings
      key not in locked_settings) may still be optimized, while a locked version and every
      locked settings key stay fixed.

    locked_settings replaces the stored lock list ([] unlocks everything); each name must
    exist in the manifest settings schema. Unlocking is always allowed, in every mode. The
    returned mapping keeps the historical locked/priority/mode shape; read the lock list
    through list_plugins() or resolve_settings().
    """
    state = _load_state(data_dir)
    record = state["plugins"].get(plugin_id)
    if not record:
        raise PluginError(f"plugin not installed: {plugin_id}")
    if locked is not None:
        if not isinstance(locked, bool):
            raise PluginError("locked must be a boolean")
        record["locked"] = locked
    if priority is not None:
        if not isinstance(priority, int) or isinstance(priority, bool) or not 0 <= priority <= 1000:
            raise PluginError("priority must be an integer between 0 and 1000")
        record["priority"] = priority
    if mode is not None:
        if mode not in {"auto", "hybrid", "manual"}:
            raise PluginError("mode must be auto, hybrid or manual")
        record["mode"] = mode
    if locked_settings is not None:
        record["locked_settings"] = _check_locked_settings(record, locked_settings)
    _save_state(data_dir, state)
    return {"plugin": plugin_id, "locked": record.get("locked", False),
            "priority": record.get("priority", 0), "mode": record.get("mode", "auto")}


def select_candidates(data_dir: Path, capability_id: str) -> list[dict[str, Any]]:
    """Ordered plugins that declare a capability, including disabled ones (read-only).

    This is the candidate enumeration behind select_plugin and the capability resolver, so
    both share one ordering contract: locked first, then priority, then plugin id. Disabled
    entries are returned with enabled=false so a resolver can report why they were skipped.
    Capability ids are compared through the catalog identity aliases, so a declared historical
    id (for example asr.faster_whisper) is the same capability as its canonical id.
    """
    from production import capability_catalog  # local import keeps the registry data-only

    canonical = capability_catalog.canonical_id(str(capability_id))
    state = _load_state(data_dir)
    candidates: list[dict[str, Any]] = []
    for plugin_id, record in state["plugins"].items():
        manifest = record.get("manifest") or {}
        declared = {capability_catalog.canonical_id(str(item))
                    for item in manifest.get("capabilities") or []}
        if canonical not in declared:
            continue
        candidates.append({
            "id": plugin_id,
            "version": record.get("current"),
            "enabled": bool(record.get("enabled")),
            "priority": int(record.get("priority", 0)),
            "locked": bool(record.get("locked", False)),
            "mode": record.get("mode") or "auto",
        })
    candidates.sort(key=lambda row: (row["locked"], row["priority"], row["id"]), reverse=True)
    return candidates


def select_plugin(data_dir: Path, capability_id: str) -> dict[str, Any] | None:
    """Pick the enabled plugin offering a capability: locked entries win, then priority.

    The scheduler must use this helper instead of scanning state itself, so a manual
    lock is never overridden by autonomous selection. A retired or incompatible capability
    (or a retired plugin id still present from an old install) is never selected; the
    capability case raises PluginError with the concrete catalog reason so callers can
    record it instead of silently guessing.
    """
    from production import capability_catalog  # local import keeps the registry data-only
    refusal = capability_catalog.retirement_reason(capability_id)
    if refusal is not None:
        raise PluginError(refusal)
    for row in select_candidates(data_dir, capability_id):
        if not row["enabled"]:
            continue
        if capability_catalog.plugin_retirement_reason(row["id"]) is not None:
            continue
        return {key: row[key] for key in ("id", "version", "priority", "locked", "mode")}
    return None


def discover(data_dir: Path, *, stage: str | None = None,
             capability_ids: list[str] | None = None,
             role: str | None = None) -> dict[str, Any]:
    """Read-only deterministic discovery of ordered plugin candidates for one stage/role.

    The selection logic (stage table, capability identity, aliases, retirement gate and every
    per-candidate hard gate) lives in production/capability_catalog.py; this registry entry
    point exists so a caller that already owns a data dir does not need a second read path.
    Nothing is installed, enabled, configured or written here, and a user lock always wins over
    configured priority in the returned fallback chain. See capability_catalog.discover for
    the ls5-capability-discovery-v1 shape (considered/skipped/selected/fallback_chain/reasons).
    """
    from production import capability_catalog  # local import keeps the registry data-only
    return capability_catalog.discover(data_dir, stage=stage,
                                       capability_ids=capability_ids, role=role)


# ---------------------------------------------------------------------------
# L0/L1 declarative content packs (read-only data; plugin code never runs)
# ---------------------------------------------------------------------------

def content_digest(value: Any) -> str:
    """Stable digest of a resolved content payload (same canonical form as receipts)."""
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _content_data_view(manifest: dict[str, Any]) -> dict[str, Any]:
    data = manifest.get("data")
    return data if isinstance(data, dict) else {"assets": []}


def _content_kind_problem(manifest: dict[str, Any]) -> str | None:
    """Why this plugin is not a data-only content pack, else None."""
    kind = manifest.get("kind")
    if kind not in DATA_KINDS:
        return f"plugin kind {kind!r} is not a data-only content pack"
    permissions = manifest.get("permissions") or {}
    if permissions.get("exec"):
        return "data pack declares permissions.exec=true; content loading never runs code"
    if manifest.get("entry"):
        return "data pack declares an executable entry"
    return None


def _content_version_dir(data_dir: Path, plugin_id: str, version: Any) -> Path:
    if not isinstance(plugin_id, str) or not PLUGIN_ID.match(plugin_id):
        raise ContentPackError(f"invalid content pack id: {plugin_id!r}")
    if not isinstance(version, str) or not VERSION.match(version):
        raise ContentPackError(
            f"content pack {plugin_id} has an invalid installed version: {version!r}")
    root = plugins_root(Path(data_dir)).resolve()
    target = (root / plugin_id / "versions" / version).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ContentPackError(
            f"content pack {plugin_id} version path escapes the plugin root") from None
    return target


def _content_installed_manifest(data_dir: Path, plugin_id: str,
                                record: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Read the installed version manifest and prove it matches the registry state.

    A version directory that is missing, a manifest that cannot be re-validated, or a
    manifest whose identity/licence/capabilities/data block differs from state.json is a
    fail-closed content pack error: the registry state is the installed identity, and a
    tampered file must never be read as content.
    """
    manifest = record.get("manifest") or {}
    version = record.get("current")
    version_dir = _content_version_dir(data_dir, plugin_id, version)
    if not version_dir.is_dir():
        raise ContentPackError(f"installed version directory is missing: {plugin_id}@{version}")
    path = version_dir / "manifest.json"
    if not path.is_file():
        raise ContentPackError(f"installed manifest file is missing: {plugin_id}@{version}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ContentPackError(
            f"installed manifest unreadable: {plugin_id}@{version}: {type(exc).__name__}") from exc
    try:
        disk = validate_manifest(raw)
    except PluginError as exc:
        raise ContentPackError(
            f"installed manifest invalid: {plugin_id}@{version}: {exc}") from exc
    for key in ("id", "version", "kind", "license"):
        if disk.get(key) != manifest.get(key):
            raise ContentPackError(
                f"installed manifest {key} differs from registry state: {plugin_id}@{version}")
    if sorted(disk.get("capabilities") or []) != sorted(manifest.get("capabilities") or []):
        raise ContentPackError(
            f"installed manifest capabilities differ from registry state: {plugin_id}@{version}")
    if _content_data_view(disk) != _content_data_view(manifest):
        raise ContentPackError(
            f"installed manifest data block differs from registry state: {plugin_id}@{version}")
    return disk, file_digest(path)


def _content_settings(record: dict[str, Any]) -> dict[str, Any]:
    return _settings_view(record)["effective"]


def _content_asset_choice(version_dir: Path, manifest: dict[str, Any],
                          settings: dict[str, Any], role: str,
                          selector: str | None) -> tuple[str, str | None, dict[str, Any] | None] | None:
    """Choose the asset path for one role: declared data block first, shipped layout second.

    A declared block may offer several assets of the same role; the selector (explicit
    argument, or a string setting named by CONTENT_ROLE_SETTINGS) disambiguates. An
    ambiguous declared set fails closed instead of choosing silently. A pack with no
    declared block for the role falls back to the shipped content.ls5-core layout.
    """
    declared_assets = [asset for asset in _content_data_view(manifest).get("assets") or []
                       if asset.get("role") == role]
    setting_values = {value for value in settings.values() if isinstance(value, str)}
    if declared_assets:
        if selector is not None:
            exact = [asset for asset in declared_assets if asset.get("selector") == selector]
            if not exact:
                return None  # a declared block is authoritative: it does not provide this id
            chosen = exact[0]
            return chosen["path"], selector, chosen
        else:
            matched = [asset for asset in declared_assets
                       if asset.get("selector") in setting_values]
            if len(matched) == 1:
                chosen = matched[0]
                return chosen["path"], chosen.get("selector"), chosen
            if len(declared_assets) == 1:
                chosen = declared_assets[0]
                return chosen["path"], chosen.get("selector"), chosen
            labels = sorted(str(asset.get("selector")) for asset in declared_assets)
            raise ContentPackError(
                f"content pack offers several {role} assets {labels}; select one through "
                "its settings or an explicit selector")
    wanted = selector
    if wanted is None:
        setting = CONTENT_ROLE_SETTINGS.get(role)
        value = settings.get(setting) if setting else None
        wanted = value if isinstance(value, str) and value else None
    if wanted is None:
        return None
    for template in CONTENT_ROLE_PATHS.get(role, ()):
        relative = template.format(selector=wanted)
        if (version_dir / relative).is_file():
            return relative, wanted, None
    return None


def _content_role_payload(role: str, plugin_id: str, loaded: dict[str, Any],
                          expected_schema: str | None) -> dict[str, Any]:
    """Validate one loaded asset against the role's existing schema and normalise it."""
    payload = loaded["data"]
    if role == "style_profile":
        from production import director_bridge  # existing DirectorPlan style schema
        try:
            style = director_bridge.StyleProfile.model_validate(payload)
        except ValueError as exc:
            raise ContentPackError(
                f"content asset does not match {expected_schema or 'style_profile'}: "
                f"{plugin_id}@{loaded['version']}/{loaded['asset']}: {exc}") from exc
        return style.model_dump(mode="json")
    return payload


def data_assets(data_dir: Path, capability_id: str | None = None) -> list[dict[str, Any]]:
    """Read-only inventory of installed data-only packs and their declared assets.

    This is the discovery surface for content packs; it installs, enables and writes
    nothing. Rows keep the existing registry identity (id/version/kind/licence/enabled/
    priority/locked), add the declared assets with an exists flag, the role assets the pack
    would actually resolve (declared block or shipped layout), its effective settings and
    the ordinary compatibility verdict, so a caller sees why a pack would not be usable.
    """
    from production import capability_catalog  # lazy: registry stays importable without it

    data = Path(data_dir)
    state = _load_state(data)
    versions = installed_versions(data)
    wanted = capability_catalog.canonical_id(capability_id) if capability_id else None
    rows: list[dict[str, Any]] = []
    for plugin_id, record in sorted(state["plugins"].items()):
        manifest = record.get("manifest") or {}
        kind = manifest.get("kind")
        if kind not in DATA_KINDS:
            continue
        capabilities = sorted({capability_catalog.canonical_id(str(item))
                               for item in manifest.get("capabilities") or []})
        if wanted is not None and wanted not in capabilities:
            continue
        version_dir: Path | None = None
        try:
            version_dir = _content_version_dir(data, plugin_id, record.get("current"))
        except ContentPackError:
            version_dir = None
        assets = []
        for asset in _content_data_view(manifest).get("assets") or []:
            row = dict(asset)
            row["exists"] = bool(version_dir and (version_dir / asset["path"]).is_file())
            assets.append(row)
        settings = _content_settings(record)
        available = []
        if version_dir is not None and version_dir.is_dir():
            for role in CONTENT_ROLE_PATHS:
                try:
                    choice = _content_asset_choice(version_dir, manifest, settings, role, None)
                except ContentPackError:
                    continue
                if choice:
                    available.append({"role": role, "path": choice[0],
                                      "selector": choice[1],
                                      "source": "declared" if choice[2] else "convention"})
        try:
            compatibility = check_compatibility(manifest, installed=versions)
        except Exception as exc:  # noqa: BLE001 - a validation failure is a verdict, not a crash
            compatibility = {"ok": False, "reasons": [f"{type(exc).__name__}: {exc}"]}
        rows.append({
            "id": plugin_id, "version": record.get("current"), "kind": kind,
            "license": manifest.get("license"), "enabled": bool(record.get("enabled")),
            "capabilities": capabilities, "assets": assets,
            "available": available, "settings": settings,
            "priority": int(record.get("priority", 0)),
            "locked": bool(record.get("locked", False)),
            "version_dir_present": bool(version_dir and version_dir.is_dir()),
            "compatible": bool(compatibility.get("ok")),
            "compatibility": compatibility,
        })
    return rows


def load_pack(data_dir: Path, plugin_id: str, relative_path: str, *,
              version: str | None = None) -> dict[str, Any]:
    """Read one JSON asset from an installed data pack; no plugin code is imported or run.

    Gates (in order): installed plugin, data-only kind/permissions/entry, licence in the
    distribution allowlist, installed version (and its manifest identity) consistency,
    path confinement, existence, size bound and JSON object parse. Every refusal is a
    ContentPackError; the caller owns role interpretation and must still validate schema.
    """
    data = Path(data_dir)
    record = _load_state(data)["plugins"].get(plugin_id)
    if not record:
        raise PluginError(f"plugin not installed: {plugin_id}")
    manifest = record.get("manifest") or {}
    problem = _content_kind_problem(manifest)
    if problem:
        raise ContentPackError(f"plugin {plugin_id} is not loadable content: {problem}")
    if manifest.get("license") not in LICENSE_ALLOWLIST:
        raise ContentPackError(
            f"content pack {plugin_id} licence is not allowed: {manifest.get('license')!r}")
    current = record.get("current")
    if version is not None and str(version) != str(current):
        raise ContentPackError(
            f"content pack {plugin_id} installed version is {current!r}, not {version!r}")
    _disk, manifest_sha256 = _content_installed_manifest(data, plugin_id, record)
    version_dir = _content_version_dir(data, plugin_id, current)
    relative = Path(str(relative_path))
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ContentPackError(f"content asset path must stay inside the pack: {relative_path!r}")
    target = (version_dir / relative).resolve()
    try:
        target.relative_to(version_dir)
    except ValueError:
        raise ContentPackError(f"content asset escapes the pack: {relative_path!r}") from None
    if not target.is_file():
        raise ContentPackError(
            f"content asset is missing: {plugin_id}@{current}/{relative.as_posix()}")
    size = target.stat().st_size
    if size > MAX_CONTENT_ASSET_BYTES:
        raise ContentPackError(
            f"content asset exceeds {MAX_CONTENT_ASSET_BYTES} bytes: "
            f"{plugin_id}@{current}/{relative.as_posix()}")
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ContentPackError(
            f"content asset is not valid JSON: {plugin_id}@{current}/"
            f"{relative.as_posix()}: {type(exc).__name__}") from exc
    if not isinstance(payload, dict):
        raise ContentPackError(
            f"content asset must be a JSON object: {plugin_id}@{current}/"
            f"{relative.as_posix()}")
    return {"schema": CONTENT_SCHEMA, "plugin": plugin_id, "version": current,
            "kind": manifest.get("kind"), "license": manifest.get("license"),
            "asset": relative.as_posix(), "media_type": "application/json",
            "bytes": size, "sha256": file_digest(target),
            "manifest_sha256": manifest_sha256, "data": payload}


def resolve_content(data_dir: Path, capability_id: str, role: str, *,
                    selector: str | None = None) -> dict[str, Any]:
    """Resolve a content role to one verified JSON asset of an enabled data pack (read-only).

    Selection reuses the registry contract (user lock, then priority, then plugin id) and
    filters disabled/retired/incompatible/executable candidates with concrete reasons. A
    pack that declares the capability but has no asset for the role is skipped (absence is
    a no-op for the consumer); an eligible pack whose licence, installed version, manifest
    identity, file digest or role schema does not hold fails closed with ContentPackError.

    The result is ls5-content-pack/1: status resolved|none, the identity and provenance
    (plugin/version/kind/licence/asset/sha256/manifest_sha256), the stable canonical
    content digest, the effective settings/selector, considered/skipped rows, and the
    validated structured payload under `data`. A raw document is never returned.
    """
    from production import capability_catalog  # lazy: registry stays importable without it

    data = Path(data_dir)
    canonical = capability_catalog.canonical_id(str(capability_id))
    role = str(role)
    if not CONTENT_ROLE_ID.match(role):
        raise PluginError(f"content role must match [a-z][a-z0-9_]{{0,63}}: {role!r}")
    if selector is not None and (not isinstance(selector, str)
                                 or not CONTENT_SELECTOR.match(selector)):
        raise PluginError(f"content selector is invalid: {selector!r}")
    result: dict[str, Any] = {
        "schema": CONTENT_SCHEMA, "status": "none", "source": "none",
        "capability": canonical, "role": role, "selector": selector,
        "plugin": None, "version": None, "kind": None, "license": None,
        "asset": None, "asset_schema": None, "media_type": None,
        "sha256": None, "digest": None, "bytes": None, "manifest_sha256": None,
        "settings": None, "data": None,
        "considered": [], "skipped": [], "reasons": [],
    }
    refusal = capability_catalog.retirement_reason(canonical)
    if refusal is not None:
        result["reasons"].append(refusal)
        return result
    try:
        state = _load_state(data)
        versions = installed_versions(data)
        candidates = select_candidates(data, canonical)
    except (PluginError, OSError) as exc:
        result["reasons"].append(
            f"plugin registry unavailable: {type(exc).__name__}: {exc}")
        return result
    role_spec = CONTENT_ROLES.get(role) or {}
    expected_capability = role_spec.get("capability")
    if expected_capability and expected_capability != canonical:
        raise PluginError(
            f"content role {role!r} is supplied by capability {expected_capability!r}, "
            f"not {canonical!r}")
    expected_schema = role_spec.get("schema")
    for candidate in candidates:
        plugin_id = candidate["id"]
        record = state["plugins"].get(plugin_id) or {}
        manifest = record.get("manifest") or {}
        row: dict[str, Any] = {"plugin": plugin_id, "version": candidate.get("version"),
                               "kind": manifest.get("kind"),
                               "enabled": bool(candidate.get("enabled")),
                               "eligible": False, "reasons": []}
        result["considered"].append(row)
        problems: list[str] = row["reasons"]
        if not candidate.get("enabled"):
            problems.append("plugin is disabled")
        retirement = capability_catalog.plugin_retirement_reason(plugin_id)
        if retirement:
            problems.append(retirement)
        kind_problem = _content_kind_problem(manifest)
        if kind_problem:
            problems.append(kind_problem)
        try:
            compatibility = check_compatibility(manifest, installed=versions)
        except Exception as exc:  # noqa: BLE001 - a validation failure is ineligibility
            compatibility = {"ok": False, "reasons": [f"{type(exc).__name__}: {exc}"]}
        if not compatibility.get("ok"):
            problems.extend(compatibility.get("reasons") or ["incompatible"])
        if problems:
            result["skipped"].append({"plugin": plugin_id, "version": row["version"],
                                      "reasons": list(problems)})
            continue
        row["eligible"] = True
        if manifest.get("license") not in LICENSE_ALLOWLIST:
            raise ContentPackError(
                f"content pack {plugin_id} licence is not allowed: {manifest.get('license')!r}")
        _disk, manifest_sha256 = _content_installed_manifest(data, plugin_id, record)
        version_dir = _content_version_dir(data, plugin_id, record.get("current"))
        settings = _content_settings(record)
        choice = _content_asset_choice(version_dir, manifest, settings, role, selector)
        if choice is None:
            row["eligible"] = False
            row["reasons"].append(f"pack has no applicable {role} asset")
            result["skipped"].append({"plugin": plugin_id, "version": row["version"],
                                      "reasons": [f"pack has no applicable {role} asset"]})
            continue
        relative, effective_selector, declared = choice
        loaded = load_pack(data, plugin_id, relative)
        if declared and declared.get("sha256") and loaded["sha256"] != declared["sha256"]:
            raise ContentPackError(
                f"content asset digest mismatch for {plugin_id}@{loaded['version']}/"
                f"{loaded['asset']}: declared {declared['sha256']}, computed {loaded['sha256']}")
        declared_schema = (declared or {}).get("schema")
        if expected_schema and declared_schema and declared_schema != expected_schema:
            raise ContentPackError(
                f"content asset schema {declared_schema!r} is not {expected_schema!r} for role "
                f"{role}: {plugin_id}@{loaded['version']}/{loaded['asset']}")
        payload = _content_role_payload(role, plugin_id, loaded, expected_schema)
        result.update({
            "status": "resolved", "source": "plugin",
            "plugin": plugin_id, "version": loaded["version"],
            "kind": loaded["kind"], "license": loaded["license"],
            "asset": loaded["asset"], "asset_schema": expected_schema or declared_schema,
            "media_type": "application/json", "sha256": loaded["sha256"],
            "digest": content_digest(payload), "bytes": loaded["bytes"],
            "manifest_sha256": manifest_sha256, "selector": effective_selector,
            "settings": settings, "data": payload,
        })
        return result
    if not result["reasons"]:
        result["reasons"].append(
            f"no enabled data pack provides a {role} asset for capability {canonical}")
    return result


@_locked_mutation
def configure(data_dir: Path, plugin_id: str, values: dict[str, Any], *,
              force: bool = False) -> dict[str, Any]:
    """Validate and store a plugin's settings values (local state only).

    A key locked with control(locked_settings=...) refuses changes (resending its stored
    value is allowed) with a clear reason;
    force=True is the explicit user override that writes it anyway. Force never bypasses
    manifest validation, so every supplied key must still exist in the settings schema.
    """
    if not isinstance(values, dict):
        raise PluginError("settings values must be an object")
    state = _load_state(data_dir)
    record = state["plugins"].get(plugin_id)
    if not record:
        raise PluginError(f"plugin not installed: {plugin_id}")
    manifest = record.get("manifest") or {}
    properties = ((manifest.get("settings") or {}).get("schema") or {}).get("properties") or {}
    unknown = sorted(set(values) - set(properties))
    if unknown:
        raise PluginError(f"unknown settings: {unknown}")
    stored = record.get("settings") or {}
    # Resending a locked key's stored value is not a change; the UI does so because
    # configure replaces the whole settings object.
    locked = sorted(name for name in set(values) & set(record.get("locked_settings") or [])
                    if name not in stored or type(values[name]) is not type(stored[name])
                    or values[name] != stored[name])
    if locked and not force:
        raise PluginError(f"settings are locked: {locked}; unlock them with control(...) "
                          "or pass force=True")
    clean = {}
    for name, value in values.items():
        clean[name] = _check_value(name, properties.get(name) or {}, value)
    record["settings"] = clean
    _save_state(data_dir, state)
    return {"plugin": plugin_id, "settings": clean}


def compatibility_view(manifest: dict[str, Any], plugin_id: str,
                       installed: dict[str, str] | None = None) -> dict[str, Any]:
    """Read-only compatibility verdict for one installed plugin record.

    The catalog retirement policy (P1) is reported first with its own concrete reason, so a
    retired plugin id or retired declared capability is clearly marked even when the rest of
    the manifest would pass. The remaining reasons come from the shared check_compatibility
    gate that install/update/deploy use, so the plugin centre cannot disagree with them.
    This reads state and the catalog only; nothing is written and no plugin code runs.
    """
    from production import capability_catalog  # local import keeps the registry data-only

    retirement: list[str] = []
    reason = capability_catalog.plugin_retirement_reason(plugin_id)
    if reason:
        retirement.append(reason)
    for capability in manifest.get("capabilities") or []:
        reason = capability_catalog.retirement_reason(capability)
        if reason and reason not in retirement:
            retirement.append(reason)
    try:
        verdict = check_compatibility(manifest, installed=installed)
        checks = list(verdict.get("reasons") or [])
    except Exception as exc:  # noqa: BLE001 - a malformed legacy record is an incompatibility
        checks = [f"{type(exc).__name__}: {exc}"]
    if retirement:
        state = "retired"
    elif checks:
        state = "incompatible"
    else:
        state = "compatible"
    return {"verdict": state,
            "reasons": retirement + [reason for reason in checks if reason not in retirement]}


def list_plugins(data_dir: Path) -> list[dict[str, Any]]:
    """List installed plugins with control state and stored plus effective settings.

    settings is the stored override map, exactly as before (kept for backward
    compatibility). settings_effective additionally layers the manifest schema defaults
    under those overrides so a caller can read what the plugin should actually use, and
    locked_settings is the sorted per-key lock list. Locked/priority/mode keep their
    historical meaning. The additive compatibility key is the current retirement/manifest
    verdict with its concrete reason for the plugin centre; the historical keys are unchanged.
    """
    state = _load_state(data_dir)
    installed = {plugin_id: record.get("current")
                 for plugin_id, record in state["plugins"].items()
                 if isinstance(record.get("current"), str) and record.get("current")}
    rows = []
    for plugin_id, record in sorted(state["plugins"].items()):
        manifest = record.get("manifest") or {}
        settings = _settings_view(record)
        contract = plugin_resources.requirement(plugin_id, manifest)
        rows.append({
            "id": plugin_id,
            "version": record.get("current"),
            "previous": record.get("previous"),
            "enabled": bool(record.get("enabled")),
            "name": manifest.get("name"),
            "kind": manifest.get("kind"),
            "license": manifest.get("license"),
            "author": manifest.get("author"),
            "capabilities": manifest.get("capabilities") or [],
            "permissions": manifest.get("permissions") or {},
            "settings_schema": (manifest.get("settings") or {}).get("schema") or {},
            "settings": settings["overrides"],
            "settings_effective": settings["effective"],
            "locked_settings": settings["locked"],
            "locked": bool(record.get("locked", False)),
            "priority": int(record.get("priority", 0)),
            "mode": record.get("mode") or "auto",
            "sha256": record.get("sha256"),
            "installed_at": record.get("installed_at"),
            # Additive (P3): the last completed dispatch outcome, when one was recorded.
            # A read-only view for the plugin centre; the receipt ledger owns effect claims.
            "last_outcome": record.get("last_outcome"),
            # Additive (P5): retirement/core/contract/platform verdict with concrete reasons.
            "compatibility": compatibility_view(manifest, plugin_id, installed),
            # Additive (G13): the effective resource floor (max of declared and measured),
            # the declared manifest resources, and the full contract with its evidence.
            # "requires" keeps the historical name a recommendation/arbitration caller
            # already reads; it is the effective floor, never a silent zero for a measured
            # engine. A plugin with no declaration and no measured default keeps
            # requires={} plus source="missing" so the gap is visible instead of guessed.
            "requires": ({"vram_gib": contract["vram_gib"]}
                         if contract["vram_gib"] is not None else {}),
            "resources": dict(manifest.get("resources") or {}),
            "resource_contract": contract,
        })
    return rows


def resolve_settings(data_dir: Path, plugin_id: str) -> dict[str, Any]:
    """Pure read of one plugin's settings: defaults, overrides, effective, locks and mode.

    effective applies schema defaults first and stored overrides second, so a configured
    value always wins over a default. locked is the sorted locked setting name list and
    mode the control mode. No state is written, so the result is deterministic.
    """
    state = _load_state(data_dir)
    record = state["plugins"].get(plugin_id)
    if not record:
        raise PluginError(f"plugin not installed: {plugin_id}")
    return _settings_view(record)


@_locked_mutation
def save_settings_snapshot(data_dir: Path, plugin_id: str) -> int:
    """Capture the stored settings and return a monotonic per-plugin snapshot id.

    Ids come from a counter kept in state, so they never repeat even after the oldest
    snapshot is pruned; only the last MAX_SETTINGS_SNAPSHOTS are retained. Saving always
    records a new snapshot; restoring one is the idempotent operation.
    """
    state = _load_state(data_dir)
    record = state["plugins"].get(plugin_id)
    if not record:
        raise PluginError(f"plugin not installed: {plugin_id}")
    snapshots = [item for item in record.get("settings_snapshots") or [] if isinstance(item, dict)]
    snapshot_id = int(record.get("settings_snapshot_seq") or 0) + 1
    snapshots.append({"id": snapshot_id, "settings": dict(record.get("settings") or {}),
                      "created_at": _now()})
    record["settings_snapshot_seq"] = snapshot_id
    record["settings_snapshots"] = snapshots[-MAX_SETTINGS_SNAPSHOTS:]
    _save_state(data_dir, state)
    return snapshot_id


@_locked_mutation
def restore_settings_snapshot(data_dir: Path, plugin_id: str,
                              snapshot_id: int) -> dict[str, Any]:
    """Restore stored settings from a snapshot without touching version, locks or control.

    Restoring is idempotent: the same snapshot always restores the same values and a repeat
    call leaves everything else unchanged. An unknown id, or a plugin with no snapshots at
    all, raises PluginError before any state write.
    """
    if not isinstance(snapshot_id, int) or isinstance(snapshot_id, bool):
        raise PluginError("snapshot_id must be an integer")
    state = _load_state(data_dir)
    record = state["plugins"].get(plugin_id)
    if not record:
        raise PluginError(f"plugin not installed: {plugin_id}")
    snapshots = [item for item in record.get("settings_snapshots") or [] if isinstance(item, dict)]
    match = next((item for item in snapshots if item.get("id") == snapshot_id), None)
    if match is None:
        available = [item.get("id") for item in snapshots]
        raise PluginError(f"settings snapshot {snapshot_id} not found for {plugin_id}; "
                          f"available: {available}")
    record["settings"] = dict(match.get("settings") or {})
    _save_state(data_dir, state)
    return {"plugin": plugin_id, "snapshot": snapshot_id,
            "settings": dict(record["settings"])}


def plugin_entries(data_dir: Path) -> list[dict[str, Any]]:
    """Catalog-shaped rows for enabled plugins; merged into the shared catalog."""
    state = _load_state(data_dir)
    entries = []
    for plugin_id, record in sorted(state["plugins"].items()):
        if not record.get("enabled"):
            continue
        manifest = record.get("manifest") or {}
        i18n = manifest.get("i18n") or {}
        # A retired plugin that is still enabled in an old state stays visible (old receipts
        # readable) but is catalogued as retired with the concrete reason, never as optional.
        from production import capability_catalog  # local import keeps the registry data-only
        retirement = capability_catalog.plugin_retirement_reason(plugin_id)
        limitations = sorted({reason for reason in
                              (capability_catalog.retirement_reason(capability)
                               for capability in manifest.get("capabilities") or [])
                              if reason})
        if retirement:
            limitations.insert(0, retirement)
        floor = plugin_resources.catalog_hardware(plugin_id, manifest)
        entries.append({
            "id": f"plugin.{plugin_id}",
            "name": manifest.get("name") or plugin_id,
            "status": "retired" if (retirement or limitations) else "optional",
            "category": "plugin",
            "purpose": i18n.get("purpose") or "使用者安裝的插件能力。",
            "scenarios": [manifest.get("kind", "plugin")],
            "hardware": floor["hardware"],
            "license": manifest.get("license") or "unknown",
            "deps": [],
            "limits": "；".join(limitations) or "插件；未在本機執行任何插件程式碼。",
            "source": f"plugin:{plugin_id}@{record.get('current')}",
            "version": record.get("current") or "0.0.0",
            "roles": list(manifest.get("capabilities") or []),
            # Measured/declared resource floor instead of the old zero placeholder, so
            # adaptive deployment and the catalogue cannot under-estimate a plugin.
            "hardware_source": floor["hardware_source"],
            "resource_contract": floor["resource_contract"],
            "install": None,
            "detect": None,
            "plugin": {
                "kind": manifest.get("kind"),
                "author": manifest.get("author"),
                "enabled": True,
                "permissions": manifest.get("permissions"),
                "settings": manifest.get("settings"),
            },
        })
    return entries


PLUGIN_TIMEOUT_CEILING_S = 1800.0


def _admit_invocation(plugin_id: str, manifest: dict[str, Any],
                      settings: dict[str, Any] | None) -> dict[str, Any]:
    """Resource preflight before the isolated adapter process starts (G13).

    A plugin whose manifest declares a contract is checked against the live free VRAM (or
    the effective CPU/offload path); a plugin with no declaration falls back to the
    measured floor when it is a known engine, otherwise the decision stays advisory here
    (legacy manifests keep running) while the formal production gate
    (`tools.new_work_production.require_plugins`) fails closed on the same gap. The
    engine's own offload flag is never a waiver; see production/plugin_resources.py.
    """
    contract = plugin_resources.requirement(plugin_id, manifest)
    declared = plugin_resources.declared(manifest)
    cpu_only = str((settings or {}).get("device") or "").lower() == "cpu"
    free_vram_mib = total_vram_mib = None
    if declared["present"] and not cpu_only and (contract["vram_mib"] or 0) > 0:
        from gpu_guard import read_gpu  # local import keeps the registry importable alone
        reading = read_gpu()
        if reading is not None:
            free_vram_mib, total_vram_mib = reading.free_mib, reading.total_mib
    decision = plugin_resources.preflight(
        plugin_id, manifest, free_vram_mib=free_vram_mib,
        total_vram_mib=total_vram_mib, cpu_only=cpu_only,
        allow_missing=not declared["present"],
        allow_unmeasured=not declared["present"] or cpu_only)
    if not decision["ok"]:
        raise PluginError(f"resource preflight refused: {decision['reason']}")
    return decision


def preflight(data_dir: Path, plugin_id: str, *,
              free_vram_mib: int | None = None, total_vram_mib: int | None = None,
              available_ram_mib: int | None = None, cpu_only: bool | None = None,
              offload_to_cpu: bool = False, strict: bool = True) -> dict[str, Any]:
    """Read-only resource preflight for one installed plugin (ls5-plugin-resource-preflight/1).

    The public way for a caller (or an acceptance probe) to see the admission decision
    without starting the plugin: it resolves the effective contract, fills in the live
    free-VRAM reading when the caller did not supply one, and returns the decision dict
    with the measured values in `reading` and the contract evidence in `contract`.
    `strict=True` (the default) fails closed for a missing declaration or an unreadable
    meter; pass readings explicitly to decide a scenario deterministically.
    """
    data = Path(data_dir)
    record = _load_state(data)["plugins"].get(plugin_id)
    if not record:
        raise PluginError(f"plugin not installed: {plugin_id}")
    manifest = record.get("manifest") or {}
    if cpu_only is None:
        effective = _settings_view(record)["effective"]
        cpu_only = str(effective.get("device") or "").lower() == "cpu"
    if free_vram_mib is None and total_vram_mib is None and not cpu_only:
        contract = plugin_resources.requirement(plugin_id, manifest)
        if (contract["vram_mib"] or 0) > 0:
            from gpu_guard import read_gpu  # local import keeps the registry importable alone
            reading = read_gpu()
            if reading is not None:
                free_vram_mib, total_vram_mib = reading.free_mib, reading.total_mib
    return plugin_resources.preflight(
        plugin_id, manifest, free_vram_mib=free_vram_mib,
        total_vram_mib=total_vram_mib, available_ram_mib=available_ram_mib,
        cpu_only=bool(cpu_only), offload_to_cpu=bool(offload_to_cpu),
        allow_missing=not strict, allow_unmeasured=not strict)


def run(data_dir: Path, plugin_id: str, request: dict[str, Any], *,
        timeout: float | None = None) -> dict[str, Any]:
    """Run one request against an installed, enabled capability-adapter plugin.

    The plugin runs in an isolated process (production/plugin_host.py); the core
    receives the response and remains the only writer of formal outcomes.

    Before the host starts, the plugin's resolved settings (schema defaults under the
    configured values, see resolve_settings) are merged under any caller-provided
    settings hints and schema-validated, then passed as request["settings"]. A plugin
    whose settings are invalid fails closed without starting the host.
    """
    if not isinstance(request, dict):
        raise PluginError("request must be an object")
    state = _load_state(data_dir)
    record = state["plugins"].get(plugin_id)
    if not record:
        raise PluginError(f"plugin not installed: {plugin_id}")
    if not record.get("enabled"):
        raise PluginError(f"plugin is disabled: {plugin_id}")
    manifest = record.get("manifest") or {}
    if manifest.get("kind") != "capability-adapter":
        raise PluginError(f"plugin is not executable: {plugin_id}")
    version = record.get("current")
    directory = plugins_root(data_dir) / plugin_id / "versions" / str(version)
    if not directory.is_dir():
        raise PluginError(f"plugin files are missing: {plugin_id}@{version}")
    from production import plugin_host  # local import keeps the registry data-only by default

    stored = resolve_settings(data_dir, plugin_id)["effective"]
    payload = {**request, "settings": _resolved_request_settings(
        plugin_id, manifest, request, stored)}
    _admit_invocation(plugin_id, manifest, payload["settings"])
    limit = timeout if timeout is not None else float((manifest.get("resources") or {}).get("timeout_s") or 60)
    reply = plugin_host.call(directory, payload,
                             timeout=min(float(limit), PLUGIN_TIMEOUT_CEILING_S), manifest=manifest)
    if "output" in manifest and not _matches_output(reply, manifest["output"]):
        raise plugin_host.HostError("adapter reply violates output schema", "protocol_error")
    return reply


INDEX_SCHEMA = "ls5-plugin-index/1"
LICENSE_ALLOWLIST = ("GPL-3.0-only", "GPL-3.0-or-later", "LGPL-3.0-only", "MIT", "Apache-2.0",
                     "BSD-2-Clause", "BSD-3-Clause", "MPL-2.0", "CC-BY-4.0", "CC0-1.0", "OFL-1.1")
PRIVATE_EXTENSIONS = (".blend", ".blend1", ".psd", ".wav", ".flac", ".mp4", ".mov", ".mkv", ".webp",
                      ".key", ".pem", ".pfx", ".p12")
SECRET_MARKERS = ("api_key", "apikey", "secret_key", "password", "access_token", "refresh_token",
                  "-----BEGIN PRIVATE KEY-----")


def load_index(path: Path) -> list[dict[str, Any]]:
    """Read a trusted local plugin index and validate every entry."""
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PluginError(f"plugin index unreadable: {type(exc).__name__}") from exc
    if raw.get("schema") != INDEX_SCHEMA:
        raise PluginError(f"plugin index schema must be {INDEX_SCHEMA}")
    entries = raw.get("entries")
    if not isinstance(entries, list):
        raise PluginError("plugin index entries must be a list")
    clean = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise PluginError("plugin index entry must be an object")
        plugin_id = entry.get("id")
        if not isinstance(plugin_id, str) or not PLUGIN_ID.match(plugin_id):
            raise PluginError("plugin index entry id is invalid")
        digest = entry.get("sha256")
        if not isinstance(digest, str) or not SHA256.match(digest):
            raise PluginError(f"plugin index entry {plugin_id} needs a sha256")
        source = entry.get("source")
        if not isinstance(source, dict) or not isinstance(source.get("path"), str):
            raise PluginError(f"plugin index entry {plugin_id} needs source.path")
        clean.append({"id": plugin_id, "name": entry.get("name") or plugin_id,
                      "version": entry.get("version") or "0.0.0",
                      "kind": entry.get("kind") or "unknown",
                      "license": entry.get("license") or "unknown",
                      "sha256": digest, "source": source["path"]})
    return clean


def index_entry_source(index_path: Path, entry: dict[str, Any]) -> Path:
    """Resolve an index entry's source path, refusing escapes and missing files."""
    index_path = Path(index_path).resolve()
    source = (index_path.parent / entry["source"]).resolve()
    if index_path.parent not in source.parents:
        raise PluginError("index source escapes the index directory")
    if not source.exists():
        raise PluginError(f"index source is missing: {entry['source']}")
    return source


def index_candidates(index_path: Path, plugin_id: str) -> list[dict[str, Any]]:
    """Every index version of one plugin, paired with its validated manifest."""
    index_path = Path(index_path).resolve()
    candidates: list[dict[str, Any]] = []
    for entry in load_index(index_path):
        if entry["id"] != plugin_id:
            continue
        source = index_entry_source(index_path, entry)
        manifest = _peek_manifest(source)
        if manifest["id"] != plugin_id:
            raise PluginError(f"index entry {plugin_id} points at plugin {manifest['id']}")
        candidates.append({"id": plugin_id, "version": manifest["version"], "manifest": manifest,
                           "sha256": entry["sha256"], "source": source})
    return candidates


def install_from_index(data_dir: Path, index_path: Path, plugin_id: str) -> dict[str, Any]:
    """Install one plugin from a trusted index; the archive digest is verified."""
    index_path = Path(index_path).resolve()
    entries = {entry["id"]: entry for entry in load_index(index_path)}
    entry = entries.get(plugin_id)
    if entry is None:
        raise PluginError(f"plugin not in index: {plugin_id}")
    source = index_entry_source(index_path, entry)
    return install(data_dir, source, expected_sha256=entry["sha256"])


SCAFFOLD_README = """# {name}

Generated by py -m production.plugin_registry scaffold.
Fill in author, license and capabilities, then install it from the Studio plugin centre.
"""

SCAFFOLD_ADAPTER = """import json, sys

request = json.loads(sys.stdin.read() or "{{}}")
op = request.get("op")
if op == "health":
    print(json.dumps({{"ok": True, "status": "ready"}}))
else:
    print(json.dumps({{"ok": False, "failure": "not_implemented"}}))
"""


def scaffold(out_dir: Path, plugin_id: str, *, kind: str = "capability-adapter",
             name: str | None = None) -> dict[str, Any]:
    """Write a minimal, valid plugin package that can be installed immediately."""
    if not PLUGIN_ID.match(plugin_id or ""):
        raise PluginError("plugin id must match [a-z0-9][a-z0-9._-]{1,63}")
    if kind not in KINDS:
        raise PluginError(f"kind must be one of {KINDS}")
    target = Path(out_dir)
    if target.exists() and any(target.iterdir()):
        raise PluginError("scaffold target must be absent or empty")
    target.mkdir(parents=True, exist_ok=True)
    display = name or plugin_id
    manifest = {
        "schema": SCHEMA,
        "id": plugin_id,
        "version": "0.1.0",
        "name": display,
        "author": "TODO",
        "license": "GPL-3.0-only",
        "source": {"kind": "local-folder"},
        "kind": kind,
        "compat": {"core_min": "2.0.0"},
        "settings": {"schema": {"type": "object", "properties": {}}},
        "permissions": {"fs": False, "net": False, "exec": kind == "capability-adapter"},
        "capabilities": [],
        "i18n": {"purpose": display},
    }
    if kind == "capability-adapter":
        manifest["entry"] = "adapter.py"
        manifest["protocol"] = "stdin-json/1"
        manifest["resources"] = {"timeout_s": 60}
        manifest["failure_class"] = ["timeout", "nonzero_exit", "protocol_error"]
        (target / "adapter.py").write_text(SCAFFOLD_ADAPTER.format(), encoding="utf-8", newline="\n")
    validate_manifest(manifest)
    (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8", newline="\n")
    (target / "README.md").write_text(SCAFFOLD_README.format(name=display), encoding="utf-8", newline="\n")
    return {"path": str(target), "id": plugin_id, "kind": kind}


def validate_for_distribution(plugin_dir: Path) -> dict[str, Any]:
    """Check a plugin package before it is shared or published.

    Rejects private media, credential material and licences outside the allowlist so a
    public release keeps its licence and private-IP boundary.
    """
    plugin_dir = Path(plugin_dir)
    try:
        manifest = validate_manifest(_read_manifest(plugin_dir))
    except PluginError as exc:
        # A retired/incompatible package is reported as a distribution problem with its
        # concrete refusal reason instead of pretending the package passed.
        return {"ok": False, "id": None, "version": None, "license": None,
                "problems": [str(exc)]}
    problems: list[str] = []
    if manifest["license"] not in LICENSE_ALLOWLIST:
        problems.append(f"licence not allowed for distribution: {manifest['license']}")
    for path in sorted(plugin_dir.rglob("*")):
        if not path.is_file() or path.name == "manifest.json":
            continue
        if path.suffix.lower() in PRIVATE_EXTENSIONS:
            problems.append(f"private asset: {path.relative_to(plugin_dir).as_posix()}")
            continue
        if path.stat().st_size <= 1_000_000 and path.suffix.lower() in {".py", ".json", ".md", ".txt", ".yaml", ".yml"}:
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
            for marker in SECRET_MARKERS:
                if marker in text:
                    problems.append(f"credential marker {marker!r} in {path.relative_to(plugin_dir).as_posix()}")
                    break
    return {"ok": not problems, "id": manifest["id"], "version": manifest["version"],
            "license": manifest["license"], "problems": problems}


def _check_requirements(manifest: dict[str, Any]) -> None:
    """Install/update-time capacity check against the declared/measured resource floor.

    Uses one shared contract resolution (production/plugin_resources.py): the declared
    vram_gib is raised to the measured floor for known engines, so a stale declaration
    cannot pass the check on a host that cannot hold the measured load. A plugin with no
    declaration and no measured default keeps the historical permissive install path; the
    strict fail-closed gate for formal production is require_plugins (new-work).
    """
    requires = manifest.get("requires")
    if requires is not None and not isinstance(requires, dict):
        raise PluginError("manifest requires must be an object")
    contract = plugin_resources.requirement(manifest.get("id"), manifest)
    if contract["source"] == "missing":
        return
    from production.adaptive_deploy import probe_hardware
    try:
        hardware = probe_hardware() or {}
    except Exception:  # noqa: BLE001 - a failed probe is an unverifiable requirement
        hardware = {}
    verdict = plugin_resources.capacity_decision(
        contract, {"vram_gib": hardware.get("vram_gib"),
                   "ram_gib": hardware.get("ram_gib")})
    if not verdict["ok"]:
        raise PluginError("hardware mismatch: " + verdict["reason"])


def _require_dependency_version(dep_id: str, current: Any, specifier: SpecifierSet | None) -> None:
    if specifier is not None and not _satisfies(current, specifier):
        raise PluginError(f"dependency {dep_id} {current} does not satisfy {specifier}")


def _reuse_or_install_deps(data_dir: Path, manifest: dict[str, Any], index_path: Path | None) -> list[str]:
    deps = manifest.get("deps") or []
    if not isinstance(deps, list):
        raise PluginError("manifest deps must be a list")
    state = _load_state(data_dir)
    installed = []
    for dep in deps:
        dep_id = dep.get("id") if isinstance(dep, dict) else dep
        if not isinstance(dep_id, str) or not PLUGIN_ID.match(dep_id):
            raise PluginError("invalid dependency id")
        required = dep.get("version") if isinstance(dep, dict) else None
        specifier = None
        if required is not None:
            specifier = _parse_specifier(required)
            if specifier is None:
                raise PluginError(f"invalid dependency version specifier: {required!r}")
        if dep_id in state["plugins"]:
            _require_dependency_version(dep_id, state["plugins"][dep_id].get("current"), specifier)
            installed.append(dep_id)
            continue
        if index_path is not None:
            install_from_index(data_dir, index_path, dep_id)
            current = _load_state(data_dir)["plugins"].get(dep_id, {}).get("current")
            _require_dependency_version(dep_id, current, specifier)
            installed.append(dep_id)
            continue
        raise PluginError(f"missing dependency: {dep_id}")
    return installed


@_locked_mutation
def deploy(data_dir: Path, *, sources: list[Path] | None = None, ids: list[str] | None = None,
           index_path: Path | None = None, expected_sha256: str | None = None) -> dict[str, Any]:
    """One formal deployment path for local paths, index ids and batch installs.

    Every source and id passes the shared manifest compatibility gate before it is
    installed. Index ids resolve to the newest compatible stable version and may fall
    back to an older compatible version of the same plugin. Dependencies are reused
    when present and filled from the index only when missing; defaults are applied.
    """
    deployed = []
    for source in sources or []:
        manifest = _peek_manifest(Path(source))
        verdict = check_compatibility(manifest, installed=installed_versions(data_dir))
        if not verdict["ok"]:
            raise PluginError("; ".join(verdict["reasons"]))
        deployed.append(install(data_dir, Path(source), expected_sha256=expected_sha256))
    if index_path is not None and ids:
        for plugin_id in ids:
            candidates = index_candidates(Path(index_path), plugin_id)
            if not candidates:
                raise PluginError(f"plugin not in index: {plugin_id}")
            resolution = resolve_candidate(candidates, installed=installed_versions(data_dir))
            entry = resolution["entry"]
            if entry is None:
                raise PluginError(f"no compatible version for {plugin_id}: "
                                  + "; ".join(resolution["reasons"]))
            deployed.append(install(data_dir, entry["source"], expected_sha256=entry["sha256"]))
    for row in deployed:
        state = _load_state(data_dir)
        record = state["plugins"].get(row["plugin"])
        if record is not None:
            manifest = record.get("manifest") or {}
            deps = _reuse_or_install_deps(data_dir, manifest, index_path)
            _check_requirements(manifest)
            record["settings"] = {**_defaults(manifest), **(record.get("settings") or {})}
            _save_state(data_dir, state)
            row["dependencies"] = deps
            row["settings"] = record["settings"]
    return {"installed": deployed, "count": len(deployed)}


def install_url(data_dir: Path, url: str, expected_sha256: str, *,
                downloads: Path | None = None, timeout: float = 600.0) -> dict[str, Any]:
    """Download a plugin ZIP with resume, verify the digest, then install it."""
    if not url.lower().startswith(("https://", "http://")):
        raise PluginError("only http(s) downloads are supported")
    if not isinstance(expected_sha256, str) or not SHA256.match(expected_sha256.lower()):
        raise PluginError("a pinned sha256 is required for downloads")
    expected_sha256 = expected_sha256.lower()
    downloads = downloads or plugins_root(data_dir) / ".downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    target = downloads / (expected_sha256 + ".zip")
    started = 0
    if target.is_file():
        started = target.stat().st_size
    request = urllib.request.Request(url, headers={"Range": f"bytes={started}-"} if started else {})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            if started and response.status != 206:
                started = 0
                target.write_bytes(b"")
            with target.open("ab") as handle:
                while chunk := response.read(1 << 20):
                    handle.write(chunk)
    except (urllib.error.URLError, OSError) as exc:
        raise PluginError(f"download failed: {type(exc).__name__}") from exc
    digest = file_digest(target)
    if digest != expected_sha256:
        target.unlink(missing_ok=True)
        raise PluginError("downloaded archive digest mismatch")
    result = install(data_dir, target, expected_sha256=expected_sha256)
    result["downloaded"] = True
    return result


CACHE_DIRECTORY = ".cache"


def _cleanup_legacy_staging(data_dir: Path) -> None:
    """Reap scratch dirs left by older registry versions; safe while holding the install lock."""
    root = plugins_root(data_dir)
    for name in (".staging", ".stage"):
        shutil.rmtree(root / name, ignore_errors=True)


def _disk_capabilities(data_dir: Path) -> dict[str, float]:
    try:
        usage = shutil.disk_usage(Path(data_dir).anchor or str(data_dir))
    except OSError:
        return {}
    return {"disk_free_gib": round(usage.free / 2 ** 30, 3)}


def _deployment_context(data_dir: Path, context: dict[str, Any] | None) -> dict[str, Any]:
    """Build the deterministic planner context: paths, platform, hardware, installed and cache."""
    data = Path(data_dir)
    values: dict[str, Any] = {
        "data_dir": str(data),
        "platform": current_platform(),
        "hardware": _disk_capabilities(data),
        "installed": installed_versions(data),
        "resource_index": [],
        "cache_dir": str(plugins_root(data) / CACHE_DIRECTORY),
    }
    if context is not None:
        if not isinstance(context, dict):
            raise PluginError("context must be an object")
        values.update({key: value for key, value in context.items() if value is not None})
    return values


def _deploy_root(data_dir: Path, source: Path | None, plugin_id: str | None,
                 index_path: Path | None) -> dict[str, Any]:
    """Resolve the root package once: a local source path, or the newest compatible index entry.

    With a source path the index (when given) only fills the root's plugin dependencies.
    """
    if source is not None:
        path = Path(source)
        manifest = _peek_manifest(path)
        if plugin_id is not None and plugin_id != manifest["id"]:
            raise PluginError(f"source manifest id {manifest['id']} does not match plugin_id {plugin_id}")
        return {"manifest": manifest, "source": path, "sha256": None}
    if plugin_id is None or index_path is None:
        raise PluginError("deployment needs a source path or a plugin id with index_path")
    candidates = index_candidates(Path(index_path), plugin_id)
    if not candidates:
        raise PluginError(f"plugin not in index: {plugin_id}")
    resolution = resolve_candidate(candidates, installed=installed_versions(data_dir))
    entry = resolution["entry"]
    if entry is None:
        raise PluginError(f"no compatible version for {plugin_id}: " + "; ".join(resolution["reasons"]))
    return {"manifest": entry["manifest"], "source": entry["source"], "sha256": entry["sha256"]}


def _step_failure(step: dict[str, Any], exc: Exception) -> PluginError:
    failure = PluginError(f"dependency step {step.get('kind')}:{step.get('id')} failed: {exc}")
    failure.step = {"kind": step.get("kind"), "id": step.get("id")}
    return failure


def _verify_cached_digest(path: Path, sha256: str | None, *, remove_on_mismatch: bool) -> None:
    if not sha256:
        return
    if file_digest(path) == sha256.lower():
        return
    if remove_on_mismatch:
        path.unlink(missing_ok=True)
    raise PluginError(f"artifact digest mismatch: {path.name}")


def _download_cached(url: str, sha256: str, cache_dir: Path, *, timeout: float = 60.0) -> Path:
    """Download one pinned artifact into the cache, resuming a previous partial transfer.

    The transfer lands in <sha256>.part and is renamed to <sha256> only after the digest
    verifies, so an interrupted download can be resumed with an HTTP Range request and a
    corrupt transfer never poisons the cache.
    """
    if not isinstance(url, str) or not url.lower().startswith(("https://", "http://")):
        raise PluginError("only http(s) downloads are supported")
    if not isinstance(sha256, str) or not SHA256.match(sha256.lower()):
        raise PluginError("a pinned sha256 is required for downloads")
    sha256 = sha256.lower()
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / sha256
    partial = cache_dir / (sha256 + ".part")
    if target.is_file():
        if file_digest(target) == sha256:
            return target
        target.unlink()
    started = partial.stat().st_size if partial.is_file() else 0
    request = urllib.request.Request(url, headers={"Range": f"bytes={started}-"} if started else {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if started and getattr(response, "status", 200) != 206:
                started = 0
                partial.unlink(missing_ok=True)
            with partial.open("ab") as handle:
                while chunk := response.read(1 << 20):
                    handle.write(chunk)
    except (urllib.error.URLError, OSError) as exc:
        raise PluginError(f"download failed: {type(exc).__name__}") from exc
    digest = file_digest(partial)
    if digest != sha256:
        partial.unlink(missing_ok=True)
        raise PluginError("downloaded artifact digest mismatch")
    os.replace(partial, target)
    return target


def _deploy_artifacts(plan: dict[str, Any], cache_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """Materialise the non-plugin plan steps: reuse, cache hit, verified local path or pinned download."""
    downloads = {(entry.get("kind"), entry.get("id")): entry
                 for entry in plan.get("downloads") or [] if isinstance(entry, dict)}
    artifacts: list[dict[str, Any]] = []
    reused: list[dict[str, Any]] = []
    for step in plan.get("steps") or []:
        kind, item_id = step.get("kind"), step.get("id")
        if kind == "plugin" or kind == "cloud" or step.get("source") == "cloud":
            continue
        if step.get("reuse"):
            reused.append({"kind": kind, "id": item_id, "source": step.get("source"),
                           "path": step.get("path")})
            continue
        entry = downloads.get((kind, item_id)) or {}
        try:
            if entry.get("source") == "remote":
                path = _download_cached(entry["url"], entry["sha256"], cache_dir)
            elif entry.get("source") == "cache":
                path = Path(entry.get("cache") or step.get("path") or "")
                if not path.is_file():
                    raise PluginError(f"cached artifact is missing: {path}")
                _verify_cached_digest(path, entry.get("sha256"), remove_on_mismatch=True)
            elif entry.get("source") == "local":
                reference = entry.get("ref")
                path = Path(reference) if isinstance(reference, str) and reference else None
                if path is None or not path.exists():
                    raise PluginError(f"local artifact is missing: {reference}")
                _verify_cached_digest(path, entry.get("sha256"), remove_on_mismatch=False)
            else:
                raise PluginError(f"no deployable artifact (source {entry.get('source') or 'unknown'}); "
                                  "registry installs are not automated here")
        except PluginError as exc:
            raise _step_failure(step, exc) from exc
        artifacts.append({"kind": kind, "id": item_id, "source": entry.get("source"),
                          "path": str(path), "sha256": entry.get("sha256")})
    return {"artifacts": artifacts, "reused": reused}


def _install_local_package(data_dir: Path, path: Path, sha256: str | None) -> None:
    if not path.exists():
        raise PluginError(f"local dependency package is missing: {path}")
    expected = sha256 if isinstance(sha256, str) and path.is_file() and path.suffix.lower() == ".zip" else None
    install(data_dir, path, expected_sha256=expected)


def _install_plugin_dependencies(data_dir: Path, plan: dict[str, Any],
                                 index_path: Path | None) -> dict[str, list[str]]:
    """Install plugin-kind steps in plan order: reuse installed, index, or a local plan path."""
    downloads = {(entry.get("kind"), entry.get("id")): entry
                 for entry in plan.get("downloads") or [] if isinstance(entry, dict)}
    installed: list[str] = []
    reused: list[str] = []
    for step in plan.get("steps") or []:
        if step.get("kind") != "plugin":
            continue
        dep_id = step.get("id")
        specifier = _parse_specifier(step["version"]) if step.get("version") else None
        record = _load_state(data_dir)["plugins"].get(dep_id)
        if step.get("reuse"):
            if record is None:
                raise _step_failure(step, PluginError(f"dependency {dep_id} is reported satisfied "
                                                     "but has no state record"))
            _require_dependency_version(dep_id, record.get("current"), specifier)
            reused.append(dep_id)
            continue
        entry = downloads.get(("plugin", dep_id)) or {}
        try:
            if index_path is not None:
                install_from_index(data_dir, Path(index_path), dep_id)
            elif entry.get("source") == "cache" and entry.get("cache"):
                _install_local_package(data_dir, Path(entry["cache"]), entry.get("sha256"))
            elif entry.get("source") == "local" and entry.get("ref"):
                _install_local_package(data_dir, Path(entry["ref"]), entry.get("sha256"))
            else:
                raise PluginError(f"missing dependency: {dep_id} "
                                  "(not in the plugin index and no local source path)")
        except PluginError as exc:
            raise _step_failure(step, exc) from exc
        record = _load_state(data_dir)["plugins"].get(dep_id)
        if record is None:
            raise _step_failure(step, PluginError(f"dependency {dep_id} was not installed under its declared id"))
        _require_dependency_version(dep_id, record.get("current"), specifier)
        installed.append(dep_id)
    return {"installed": installed, "reused": reused}


def _isolate_failed_deploy(data_dir: Path, plugin_id: str, before: dict[str, Any] | None) -> None:
    """Remove a half-deployed root plugin record (or restore the one that predates the attempt)."""
    root = plugins_root(data_dir)
    try:
        state = _load_state(data_dir)
        if before is None:
            if state["plugins"].pop(plugin_id, None) is not None:
                _save_state(data_dir, state)
            shutil.rmtree(root / plugin_id, ignore_errors=True)
        elif state["plugins"].get(plugin_id) != before:
            state["plugins"][plugin_id] = before
            _save_state(data_dir, state)
    except (OSError, PluginError):
        pass


@_locked_mutation
def deploy_with_dependencies(data_dir: Path, *, source: Path | None = None, plugin_id: str | None = None,
                             index_path: Path | None = None,
                             context: dict[str, Any] | None = None) -> dict[str, Any]:
    """One zero-touch deployment: plan, validate, fetch artifacts, install deps, then the root.

    Nothing is written before plugin_deps.validate_plan() accepts the plan. Dependency
    artifacts are reused from the local cache or fetched with a pinned digest; plugin-kind
    deps come from the trusted index when given, otherwise from local source paths in the
    plan, and a missing dependency is refused by name. The root plugin is installed only
    after every dependency step succeeded, and a failure removes its state record (or
    restores the record that existed before the attempt) plus its own staging directory.
    Dependencies that were already installed before the failure are intentionally kept.
    """
    data = Path(data_dir)
    root = _deploy_root(data, source, plugin_id, index_path)
    manifest = root["manifest"]
    root_id = manifest["id"]
    values = _deployment_context(data, context)
    from production import plugin_deps  # local import keeps the registry data-only by default
    try:
        plan = plugin_deps.plan_deployment(manifest, context=values)
        plugin_deps.validate_plan(plan)
    except plugin_deps.PlanError as exc:
        failure = PluginError(f"dependency plan rejected before any write: {exc}")
        failure.step = {"kind": "plan", "id": root_id}
        raise failure from exc
    cache_dir = Path(str(values.get("cache_dir") or plugins_root(data) / CACHE_DIRECTORY))
    cloud = [{"kind": step.get("kind"), "id": step.get("id")}
             for step in plan.get("steps") or [] if step.get("kind") == "cloud"]
    before = _load_state(data)["plugins"].get(root_id)
    try:
        artifacts = _deploy_artifacts(plan, cache_dir)
        dependencies = _install_plugin_dependencies(data, plan, index_path)
        verdict = check_compatibility(manifest, installed=installed_versions(data))
        if not verdict["ok"]:
            raise _step_failure({"kind": "plugin", "id": root_id},
                                PluginError("; ".join(verdict["reasons"])))
        _check_requirements(manifest)
        result = install(data, root["source"], expected_sha256=root["sha256"])
        state = _load_state(data)
        record = state["plugins"].get(root_id)
        if record is None:
            raise PluginError("root plugin state record was not written")
        record["settings"] = {**_defaults(record.get("manifest") or {}), **(record.get("settings") or {})}
        _save_state(data, state)
    except (PluginError, OSError) as exc:
        _isolate_failed_deploy(data, root_id, before)
        if before is None:
            isolation = f"root plugin {root_id} was not installed"
        else:
            isolation = f"root plugin {root_id} keeps its previous installation"
        failure = PluginError(f"{exc}; {isolation}; dependency installs that already completed may "
                              "remain installed")
        failure.step = getattr(exc, "step", {"kind": "plugin", "id": root_id})
        raise failure from exc
    return {"plugin": root_id, "version": result["version"], "previous": result["previous"],
            "enabled": True, "settings": record["settings"],
            "source": "index" if source is None else "local",
            "dependencies": {"installed": dependencies["installed"], "reused": dependencies["reused"],
                             "artifacts": artifacts["artifacts"], "artifact_reuse": artifacts["reused"],
                             "cloud": cloud, "skipped": plan.get("skipped") or []},
            "plan": plan}


@_locked_mutation
def _restore_update(data_dir: Path, plugin_id: str, version: str | None, enabled: bool) -> None:
    """Switch back to the previous version and enabled flag after a failed update."""
    try:
        state = _load_state(data_dir)
        record = state["plugins"].get(plugin_id)
        if (record is not None and version and record.get("current") != version
                and record.get("previous") == version):
            rollback(data_dir, plugin_id)
        state = _load_state(data_dir)
        record = state["plugins"].get(plugin_id)
        if record is not None and bool(record.get("enabled")) != enabled:
            record["enabled"] = enabled
            _save_state(data_dir, state)
    except (OSError, PluginError):
        pass


@_locked_mutation
def update_plugin(data_dir: Path, *, source: Path | None = None, plugin_id: str | None = None,
                  index_path: Path | None = None,
                  expected_sha256: str | None = None) -> dict[str, Any]:
    """Stage a new version, verify it, then switch; a late failure restores the previous version.

    The new package is extracted and validated under its own <data>/plugins/.stage-<uuid>
    directory before the version directory exists, the manifest passes the same gate as deploy(),
    and the previous version (and disabled/enabled state) is kept. When any post-install
    check fails, rollback() puts the previous version back; either way the previous files
    stay on disk.
    """
    data = Path(data_dir)
    if source is not None:
        if index_path is not None:
            raise PluginError("provide either a source path or a plugin id with an index, not both")
        staging_source, digest = Path(source), expected_sha256
        manifest = _peek_manifest(staging_source)
        target_id = manifest["id"]
        if plugin_id is not None and plugin_id != target_id:
            raise PluginError(f"source manifest id {target_id} does not match plugin_id {plugin_id}")
    elif plugin_id is not None and index_path is not None:
        target_id = plugin_id
        candidates = index_candidates(Path(index_path), plugin_id)
        if not candidates:
            raise PluginError(f"plugin not in index: {plugin_id}")
        resolution = resolve_candidate(candidates, installed=installed_versions(data))
        entry = resolution["entry"]
        if entry is None:
            raise PluginError(f"no compatible version for {plugin_id}: " + "; ".join(resolution["reasons"]))
        manifest, staging_source, digest = entry["manifest"], entry["source"], entry["sha256"]
        if expected_sha256 is not None and expected_sha256.lower() != entry["sha256"]:
            raise PluginError("expected_sha256 does not match the index entry")
    else:
        raise PluginError("update needs a source path or a plugin id with index_path")
    record = _load_state(data)["plugins"].get(target_id)
    if record is None:
        raise PluginError(f"plugin not installed: {target_id}")
    before_version = record.get("current")
    before_enabled = bool(record.get("enabled", False))
    before_settings = record.get("settings") or {}
    verdict = check_compatibility(manifest, installed=installed_versions(data))
    if not verdict["ok"]:
        raise PluginError(f"update to {target_id} {manifest['version']} refused: "
                          + "; ".join(verdict["reasons"]))
    try:
        staged_install(data, staging_source, expected_sha256=digest)
        state = _load_state(data)
        record = state["plugins"].get(target_id)
        if (record is None or record.get("current") != manifest["version"]
                or (record.get("manifest") or {}) != manifest):
            raise PluginError(f"installed version does not match the staged manifest "
                              f"{target_id} {manifest['version']}")
        _check_requirements(manifest)
        record["settings"] = {**_defaults(manifest), **before_settings}
        record["enabled"] = before_enabled
        _save_state(data, state)
    except Exception as exc:
        _restore_update(data, target_id, before_version, before_enabled)
        raise PluginError(f"update {target_id} to {manifest['version']} failed: {exc}; "
                          f"restored {before_version}") from exc
    return {"plugin": target_id, "previous": before_version, "version": manifest["version"]}


def catalog_document(data_dir: Path) -> dict[str, Any]:
    return {"schema": "ls5-plugin-catalog/1", "generated_at": _now(),
            "plugins": list_plugins(data_dir), "entries": plugin_entries(data_dir)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="拍板 plugin registry (manifest, lifecycle)")
    parser.add_argument("--data-dir", required=True, type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    install_parser = sub.add_parser("install")
    install_parser.add_argument("--source", required=True, type=Path)
    for name in ("enable", "disable", "remove", "rollback"):
        command = sub.add_parser(name)
        command.add_argument("--id", required=True)
    configure_parser = sub.add_parser("configure")
    configure_parser.add_argument("--id", required=True)
    configure_parser.add_argument("--values", required=True, help="JSON object of settings")
    deploy_parser = sub.add_parser("deploy")
    deploy_parser.add_argument("--source", action="append", type=Path, default=[])
    deploy_parser.add_argument("--index", type=Path, default=None)
    deploy_parser.add_argument("--id", action="append", default=[])
    url_parser = sub.add_parser("download")
    url_parser.add_argument("--url", required=True)
    url_parser.add_argument("--sha256", required=True)
    select_parser = sub.add_parser("select")
    select_parser.add_argument("--capability", required=True)
    index_parser = sub.add_parser("install-index")
    index_parser.add_argument("--index", required=True, type=Path)
    index_parser.add_argument("--id", required=True)
    check_parser = sub.add_parser("check-distribution")
    check_parser.add_argument("--plugin", required=True, type=Path)
    scaffold_parser = sub.add_parser("scaffold")
    scaffold_parser.add_argument("--out", required=True, type=Path)
    scaffold_parser.add_argument("--id", required=True)
    scaffold_parser.add_argument("--kind", default="capability-adapter", choices=KINDS)
    scaffold_parser.add_argument("--name", default=None)
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            result = {"plugins": list_plugins(args.data_dir)}
        elif args.command == "install":
            result = install(args.data_dir, args.source)
        elif args.command in {"enable", "disable"}:
            result = set_enabled(args.data_dir, args.id, args.command == "enable")
        elif args.command == "remove":
            result = remove(args.data_dir, args.id)
        elif args.command == "configure":
            result = configure(args.data_dir, args.id, json.loads(args.values))
        elif args.command == "deploy":
            result = deploy(args.data_dir, sources=args.source, ids=args.id, index_path=args.index)
        elif args.command == "download":
            result = install_url(args.data_dir, args.url, args.sha256)
        elif args.command == "select":
            result = {"capability": args.capability,
                      "plugin": select_plugin(args.data_dir, args.capability)}
        elif args.command == "install-index":
            result = install_from_index(args.data_dir, args.index, args.id)
        elif args.command == "check-distribution":
            result = validate_for_distribution(args.plugin)
        elif args.command == "scaffold":
            result = scaffold(args.out, args.id, kind=args.kind, name=args.name)
        else:
            result = rollback(args.data_dir, args.id)
    except PluginError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
