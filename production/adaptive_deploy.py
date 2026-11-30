"""Adaptive deployment (W12): hardware probe, minimal-effective recommendation and consent-gated downloads.

Three usage modes reuse capabilities that already exist in the repository:

* ``local``  - everything on this machine.
* ``cloud``  - subscription/API providers only; when they already cover the requested quality no local
  model download is requested.
* ``hybrid`` - reuse existing local installs and move only the heavy or missing stages to the cloud.

Downloads are always explicit: nothing is fetched until the user consent is recorded through
``DownloadManager.grant_consent``. Transfers use HTTP Range so a paused transfer resumes at its exact
offset. The state lives under ``<data_dir>/adaptive-deployment/``; the catalog is the single source for
which components exist (``production/capability_catalog.py``).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import sqlite3
import threading
from typing import Any
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from production import capability_catalog

SCHEMA = "ls5-adaptive-deployment-v1"
RECOMMENDATION_SCHEMA = "ls5-adaptive-recommendation-v1"
STATE_SCHEMA = "ls5-adaptive-deployment-state-v1"
CLOUD_SCHEMA = "ls5-cloud-readiness-v1"

CATALOG_PATH = "/api/adaptive-deployment/catalog"
RECOMMEND_PATH = "/api/adaptive-deployment/recommend"
STATE_PATH = "/api/adaptive-deployment/state"
ACTION_PATH = "/api/adaptive-deployment/action"

MODES: tuple[str, ...] = ("local", "cloud", "hybrid")
MODE_LABELS = {"local": "完全本機", "cloud": "完全雲端（訂閱或 API）", "hybrid": "本機與雲端混合"}
MODE_ALIASES = {
    "automated": "local",
    "local_ai": "local",
    "dev_maintenance": "local",
    "hybrid_ai": "hybrid",
    "ai_enhanced": "cloud",
    "agent_ops": "cloud",
}
QUALITY_NEEDS: tuple[str, ...] = ("draft", "standard", "high")
STAGES: tuple[str, ...] = ("pipeline", "image", "video", "voice", "llm", "vision", "asr")
QUALITY_STAGES = {
    "draft": ("pipeline", "image", "video", "voice"),
    "standard": ("pipeline", "image", "video", "voice", "llm"),
    "high": ("pipeline", "image", "video", "voice", "llm", "vision"),
}
# Adaptive stage capabilities come from the single capability catalog (P1). A stage value is
# None when no non-retired capability remains for the mode; the planner reports that stage as
# unsupported instead of putting a retired ComfyUI/VOAI id back into a plan.
LOCAL_STAGE_CAPABILITY = capability_catalog.adaptive_capability_map("local")
CLOUD_STAGE_CAPABILITY = capability_catalog.adaptive_capability_map("cloud")
CLOUD_PROVIDER_FOR = {"image": "gemini", "video": "gemini", "voice": "voai",
                      "llm": "gemini", "vision": "gemini"}
DISK_SAFETY_MARGIN_GIB = 5.0
#: Hardware floors come from the shared capability catalog in whole GiB, while the probe
#: reports *usable* capacity (nvidia-smi / Windows memory) slightly below the nominal part.
#: A floor is met within this grace; without it a nominal 12 GiB card (11.9 GiB usable)
#: reads as "hardware insufficient" while every other fact says the machine is adequate.
FIT_GRACE_GIB = 0.25
FIT_GRACE_RATIO = 0.02
DEFAULT_ALLOWED_HOSTS = frozenset({"huggingface.co", "hf.co", "cdn-lfs.huggingface.co"})
DATA_SUBDIR = "adaptive-deployment"
STATE_FILENAME = "deploy-state.json"
CONFIG_FILENAME = "config.json"
_TERMINAL_FAILURES = frozenset({"FAILED", "CANCELED"})


class DeploymentError(RuntimeError):
    """Deployment failure with a stable machine-readable reason code."""

    reason_code = "DEPLOYMENT_ERROR"

    def __init__(self, message: str = "", *, reason_code: str | None = None):
        super().__init__(message or self.reason_code)
        if reason_code is not None:
            self.reason_code = reason_code


class ConsentRequired(DeploymentError):
    reason_code = "CONSENT_REQUIRED"


class SourceUrlRequired(DeploymentError):
    reason_code = "SOURCE_URL_REQUIRED"


class UnsafeSourceUrl(DeploymentError):
    reason_code = "UNSAFE_SOURCE_URL"


class UnsafeDestination(DeploymentError):
    reason_code = "UNSAFE_DESTINATION"


class UnknownItem(DeploymentError):
    reason_code = "ITEM_NOT_PLANNED"


class DownloadInterrupted(DeploymentError):
    reason_code = "DOWNLOAD_INTERRUPTED"


class ChecksumMismatch(DeploymentError):
    reason_code = "CHECKSUM_MISMATCH"


class StateCorrupt(DeploymentError):
    reason_code = "STATE_CORRUPT"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalise_mode(mode: str) -> str:
    text = str(mode or "").strip().lower()
    if text in MODE_ALIASES:
        return MODE_ALIASES[text]
    if text not in MODES:
        raise ValueError(f"unknown mode: {mode!r} (expected one of {MODES})")
    return text


def normalise_quality(quality_need: str) -> str:
    text = str(quality_need or "standard").strip().lower()
    if text not in QUALITY_NEEDS:
        raise ValueError(f"unknown quality_need: {quality_need!r} (expected one of {QUALITY_NEEDS})")
    return text


# --------------------------------------------------------------------------------------------------
# Lightweight hardware probe (reuses production.control_center.read_resources, degrades gracefully)
# --------------------------------------------------------------------------------------------------


def _backend_state(paths: dict[str, Path]) -> dict[str, bool]:
    try:
        comfy = (paths["comfy_flux"] / "main.py").is_file() or (paths["comfy_h3"] / "main.py").is_file()
    except OSError:
        comfy = False
    return {"cpu": True, "comfyui": comfy, "cloud": True}


def probe_hardware(*, disk_root: Path | None = None) -> dict[str, Any]:
    """Return CPU/RAM/GPU/disk facts. Never raises: unknown parts stay ``None`` and are reported."""
    paths = capability_catalog.resolve_paths()
    errors: list[str] = []
    resources: dict[str, Any] = {}
    try:
        from production.control_center import read_resources  # reused probe, keeps one implementation

        resources = read_resources(disk_root or paths["repo"])
    except Exception as exc:  # noqa: BLE001 - graceful degradation is the contract here
        errors.append(f"resources:{type(exc).__name__}")
    ram_gib: float | None = None
    if resources.get("ram", {}).get("available"):
        ram_gib = round(float(resources["ram"]["total_mib"]) / 1024.0, 1)
    gpu = resources.get("gpu") if isinstance(resources.get("gpu"), dict) else {}
    gpu_available = bool(gpu.get("available"))
    vram_gib = round(float(gpu["vram_total_mib"]) / 1024.0, 1) if gpu_available else 0.0
    disk_free = resources.get("disk", {}).get("free_gib") if isinstance(resources.get("disk"), dict) else None
    backends = _backend_state(paths)
    backends["cuda"] = gpu_available
    cpu_name = None
    try:
        cpu_name = platform.processor() or os.environ.get("PROCESSOR_IDENTIFIER")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"cpu:{type(exc).__name__}")
    return {
        "source": "probe",
        "cpu_count": os.cpu_count(),
        "cpu_name": cpu_name,
        "ram_gib": ram_gib,
        "gpu_name": gpu.get("name") if gpu_available else None,
        "vram_gib": vram_gib,
        "disk_free_gib": float(disk_free) if disk_free is not None else None,
        "disk_root": str(resources.get("disk", {}).get("path") or paths["repo"]),
        "backends": backends,
        "degraded": bool(errors) or ram_gib is None,
        "errors": errors,
    }


def hardware_known(hardware: dict[str, Any] | None) -> bool:
    if not hardware:
        return False
    return hardware.get("ram_gib") is not None or hardware.get("vram_gib") is not None


def hardware_snapshot(hardware: dict[str, Any] | None) -> dict[str, Any] | None:
    """Normalise the single probe snapshot used by both the fit decision and the payload.

    The recommendation must read one snapshot: rounding capacity and flagging backends
    here (before any decision) keeps `status`, `satisfied`, the blocking reasons and
    the hardware facts the UI lists derived from the same values.
    """
    if not isinstance(hardware, dict):
        return None
    snapshot = dict(hardware)
    for field in ("ram_gib", "vram_gib", "disk_free_gib"):
        value = snapshot.get(field)
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            snapshot[field] = None
        else:
            snapshot[field] = round(float(value), 1)
    backends = snapshot.get("backends")
    snapshot["backends"] = {str(name): bool(value) for name, value in backends.items()} \
        if isinstance(backends, dict) else {}
    snapshot["known"] = hardware_known(snapshot)
    return snapshot


def _within_floor(have: float, need: float) -> bool:
    """True when a measured value satisfies a catalog floor within probe precision."""
    grace = max(FIT_GRACE_GIB, float(need) * FIT_GRACE_RATIO)
    return float(have) + grace + 1e-9 >= float(need)


def _fit(capability: dict[str, Any], hardware: dict[str, Any] | None) -> tuple[bool | None, str]:
    """Return (fits, reason). ``None`` means the hardware probe could not prove it."""
    need = set(capability["hardware"]["backends"])
    if "cloud" in need:
        return True, "cloud"
    if not hardware_known(hardware):
        return None, "hardware_unknown"
    have = {name for name, value in (hardware.get("backends") or {}).items() if value}
    missing = sorted(need - have)
    if missing:
        return False, "missing_backend:" + ",".join(missing)
    required_vram = float(capability["hardware"]["vram_gib"])
    vram = hardware.get("vram_gib")
    if required_vram > 0 and vram is not None and not _within_floor(vram, required_vram):
        return False, f"vram_insufficient:{vram}<{required_vram}"
    required_ram = float(capability["hardware"]["ram_gib"])
    ram = hardware.get("ram_gib")
    if ram is not None and not _within_floor(ram, required_ram):
        return False, f"ram_insufficient:{ram}<{required_ram}"
    return True, "fits"


# --------------------------------------------------------------------------------------------------
# Cloud readiness (read-only provider preferences; no key is ever returned)
# --------------------------------------------------------------------------------------------------


def cloud_readiness(db_path: Path | str | None = None) -> dict[str, Any]:
    providers = {name: {"configured": False, "enabled": False, "has_key": False} for name in ("comfy", "gemini", "voai", "openai")}
    result: dict[str, Any] = {"schema": CLOUD_SCHEMA, "available": False, "degraded": False, "providers": providers}
    if db_path is None:
        result["reason"] = "no_provider_settings"
        return result
    path = Path(db_path)
    if not path.is_file():
        result["reason"] = "provider_settings_missing"
        return result
    try:
        uri = f"file:{path.as_posix()}?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=1.5) as conn:
            rows = conn.execute(
                "SELECT provider, enabled, protected_key IS NOT NULL FROM provider_preferences_v1"
            ).fetchall()
        for provider, enabled, has_key in rows:
            if provider in providers:
                providers[provider] = {
                    "configured": bool(enabled) and bool(has_key),
                    "enabled": bool(enabled),
                    "has_key": bool(has_key),
                }
        result["available"] = True
        result["reason"] = "ok"
    except sqlite3.Error as exc:
        result["degraded"] = True
        result["reason"] = f"provider_settings_unreadable:{type(exc).__name__}"
    return result


# --------------------------------------------------------------------------------------------------
# Minimal-effective recommendation
# --------------------------------------------------------------------------------------------------


def _installed_state(installed: dict[str, Any] | None, capability_id: str) -> bool | None:
    if not isinstance(installed, dict):
        return None
    capabilities = installed.get("capabilities")
    if not isinstance(capabilities, dict):
        return None
    record = capabilities.get(capability_id)
    if isinstance(record, dict):
        value = record.get("installed")
        return bool(value) if value is not None else None
    if isinstance(record, bool):
        return record
    return None


def _cloud_configured(cloud: dict[str, Any] | None, provider: str) -> bool:
    if not isinstance(cloud, dict):
        return False
    record = (cloud.get("providers") or {}).get(provider)
    return bool(isinstance(record, dict) and record.get("configured"))


def _install_target_root(target: str, paths: dict[str, Path]) -> Path | None:
    return {"model_root": paths["model_root"], "vision_root": paths["vision_root"], "repo": paths["repo"]}.get(target)


def _download_entry(stage: str, capability: dict[str, Any], *, reason: str) -> dict[str, Any] | None:
    install = capability.get("install")
    if not isinstance(install, dict):
        return None
    entry = {
        "capability_id": capability["id"],
        "name": capability["name"],
        "stage": stage,
        "target": install.get("target", "model_root"),
        "model_subdir": install.get("model_subdir", ""),
        "size_gib": install.get("size_gib"),
        "source_ref": install.get("source_ref"),
        "reason": reason,
        "manual_source_required": True,
        "consent_required": True,
    }
    return entry


def _stage_capability(mode: str, stage: str) -> dict[str, Any] | None:
    """Catalog entry for one adaptive stage, or None when no active capability remains."""
    capability_id = (LOCAL_STAGE_CAPABILITY if mode == "local" else CLOUD_STAGE_CAPABILITY).get(stage)
    if not capability_id:
        return None
    try:
        return capability_catalog.get_capability(capability_id)
    except KeyError:
        return None


def _unsupported_stage(mode: str, stage: str) -> dict[str, Any]:
    """Setup record explaining a stage whose only capabilities are retired (never re-planned)."""
    replaced = (capability_catalog.adaptive_stage_replaced(mode, stage)
                or capability_catalog.adaptive_stage_replaced("local", stage)
                or capability_catalog.adaptive_stage_replaced("cloud", stage))
    retired = [capability_catalog.retirement_reason(capability) or capability
               for capability in replaced]
    message = f"{stage} 階段目前沒有未退役的可用能力；retired 元件不會被放回推薦。"
    if retired:
        message += " 原能力：" + "；".join(retired)
    return {"stage": stage, "provider": None, "capability_id": None,
            "action": "capability_unavailable", "replaced": list(replaced), "message": message}


def _cloud_choice(stage: str, capability: dict[str, Any], cloud: dict[str, Any] | None,
                  provider: str | None, reason: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Cloud assignment plus the provider-authorisation step when the provider is not configured."""
    assignment = {"stage": stage, "capability_id": capability["id"], "provider": "cloud",
                  "provider_id": provider, "reason": reason, "reuse": False}
    if provider is None or _cloud_configured(cloud, provider):
        return assignment, []
    return assignment, [{
        "stage": stage, "provider": provider, "capability_id": capability["id"],
        "action": "enable_and_authorize",
        "message": f"在既有 provider 設定啟用 {provider} 並完成金鑰／額度授權；不需下載本機模型。",
    }]


def _local_assignment(stage: str, capability: dict[str, Any], hardware: dict[str, Any] | None,
                      installed: dict[str, Any] | None
                      ) -> tuple[dict[str, Any] | None, dict[str, Any] | None,
                                 dict[str, Any] | None, dict[str, Any] | None]:
    """Return (assignment, download, unmet, setup) for one local stage."""
    fits, fit_reason = _fit(capability, hardware)
    if fits is False:
        return None, None, {
            "stage": stage,
            "capability_id": capability["id"],
            "reason": fit_reason,
            "message": _fit_message(capability, fit_reason),
        }, None
    installed_state = _installed_state(installed, capability["id"])
    assignment = {
        "stage": stage,
        "capability_id": capability["id"],
        "provider": "local",
        "reason": "既有本機能力" if installed_state else "本機最小有效配置",
        "reuse": installed_state is True,
    }
    download = None
    setup = None
    if installed_state is not True:
        plugin_id = capability.get("plugin")
        if plugin_id:
            # A plugin-provided capability is installed through the existing plugin centre, not
            # through the model download manager; never pretend a model download is required.
            setup = {
                "stage": stage, "provider": "plugin", "plugin": plugin_id,
                "capability_id": capability["id"], "action": "install_plugin",
                "message": (f"{capability['name']} 由插件 {plugin_id} 提供；請在既有插件中心"
                            "安裝／啟用，不需下載模型。"),
            }
        else:
            reason = "安裝狀態未知，需先確認" if installed_state is None else "尚未安裝"
            download = _download_entry(stage, capability, reason=reason)
    if fit_reason == "hardware_unknown":
        assignment["hardware_warning"] = "hardware_unknown"
    return assignment, download, None, setup


def _fit_message(capability: dict[str, Any], fit_reason: str) -> str:
    if fit_reason.startswith("missing_backend:cuda"):
        return f"{capability['name']} 需要支援 CUDA 的 NVIDIA GPU；目前不建議本機執行。"
    if fit_reason.startswith("missing_backend:comfyui"):
        return f"{capability['name']} 需要已安裝的 ComfyUI；目前不建議本機執行。"
    if fit_reason.startswith("vram_insufficient"):
        have, need = fit_reason.split(":", 1)[1].split("<")
        return f"{capability['name']} 需要至少 {need} GiB 顯示記憶體；偵測到 {have} GiB。"
    if fit_reason.startswith("ram_insufficient"):
        _, need_pair = fit_reason.split(":", 1)
        have, need = need_pair.split("<")
        return f"{capability['name']} 需要至少 {need} GiB 記憶體；偵測到 {have} GiB。"
    return f"{capability['name']} 無法在目前硬體成立（{fit_reason}）。"


def _hybrid_assignments(quality_need: str, hardware: dict[str, Any] | None,
                        installed: dict[str, Any] | None, cloud: dict[str, Any] | None) -> dict[str, Any]:
    """Hybrid plan: reuse installed local capabilities, cloud only where an active one exists."""
    stages = QUALITY_STAGES[quality_need]
    assignments: list[dict[str, Any]] = []
    downloads: list[dict[str, Any]] = []
    setup_steps: list[dict[str, Any]] = []
    reuse: list[dict[str, Any]] = []
    unmet: list[dict[str, Any]] = []

    pipeline = _stage_capability("local", "pipeline")
    if pipeline is None:
        setup_steps.append(_unsupported_stage("local", "pipeline"))
    else:
        assignments.append({"stage": "pipeline", "capability_id": pipeline["id"],
                            "provider": "local",
                            "reason": "確定性剪輯與收據在本機執行", "reuse": True})

    def add(assignment: dict[str, Any] | None, download: dict[str, Any] | None,
            setup: dict[str, Any] | None) -> None:
        if assignment is not None:
            assignments.append(assignment)
            if assignment.get("reuse"):
                reuse.append({"capability_id": assignment["capability_id"],
                              "stage": assignment["stage"], "evidence": "既有安裝成果"})
        if download is not None:
            downloads.append(download)
        if setup is not None:
            setup_steps.append(setup)

    for stage in stages:
        if stage == "pipeline":
            continue
        local_capability = _stage_capability("local", stage)
        cloud_capability = (_stage_capability("cloud", stage)
                            if stage in CLOUD_PROVIDER_FOR else None)
        provider = CLOUD_PROVIDER_FOR.get(stage)
        if local_capability is None and cloud_capability is None:
            setup_steps.append(_unsupported_stage("hybrid", stage))
            continue
        if stage == "video":
            # The old hybrid path handed video to retired Comfy Cloud. The Blender plugin is the
            # only active video capability, so hybrid reuses/runs it locally instead.
            if local_capability is None:
                setup_steps.append(_unsupported_stage("hybrid", stage))
                continue
            fits, fit_reason = _fit(local_capability, hardware)
            if fits is False:
                unmet.append({"stage": stage, "capability_id": local_capability["id"],
                              "reason": "cloud_retired_and_local_insufficient",
                              "message": _fit_message(local_capability, fit_reason)})
                continue
            assignment, download, problem, setup = _local_assignment(
                stage, local_capability, hardware, installed)
            if problem is not None:
                unmet.append(problem)
                continue
            add(assignment, download, setup)
            continue
        if stage == "image":
            if local_capability is None:
                if cloud_capability is not None:
                    assignment, steps = _cloud_choice(
                        stage, cloud_capability, cloud, provider,
                        "本機生圖能力已退役，改用已設定的雲端生圖；不下載本機模型")
                    setup_steps.extend(steps)
                    add(assignment, None, None)
                else:
                    setup_steps.append(_unsupported_stage("hybrid", stage))
                continue
            fits, _ = _fit(local_capability, hardware)
            installed_state = _installed_state(installed, local_capability["id"])
            if fits and installed_state is True:
                add({"stage": stage, "capability_id": local_capability["id"],
                     "provider": "local", "reason": "沿用已安裝的本機生圖",
                     "reuse": True}, None, None)
            elif cloud_capability is not None and _cloud_configured(cloud, provider):
                assignment, steps = _cloud_choice(
                    stage, cloud_capability, cloud, provider,
                    "本機生圖尚未就緒，先用已設定的雲端生圖；不下載本機模型")
                setup_steps.extend(steps)
                add(assignment, None, None)
            elif fits is not False:
                assignment, download, problem, setup = _local_assignment(
                    stage, local_capability, hardware, installed)
                if problem is not None:
                    unmet.append(problem)
                else:
                    add(assignment, download, setup)
            else:
                unmet.append({"stage": stage, "capability_id": local_capability["id"],
                              "reason": "cloud_unconfigured_and_local_insufficient",
                              "message": "雲端未設定，且本機硬體不足以生圖；請先設定雲端或改用較低品質需求。"})
            continue
        if stage == "voice":
            if local_capability is None:
                setup_steps.append(_unsupported_stage("hybrid", stage))
                continue
            assignment, download, problem, setup = _local_assignment(
                stage, local_capability, hardware, installed)
            if problem is not None:
                if cloud_capability is not None and _cloud_configured(cloud, provider):
                    assignment, steps = _cloud_choice(
                        stage, cloud_capability, cloud, provider,
                        "本機配音不足以成立，改用已設定的雲端配音；不下載本機模型")
                    setup_steps.extend(steps)
                    add(assignment, None, None)
                else:
                    unmet.append(problem)
                continue
            add(assignment, download, setup)
            continue
        # llm / vision / asr / any remaining stage: local first, then an active cloud capability.
        if local_capability is None:
            if cloud_capability is not None:
                assignment, steps = _cloud_choice(
                    stage, cloud_capability, cloud, provider,
                    "本機能力不存在或已退役，改用已設定的雲端能力；不下載本機模型")
                setup_steps.extend(steps)
                add(assignment, None, None)
            else:
                setup_steps.append(_unsupported_stage("hybrid", stage))
            continue
        assignment, download, problem, setup = _local_assignment(
            stage, local_capability, hardware, installed)
        if problem is not None:
            if cloud_capability is not None and _cloud_configured(cloud, provider):
                assignment, steps = _cloud_choice(
                    stage, cloud_capability, cloud, provider,
                    "本機能力不足，改用已設定的雲端；不下載本機模型")
                setup_steps.extend(steps)
                add(assignment, None, None)
            else:
                unmet.append(problem)
            continue
        if download is not None and cloud_capability is not None and _cloud_configured(cloud, provider):
            # Existing cloud coverage means no local download is forced.
            assignment, steps = _cloud_choice(
                stage, cloud_capability, cloud, provider,
                "雲端已具備此階段能力，不強制下載本機模型")
            setup_steps.extend(steps)
            add(assignment, None, None)
            continue
        add(assignment, download, setup)
    return {"assignments": assignments, "downloads": downloads, "setup_steps": setup_steps,
            "reuse": reuse, "unmet": unmet}




def _public_hardware(hardware: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(hardware, dict):
        return None
    keys = ("source", "cpu_count", "cpu_name", "ram_gib", "gpu_name", "vram_gib",
            "disk_free_gib", "backends", "degraded", "errors")
    return {key: hardware.get(key) for key in keys}


def _recommend(
    mode: str,
    *,
    hardware: dict[str, Any] | None,
    installed: dict[str, Any] | None,
    quality_need: str,
    cloud: dict[str, Any] | None,
) -> dict[str, Any]:
    stages = QUALITY_STAGES[quality_need]
    assignments: list[dict[str, Any]] = []
    downloads: list[dict[str, Any]] = []
    setup_steps: list[dict[str, Any]] = []
    reuse: list[dict[str, Any]] = []
    unmet: list[dict[str, Any]] = []
    reasons: list[str] = []
    warnings: list[str] = []

    if mode == "hybrid":
        hybrid = _hybrid_assignments(quality_need, hardware, installed, cloud)
        assignments = hybrid["assignments"]
        downloads = hybrid["downloads"]
        setup_steps = hybrid["setup_steps"]
        reuse = hybrid["reuse"]
        unmet = hybrid["unmet"]
        reasons.append("混合模式只把最耗資源或本機不足的階段交給雲端，其餘沿用既有本機能力。")
    else:
        for stage in stages:
            capability = _stage_capability(mode, stage)
            if capability is None:
                # The stage's only capabilities are retired: report a setup record, never a
                # retired ComfyUI/VOAI id, and do not invent a download for it.
                setup_steps.append(_unsupported_stage(mode, stage))
                continue
            if mode == "local":
                assignment, download, problem, setup = _local_assignment(
                    stage, capability, hardware, installed)
                if problem is not None:
                    unmet.append(problem)
                    continue
                assignments.append(assignment)
                if download is not None:
                    downloads.append(download)
                if setup is not None:
                    setup_steps.append(setup)
                if assignment.get("reuse"):
                    reuse.append({"capability_id": capability["id"], "stage": stage,
                                  "evidence": "既有安裝成果"})
            else:
                provider = CLOUD_PROVIDER_FOR.get(stage)
                assignment = {"stage": stage, "capability_id": capability["id"],
                              "provider": "cloud", "provider_id": provider,
                              "reason": "雲端已具備此階段能力", "reuse": False}
                if stage == "pipeline":
                    assignment["provider"] = "local"
                    assignment["reason"] = "確定性剪輯與收據在本機執行"
                elif provider is not None and not _cloud_configured(cloud, provider):
                    setup_steps.append({
                        "stage": stage, "provider": provider, "capability_id": capability["id"],
                        "action": "enable_and_authorize",
                        "message": f"在既有 provider 設定啟用 {provider} 並完成金鑰／額度授權；不需下載本機模型。",
                    })
                assignments.append(assignment)
        if mode == "local":
            reasons.append("依硬體、磁碟與運算後端挑選能滿足品質需求的最小本機組合。")
        else:
            reasons.append("雲端方案不下載任何本機模型；只需在既有 provider 設定完成訂閱或 API 授權。")
    if unmet:
        warnings.append("目前硬體或設定無法成立所選模式與品質需求；未建立下載需求。")
    if any(step.get("action") == "capability_unavailable" for step in setup_steps):
        reasons.append("已退役或沒有替代的能力不會放回推薦；缺能力的階段列在 setup_steps。")

    # Optional QC stage: only reported when it is already installed, never forced as a download.
    optional_stages = []
    asr_capability = _stage_capability("local", "asr")
    if asr_capability is not None:
        asr_installed = _installed_state(installed, asr_capability["id"])
        if asr_capability["id"] not in {item["capability_id"] for item in assignments}:
            optional_stages.append({
                "stage": "asr",
                "capability_id": asr_capability["id"],
                "installed": asr_installed,
                "message": "語音回讀 QC 屬輔助；已安裝才使用，不列入必要下載。",
            })

    total_download_gib = round(sum(float(item["size_gib"] or 0) for item in downloads), 2)
    disk_blocked = False
    disk_warning = ""
    free_gib = (hardware or {}).get("disk_free_gib")
    if downloads and free_gib is not None and total_download_gib + DISK_SAFETY_MARGIN_GIB > float(free_gib):
        disk_blocked = True
        disk_warning = (
            f"磁碟可用空間 {float(free_gib):.1f} GiB 不足以下載所需 {total_download_gib:.1f} GiB 與安全餘量；請先清理或改用雲端方案。"
        )
        warnings.append(disk_warning)

    blocked_by: list[str] = []
    if unmet:
        blocked_by.append("hardware" if not all("hardware_unknown" in item["reason"] for item in unmet) else "hardware_unknown")
    if disk_blocked:
        blocked_by.append("disk")
    if setup_steps:
        blocked_by.append("cloud_setup")
    if any(step.get("action") == "capability_unavailable" for step in setup_steps):
        blocked_by.append("capability")
    if downloads:
        blocked_by.append("consent_download")

    if unmet:
        status = "hardware_unknown" if all("hardware_unknown" in item["reason"] for item in unmet) else "hardware_insufficient"
    elif mode != "cloud" and not hardware_known(hardware):
        status = "hardware_unknown"
        blocked_by.insert(0, "hardware_unknown")
    elif disk_blocked:
        status = "disk_insufficient"
    elif setup_steps:
        status = "setup_required"
    elif downloads:
        status = "download_required"
    else:
        status = "ready"
    satisfied = status == "ready"
    local_models_required = mode != "cloud" and any(item["provider"] == "local" and item["stage"] != "pipeline"
                                                    for item in assignments)
    paid_required = any(item["provider"] == "cloud" for item in assignments)
    cost_status = "SUBSCRIPTION_OR_METERED" if paid_required else "FREE_LOCAL"

    if not hardware_known(hardware):
        warnings.append("硬體偵測不完整；本機是否成立需使用者再確認，系統不會自動下載。")
    if downloads:
        warnings.append("下載前需明確同意；同意前不會建立連線或寫入模型檔。")
    if mode == "cloud" and not setup_steps:
        reasons.append("雲端已具完整能力，最小有效配置不含任何本機大模型。")

    # Single decision record: status, blocking codes and the user-readable reasons all
    # come from the snapshot above. A blocked status always carries at least one reason,
    # so the UI can never show "hardware insufficient" without explaining why.
    blocking_reasons = [str(item.get("message") or item.get("reason") or "") for item in unmet]
    if mode != "cloud" and not hardware_known(hardware):
        blocking_reasons.append("硬體偵測不完整；本機是否成立需使用者再確認，系統不會自動下載。")
    if disk_blocked:
        blocking_reasons.append(disk_warning)
    blocking_reasons = [reason for reason in dict.fromkeys(blocking_reasons) if reason]
    if status in {"hardware_insufficient", "hardware_unknown", "disk_insufficient"} and not blocking_reasons:
        blocking_reasons.append("所選配置無法在目前硬體成立；系統不會自動下載。")
    decision = {
        "status": status,
        "satisfied": satisfied,
        "hardware_known": hardware_known(hardware),
        "blocked_by": list(blocked_by),
        "blocking_reasons": blocking_reasons,
    }

    recommendation: dict[str, Any] = {
        "schema": RECOMMENDATION_SCHEMA,
        "catalog_schema": capability_catalog.CATALOG_SCHEMA,
        "mode": mode,
        "mode_label": MODE_LABELS[mode],
        "quality_need": quality_need,
        "status": status,
        "satisfied": satisfied,
        "decision": decision,
        "minimal_effective_config": assignments,
        "stage_plan": {item["stage"]: {"provider": item["provider"], "capability_id": item["capability_id"]}
                       for item in assignments},
        "optional_stages": optional_stages,
        "local_models_required": local_models_required,
        "downloads_required": downloads,
        "download_total_gib": total_download_gib,
        "reuse_existing": reuse,
        "setup_steps": setup_steps,
        "unmet": unmet,
        "paid_required": paid_required,
        "cost_status": cost_status,
        "blocked_by": blocked_by,
        "reasons": reasons,
        "warnings": warnings,
        "hardware": _public_hardware(hardware),
        "hardware_known": hardware_known(hardware),
        "model_path_policy": "LS5_MODEL_DIR 或 ls5_paths.MODEL_ROOT（共用模型目錄；不下載到專案內）",
        "catalog_counts": capability_catalog.catalog_summary()["counts"],
        "alternative": None,
    }
    return recommendation




def _alternative_summary(mode: str, quality_need: str, hardware: dict[str, Any] | None,
                         installed: dict[str, Any] | None, cloud: dict[str, Any] | None,
                         exclude: str) -> dict[str, Any] | None:
    order = ["hybrid", "cloud", "local"]
    for candidate in order:
        if candidate == exclude:
            continue
        try:
            plan = _recommend(candidate, hardware=hardware, installed=installed,
                              quality_need=quality_need, cloud=cloud)
        except (ValueError, KeyError):
            continue
        if plan["unmet"] or plan["status"] in {"hardware_insufficient", "hardware_unknown", "disk_insufficient"}:
            continue
        return {
            "mode": candidate,
            "mode_label": MODE_LABELS[candidate],
            "status": plan["status"],
            "satisfied": plan["satisfied"],
            "local_models_required": plan["local_models_required"],
            "download_total_gib": plan["download_total_gib"],
            "setup_steps": len(plan["setup_steps"]),
            "why": "此模式可在目前硬體與設定下成立，且不下載本機大模型" if candidate == "cloud"
            else "此模式可在目前硬體與設定下成立。",
        }
    return None


def recommend(
    mode: str,
    *,
    hardware: dict[str, Any] | None = None,
    installed: dict[str, Any] | None = None,
    quality_need: str = "standard",
    cloud: dict[str, Any] | None = None,
    _depth: int = 0,
) -> dict[str, Any]:
    """Return the minimal effective configuration for one usage mode and quality need."""
    normalised_mode = normalise_mode(mode)
    normalised_quality = normalise_quality(quality_need)
    # One snapshot: normalise the probe once, then derive every decision and every
    # displayed fact from it so status and hardware facts cannot contradict.
    snapshot = hardware_snapshot(hardware)
    plan = _recommend(normalised_mode, hardware=snapshot, installed=installed,
                      quality_need=normalised_quality, cloud=cloud)
    unresolved = plan["status"] in {"hardware_insufficient", "hardware_unknown", "disk_insufficient"}
    if _depth == 0 and (unresolved or (not plan["hardware_known"] and plan["mode"] != "cloud")):
        plan["alternative"] = _alternative_summary(
            normalised_mode, normalised_quality, hardware=hardware, installed=installed,
            cloud=cloud, exclude=normalised_mode,
        )
    return plan


# --------------------------------------------------------------------------------------------------
# Consent-gated download manager with HTTP Range resume and persistent state
# --------------------------------------------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _redact_url(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.hostname or ''}{parsed.path}"


class DownloadManager:
    """Explicit-consent downloads that reuse the shared model root and resume with HTTP Range."""

    def __init__(
        self,
        data_dir: Path | str,
        *,
        model_root: Path | str | None = None,
        vision_root: Path | str | None = None,
        allowed_hosts: set[str] | frozenset[str] | None = None,
        chunk_bytes: int = 65536,
        timeout: float = 30.0,
        opener=None,
    ):
        paths = capability_catalog.resolve_paths()
        self.data_dir = Path(data_dir)
        self.model_root = Path(model_root) if model_root is not None else paths["model_root"]
        self.vision_root = Path(vision_root) if vision_root is not None else paths["vision_root"]
        self.allowed_hosts = frozenset(allowed_hosts if allowed_hosts is not None else DEFAULT_ALLOWED_HOSTS)
        self.chunk_bytes = max(1024, int(chunk_bytes))
        self.timeout = float(timeout)
        self._opener = opener
        self._lock = threading.RLock()
        self.state_dir = self.data_dir / DATA_SUBDIR
        self.state_path = self.state_dir / STATE_FILENAME
        self.config_path = self.state_dir / CONFIG_FILENAME

    # -- state ------------------------------------------------------------------------------------
    def _default_state(self) -> dict[str, Any]:
        return {
            "schema": STATE_SCHEMA,
            "revision": 0,
            "consent": {"granted_at": None, "items": [], "plan_sha256": None, "scope": None},
            "items": {},
            "config": None,
            "updated_at": None,
        }

    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.is_file():
            return self._default_state()
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StateCorrupt(f"deployment state unreadable: {type(exc).__name__}") from exc
        if not isinstance(state, dict) or state.get("schema") != STATE_SCHEMA:
            raise StateCorrupt("deployment state schema mismatch")
        state.setdefault("items", {})
        state.setdefault("consent", {"granted_at": None, "items": [], "plan_sha256": None, "scope": None})
        return state

    def _save_state(self, state: dict[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        state["revision"] = int(state.get("revision", 0)) + 1
        state["updated_at"] = _now_iso()
        body = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        temporary = self.state_path.with_suffix(".json.tmp")
        temporary.write_text(body, encoding="utf-8", newline="\n")
        os.replace(temporary, self.state_path)

    # -- plan and consent -------------------------------------------------------------------------
    def _normalise_item(self, raw: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise DeploymentError("item must be an object")
        capability_id = str(raw.get("capability_id") or "").strip()
        if not capability_id:
            raise DeploymentError("capability_id is required", reason_code="INVALID_ITEM")
        try:
            capability = capability_catalog.get_capability(capability_id)
        except KeyError as exc:
            raise DeploymentError(f"unknown capability: {capability_id}", reason_code="UNKNOWN_CAPABILITY") from exc
        url = str(raw.get("url") or "").strip()
        if not url:
            raise SourceUrlRequired("下載項目需要來源 URL（僅允許既有授權來源）")
        parsed = urlparse(url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            raise UnsafeSourceUrl("只接受 https 來源 URL")
        if parsed.hostname not in self.allowed_hosts:
            raise UnsafeSourceUrl(f"來源主機未在允許清單：{parsed.hostname}")
        install = capability.get("install") if isinstance(capability.get("install"), dict) else {}
        target = str(raw.get("target") or install.get("target") or "model_root")
        base = {"model_root": self.model_root, "vision_root": self.vision_root, "repo": capability_catalog.ROOT}.get(target)
        if base is None:
            raise UnsafeDestination(f"不支援的安裝位置：{target}")
        dest_relpath = str(raw.get("dest_relpath") or "").strip()
        if not dest_relpath:
            raise UnsafeDestination("dest_relpath 必須是相對於共用根目錄的檔名")
        relative = Path(dest_relpath)
        if relative.is_absolute() or ".." in relative.parts:
            raise UnsafeDestination("dest_relpath 不得是絕對路徑或含 ..")
        base_resolved = base.resolve()
        dest = (base_resolved / relative).resolve()
        if not dest.is_relative_to(base_resolved):
            raise UnsafeDestination("dest_relpath 超出允許的根目錄")
        size_bytes = raw.get("size_bytes")
        if size_bytes is not None and (not isinstance(size_bytes, int) or size_bytes < 0):
            raise DeploymentError("size_bytes 必須是非負整數", reason_code="INVALID_ITEM")
        expected_sha = raw.get("sha256")
        if expected_sha is not None and (not isinstance(expected_sha, str) or len(expected_sha) != 64):
            raise DeploymentError("sha256 必須是 64 字元十六進位", reason_code="INVALID_ITEM")
        return {
            "capability_id": capability_id,
            "name": capability["name"],
            "url": url,
            "target": target,
            "dest_relpath": relative.as_posix(),
            "dest": str(dest),
            "total_bytes": size_bytes,
            "expected_sha256": expected_sha,
        }

    def _consent_items(self, state: dict[str, Any]) -> list[str]:
        consent = state.get("consent") or {}
        return [str(item) for item in consent.get("items") or []]

    def grant_consent(self, items: list[dict[str, Any]], *, mode: str | None = None,
                      quality_need: str | None = None) -> dict[str, Any]:
        """Record explicit user consent for a concrete download plan. Performs no network access."""
        if not isinstance(items, list) or not items:
            raise DeploymentError("同意清單不可為空", reason_code="INVALID_CONSENT")
        normalised = [self._normalise_item(item) for item in items]
        with self._lock:
            state = self._load_state()
            for item in normalised:
                existing = state["items"].get(item["capability_id"]) or {}
                if existing.get("status") == "DONE" and Path(existing.get("dest", "")).is_file():
                    continue
                state["items"][item["capability_id"]] = {
                    **item,
                    "status": "PLANNED",
                    "bytes_done": 0,
                    "sha256_actual": None,
                    "error": None,
                    "updated_at": _now_iso(),
                }
            plan_sha = sha256(json.dumps(
                sorted((item["capability_id"], item["url"], item["dest_relpath"]) for item in normalised)
            ).encode("utf-8")).hexdigest()
            state["consent"] = {
                "granted_at": _now_iso(),
                "items": sorted({item["capability_id"] for item in normalised}),
                "plan_sha256": plan_sha,
                "scope": "explicit_user_confirmation",
                "mode": normalise_mode(mode) if mode else None,
                "quality_need": normalise_quality(quality_need) if quality_need else None,
            }
            self._save_state(state)
            return self.public_state()

    def revoke_consent(self) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
            state["consent"] = {"granted_at": None, "items": [], "plan_sha256": None, "scope": None}
            self._save_state(state)
            return self.public_state()

    def _require_consent(self, state: dict[str, Any], capability_id: str) -> None:
        if capability_id not in self._consent_items(state):
            raise ConsentRequired("尚未取得使用者同意，未建立任何下載連線。")

    def _item_paths(self, item: dict[str, Any]) -> tuple[Path, Path]:
        dest = Path(item["dest"])
        return dest, dest.with_name(dest.name + ".part")

    # -- downloads --------------------------------------------------------------------------------
    def _open(self, request: Request):
        opener = self._opener or urlopen
        return opener(request, timeout=self.timeout)

    def download(self, capability_id: str, *, max_bytes: int | None = None) -> dict[str, Any]:
        """Fetch (or resume) one consented item. ``max_bytes`` bounds this call for cooperative pause."""
        if max_bytes is not None and (not isinstance(max_bytes, int) or max_bytes < 1):
            raise DeploymentError("max_bytes 必須是正整數", reason_code="INVALID_ITEM")
        with self._lock:
            state = self._load_state()
            self._require_consent(state, capability_id)
            item = state["items"].get(capability_id)
            if item is None:
                raise UnknownItem(f"未在同意清單中的下載項目：{capability_id}")
            dest, part = self._item_paths(item)
            if item.get("status") == "DONE" and dest.is_file():
                return self._item_public(state, capability_id, reused=True)
            dest.parent.mkdir(parents=True, exist_ok=True)
            total = item.get("total_bytes")
            expected_sha = item.get("expected_sha256")
            if dest.is_file():
                size = dest.stat().st_size
                if (total is None and expected_sha is None) or (total is not None and size == total):
                    item["status"] = "DONE"
                    item["bytes_done"] = size
                    item["sha256_actual"] = _sha256_file(dest)
                    item["updated_at"] = _now_iso()
                    self._save_state(state)
                    return self._item_public(state, capability_id, reused=True)
            offset = part.stat().st_size if part.is_file() else 0
            if total is not None and offset > total:
                part.unlink(missing_ok=True)
                offset = 0
            if total is not None and total > 0 and offset == total:
                self._finalise(state, item, part, dest)
                return self._item_public(state, capability_id, reused=False)
            headers = {"Range": f"bytes={offset}-"} if offset else {}
            item["status"] = "DOWNLOADING"
            item["error"] = None
            item["updated_at"] = _now_iso()
            self._save_state(state)
            try:
                request = Request(item["url"], headers=headers, method="GET")
                with self._open(request) as response:
                    status = getattr(response, "status", None) or response.getcode()
                    if offset and status != 206:
                        offset = 0
                        part.unlink(missing_ok=True)
                    content_range = response.headers.get("Content-Range") if response.headers else None
                    content_length = response.headers.get("Content-Length") if response.headers else None
                    if total is None:
                        if content_range and "/" in content_range:
                            try:
                                total = int(content_range.rsplit("/", 1)[1])
                            except ValueError:
                                total = None
                        elif content_length is not None:
                            try:
                                total = int(content_length) + offset
                            except ValueError:
                                total = None
                        item["total_bytes"] = total
                    written = 0
                    with part.open("ab" if offset else "wb") as stream:
                        while True:
                            if max_bytes is not None and written >= max_bytes:
                                break
                            size = self.chunk_bytes if max_bytes is None else min(self.chunk_bytes, max_bytes - written)
                            block = response.read(size)
                            if not block:
                                break
                            stream.write(block)
                            written += len(block)
                    offset += written
                    item["bytes_done"] = offset
                    if total is not None and offset >= total:
                        self._finalise(state, item, part, dest)
                        return self._item_public(state, capability_id, reused=False)
                    item["status"] = "IN_PROGRESS" if max_bytes is not None else "PAUSED"
                    item["updated_at"] = _now_iso()
                    self._save_state(state)
                    return self._item_public(state, capability_id, reused=False)
            except DownloadInterrupted:
                raise
            except (OSError, URLError) as exc:
                item["status"] = "PAUSED"
                item["error"] = f"{type(exc).__name__}"
                item["bytes_done"] = part.stat().st_size if part.is_file() else 0
                item["updated_at"] = _now_iso()
                self._save_state(state)
                raise DownloadInterrupted(f"下載中斷，可續傳：{type(exc).__name__}") from exc

    def _finalise(self, state: dict[str, Any], item: dict[str, Any], part: Path, dest: Path) -> None:
        if not part.is_file():
            raise DownloadInterrupted("找不到部分下載檔，無法完成。")
        actual = _sha256_file(part)
        expected = item.get("expected_sha256")
        if expected and actual.lower() != expected.lower():
            item["status"] = "FAILED"
            item["sha256_actual"] = actual
            item["error"] = "CHECKSUM_MISMATCH"
            item["updated_at"] = _now_iso()
            self._save_state(state)
            raise ChecksumMismatch("下載內容雜湊不符，已保留部分檔供檢查。")
        os.replace(part, dest)
        item["status"] = "DONE"
        item["bytes_done"] = dest.stat().st_size
        item["sha256_actual"] = actual
        item["error"] = None
        item["updated_at"] = _now_iso()
        self._save_state(state)

    def pause(self, capability_id: str) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
            item = state["items"].get(capability_id)
            if item is None:
                raise UnknownItem(f"未知的下載項目：{capability_id}")
            if item.get("status") not in _TERMINAL_FAILURES and item.get("status") != "DONE":
                item["status"] = "PAUSED"
                item["updated_at"] = _now_iso()
                self._save_state(state)
            return self._item_public(state, capability_id, reused=False)

    def cancel(self, capability_id: str, *, purge: bool = True) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
            item = state["items"].get(capability_id)
            if item is None:
                raise UnknownItem(f"未知的下載項目：{capability_id}")
            if item.get("status") == "DONE":
                return self._item_public(state, capability_id, reused=True)
            dest, part = self._item_paths(item)
            if purge:
                part.unlink(missing_ok=True)
            item["status"] = "CANCELED"
            item["bytes_done"] = 0
            item["error"] = None
            item["updated_at"] = _now_iso()
            state["consent"]["items"] = [value for value in self._consent_items(state) if value != capability_id]
            self._save_state(state)
            return self._item_public(state, capability_id, reused=False)

    # -- configuration ----------------------------------------------------------------------------
    def apply_config(self, mode: str, *, quality_need: str | None = None,
                     routing: dict[str, str] | None = None) -> dict[str, Any]:
        """Persist the chosen deployment mode. Provider keys and paid settings stay in the existing provider settings."""
        normalised_mode = normalise_mode(mode)
        normalised_quality = normalise_quality(quality_need or "standard")
        clean_routing: dict[str, str] = {}
        if routing is not None:
            if not isinstance(routing, dict):
                raise DeploymentError("routing 必須是物件", reason_code="INVALID_CONFIG")
            for stage, provider in routing.items():
                if stage not in STAGES:
                    raise DeploymentError(f"未知階段：{stage}", reason_code="INVALID_CONFIG")
                clean_routing[str(stage)] = str(provider)
        with self._lock:
            state = self._load_state()
            config = {
                "schema": SCHEMA,
                "mode": normalised_mode,
                "mode_label": MODE_LABELS[normalised_mode],
                "quality_need": normalised_quality,
                "routing": clean_routing,
                "consent_items": self._consent_items(state),
                "applied_at": _now_iso(),
                "formal_settings_untouched": True,
            }
            state["config"] = config
            self._save_state(state)
            self.state_dir.mkdir(parents=True, exist_ok=True)
            self.config_path.write_text(
                json.dumps(config, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8", newline="\n",
            )
            return self.public_state()

    # -- public views -----------------------------------------------------------------------------
    def _item_public(self, state: dict[str, Any], capability_id: str, *, reused: bool) -> dict[str, Any]:
        item = state["items"].get(capability_id) or {}
        dest = Path(item.get("dest", ""))
        return {
            "schema": STATE_SCHEMA,
            "capability_id": capability_id,
            "status": item.get("status"),
            "bytes_done": item.get("bytes_done"),
            "total_bytes": item.get("total_bytes"),
            "sha256": item.get("sha256_actual"),
            "target": item.get("target"),
            "filename": dest.name if str(dest) else None,
            "url_host": (urlparse(item.get("url", "")).hostname or None),
            "error": item.get("error"),
            "reused": reused,
            "consent": self._consent_public(state),
        }

    def _consent_public(self, state: dict[str, Any]) -> dict[str, Any]:
        consent = state.get("consent") or {}
        return {
            "granted": bool(consent.get("items")),
            "granted_at": consent.get("granted_at"),
            "items": list(consent.get("items") or []),
            "plan_sha256": consent.get("plan_sha256"),
            "scope": consent.get("scope"),
        }

    def public_state(self) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
            items = []
            for capability_id in sorted(state["items"]):
                item = state["items"][capability_id]
                dest = Path(item.get("dest", ""))
                items.append({
                    "capability_id": capability_id,
                    "status": item.get("status"),
                    "bytes_done": item.get("bytes_done"),
                    "total_bytes": item.get("total_bytes"),
                    "sha256": item.get("sha256_actual"),
                    "target": item.get("target"),
                    "filename": dest.name if str(dest) else None,
                    "url_host": (urlparse(item.get("url", "")).hostname or None),
                    "error": item.get("error"),
                    "updated_at": item.get("updated_at"),
                })
            return {
                "schema": STATE_SCHEMA,
                "revision": state.get("revision", 0),
                "consent": self._consent_public(state),
                "items": items,
                "config": state.get("config"),
                "model_root_configured": bool(str(self.model_root)),
            }


# --------------------------------------------------------------------------------------------------
# HTTP payload helpers used by studio.py
# --------------------------------------------------------------------------------------------------


def catalog_payload(data_dir: Path | str | None = None) -> dict[str, Any]:
    """Shared capability catalog, plus enabled data plugins when a data dir is given."""
    document = capability_catalog.web_document()
    if data_dir is None:
        return document
    from production import plugin_registry  # optional module: core works without plugins

    plugin_doc = plugin_registry.catalog_document(Path(data_dir))
    merged = dict(document)
    merged["capabilities"] = [*document.get("capabilities", []), *plugin_doc["entries"]]
    merged["plugins"] = plugin_doc["plugins"]
    counts = dict(document.get("counts") or {})
    counts["total"] = len(merged["capabilities"])
    counts["plugins"] = len(plugin_doc["plugins"])
    merged["counts"] = counts
    return merged


def recommend_payload(
    mode: str,
    *,
    quality_need: str = "standard",
    hardware: dict[str, Any] | None = None,
    installed: dict[str, Any] | None = None,
    cloud: dict[str, Any] | None = None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    resolved_hardware = hardware if hardware is not None else probe_hardware()
    resolved_installed = installed if installed is not None else capability_catalog.installed_report()
    resolved_cloud = cloud if cloud is not None else cloud_readiness(db_path)
    return recommend(
        mode,
        hardware=resolved_hardware,
        installed=resolved_installed,
        quality_need=quality_need,
        cloud=resolved_cloud,
    )


def state_payload(data_dir: Path | str) -> dict[str, Any]:
    return DownloadManager(data_dir).public_state()


def action_payload(data_dir: Path | str, body: dict[str, Any]) -> dict[str, Any]:
    """Handle one deployment action. Downloads happen only after an explicit consent action."""
    if not isinstance(body, dict):
        raise DeploymentError("請求必須是 JSON 物件", reason_code="INVALID_ACTION")
    action = str(body.get("action") or "").strip().lower()
    manager = DownloadManager(data_dir)
    mode = body.get("mode")
    quality_need = body.get("quality_need")
    if action == "consent":
        items = body.get("items")
        if not isinstance(items, list):
            raise DeploymentError("consent 需要 items 陣列", reason_code="INVALID_CONSENT")
        state = manager.grant_consent(items, mode=mode, quality_need=quality_need)
        return {"ok": True, "action": action, "consent": state["consent"], "state": state}
    if action in {"download", "resume"}:
        capability_ids = body.get("capability_ids")
        if capability_ids is None and body.get("capability_id"):
            capability_ids = [body["capability_id"]]
        if not isinstance(capability_ids, list) or not capability_ids:
            raise DeploymentError("download 需要 capability_ids", reason_code="INVALID_ACTION")
        max_bytes = body.get("max_bytes")
        results = []
        for capability_id in capability_ids:
            results.append(manager.download(str(capability_id), max_bytes=max_bytes))
        return {"ok": True, "action": action, "items": results, "state": manager.public_state()}
    if action == "pause":
        capability_id = str(body.get("capability_id") or "")
        if not capability_id:
            raise DeploymentError("pause 需要 capability_id", reason_code="INVALID_ACTION")
        return {"ok": True, "action": action, "item": manager.pause(capability_id), "state": manager.public_state()}
    if action == "cancel":
        capability_id = str(body.get("capability_id") or "")
        if not capability_id:
            raise DeploymentError("cancel 需要 capability_id", reason_code="INVALID_ACTION")
        return {"ok": True, "action": action,
                "item": manager.cancel(capability_id, purge=bool(body.get("purge", True))),
                "state": manager.public_state()}
    if action == "revoke_consent":
        return {"ok": True, "action": action, "state": manager.revoke_consent()}
    if action == "apply":
        if not mode:
            raise DeploymentError("apply 需要 mode", reason_code="INVALID_ACTION")
        return {"ok": True, "action": action,
                "state": manager.apply_config(str(mode), quality_need=quality_need,
                                              routing=body.get("routing"))}
    raise DeploymentError(f"未知動作：{action or '(empty)'}", reason_code="UNKNOWN_ACTION")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LS5 adaptive deployment (W12)")
    parser.add_argument("--data-dir", type=Path, default=Path(".local") / "trial-data")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("catalog", help="print the shared capability catalog summary")
    recommend_parser = sub.add_parser("recommend", help="print a minimal-effective recommendation")
    recommend_parser.add_argument("--mode", required=True, choices=(*MODES, *MODE_ALIASES))
    recommend_parser.add_argument("--quality", default="standard", choices=QUALITY_NEEDS)
    recommend_parser.add_argument("--db", type=Path, default=None, help="read-only provider settings database")
    sub.add_parser("state", help="print the persisted deployment state")
    download_parser = sub.add_parser("download", help="consented download of one concrete file")
    download_parser.add_argument("--capability-id", required=True)
    download_parser.add_argument("--url", required=True)
    download_parser.add_argument("--dest-relpath", required=True)
    download_parser.add_argument("--size-bytes", type=int, default=None)
    download_parser.add_argument("--sha256", default=None)
    download_parser.add_argument("--consent", action="store_true", help="explicitly confirm the download")
    download_parser.add_argument("--max-bytes", type=int, default=None)
    args = parser.parse_args(argv)
    if args.command == "catalog":
        print(json.dumps(capability_catalog.catalog_summary(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "recommend":
        plan = recommend_payload(args.mode, quality_need=args.quality, db_path=args.db)
        print(json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    if args.command == "state":
        print(json.dumps(state_payload(args.data_dir), ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    if args.command == "download":
        if not args.consent:
            print(json.dumps({"reason": ConsentRequired.reason_code,
                              "message": "未提供 --consent，未建立任何下載。"}, ensure_ascii=False))
            return 2
        manager = DownloadManager(args.data_dir)
        manager.grant_consent([{
            "capability_id": args.capability_id,
            "url": args.url,
            "dest_relpath": args.dest_relpath,
            "size_bytes": args.size_bytes,
            "sha256": args.sha256,
        }])
        print(json.dumps(manager.download(args.capability_id, max_bytes=args.max_bytes),
                         ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
