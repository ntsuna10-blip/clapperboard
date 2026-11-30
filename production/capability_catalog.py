"""Single shared capability catalog for adaptive deployment (W12), onboarding (W10) and the technical wiki (W13).

The data is derived from inventories and entry points that already exist in this repository, so no
second catalog is created: `production/skill_contracts.json`, `production/provider_hub.py`,
`production/comfy_workflow_studio.py`, `production/adaptive_router.py`, `production/control_center.py`
and the modules under `production/`.

Status vocabulary is fixed. Research prototypes and isolated candidates can never be `formal`.
Machine paths are resolved through the existing settings/resolvers (`ls5_paths.MODEL_ROOT` or
`LS5_MODEL_DIR`, `LS5_VISION_DIR`, `LS5_COMFY_DESKTOP_DIR`); nothing here pins a developer machine.

P1 (2026-11-30) adds the single capability-identity layer: aliases, direction/input/output kinds,
stage tables and a read-only resolver from capability -> eligible enabled plugin candidates
(`resolve_capability`/`resolve_stage`). P2 (2026-11-30) adds `discover`: an ordered candidate chain
for a stage/capability list/role built on the same resolver, with a selected decision, skip
reasons, a dispatch fallback chain and P0 identity reporting. The raw plugin manifest fields are
untouched; the plugin registry is always read, never written here, and retirement is reported
with a concrete reason.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
from typing import Any

import ls5_paths

CATALOG_SCHEMA = "ls5-capability-catalog-v1"
REPO_VERSION = "2.0.2"
STATUSES: tuple[str, ...] = (
    "formal",
    "optional",
    "experimental",
    "not_integrated",
    "retired",
    "incompatible",
)
REQUIRED_FIELDS: tuple[str, ...] = (
    "id",
    "name",
    "status",
    "category",
    "purpose",
    "scenarios",
    "hardware",
    "license",
    "deps",
    "limits",
    "source",
    "version",
)
HARDWARE_FIELDS: tuple[str, ...] = ("ram_gib", "vram_gib", "disk_gib", "backends")
#: Direction vocabulary for the identity layer (read-only normalisation, additive to entries).
DIRECTIONS: tuple[str, ...] = ("produce", "consume", "transform", "control")
#: A capability in one of these states is never installed, selected, planned or recommended again.
RETIRED_STATUSES: tuple[str, ...] = ("retired", "incompatible")
RESOLUTION_SCHEMA = "ls5-capability-resolution-v1"
#: Deterministic discovery (P2): ordered candidates + fallback chain on top of the resolver.
DISCOVERY_SCHEMA = "ls5-capability-discovery-v1"
#: Historical or manifest-side capability ids -> the canonical catalog id. Aliases are read-only:
#: the raw id a line/receipt recorded stays in that receipt, it is only normalised during lookup.
CAPABILITY_ALIASES: dict[str, str] = {
    # The installed ASR adapter manifest declares the short id; the catalog has always used _local.
    "asr.faster_whisper": "asr.faster_whisper_local",
    # Pre-428e20e formal route and the old combo test used the h3 name; the catalog id is fasth3.
    "gen.comfy_h3_video": "gen.comfy_fasth3_video",
}
#: Plugins retired by policy even when their old manifest declares an unknown capability id.
RETIRED_PLUGIN_IDS: dict[str, str] = {
    "engine.comfyui": "插件 engine.comfyui 已退役（ComfyUI 引擎）；不可重新安裝、選用或推薦。",
    # 2026-11-30: assistant.llama-cpp / llama.cpp restored by user; old retirement revoked.
}
ROOT = Path(__file__).resolve().parent.parent


def shared_root(name: str) -> Path:
    """Locate a machine-level directory that worktrees do not carry.

    Worktrees are checked out below the shared work root, so .tools and .runtime
    live beside the main checkout, not inside each worktree. Walk up from this
    file until the directory exists; fall back to ROOT / name so a packaged
    install, where the directory sits inside the app, still wins.
    """
    override = os.environ.get("LS5_" + name.strip(".").upper() + "_DIR")
    if override:
        return Path(override)
    for base in (ROOT, *ROOT.parents):
        candidate = base / name
        try:
            if candidate.is_dir():
                return candidate
        except OSError:
            continue
    return ROOT / name


def resolve_paths() -> dict[str, Path]:
    """Resolve machine paths through existing settings; never pin a developer device or folder."""
    return {
        "repo": ROOT,
        "model_root": Path(os.environ.get("LS5_MODEL_DIR") or ls5_paths.MODEL_ROOT),
        "vision_root": Path(os.environ.get("LS5_VISION_DIR") or shared_root(".runtime") / "ls4-vision"),
        "comfy_flux": Path(
            os.environ.get("LS5_COMFY_FLUX_DIR")
            or shared_root(".tools") / "comfyui-v0.45.0-ls4-ee34406"
        ),
        "comfy_h3": Path(
            os.environ.get("LS5_COMFY_DESKTOP_DIR")
            or Path.home() / "AppData" / "Local" / "Comfy-Desktop" / "ComfyUI-Installs" / "ComfyUI" / "ComfyUI"
        ),
    }


def _entry(
    *,
    id: str,
    name: str,
    status: str,
    category: str,
    purpose: str,
    scenarios: tuple[str, ...],
    hardware: tuple[float, float, float, tuple[str, ...]],
    license: str,
    deps: tuple[str, ...],
    limits: str,
    source: str,
    version: str,
    roles: tuple[str, ...] = (),
    detect: tuple[str, str] | None = None,
    install: dict[str, Any] | None = None,
    hardware_source: str = "baseline",
    manifest: dict[str, Any] | None = None,
    direction: str | None = None,
    inputs: tuple[str, ...] = (),
    outputs: tuple[str, ...] = (),
    core_min: str = "0.0.0",
    plugin: str | None = None,
) -> dict[str, Any]:
    ram_gib, vram_gib, disk_gib, backends = hardware
    entry: dict[str, Any] = {
        "id": id,
        "name": name,
        "status": status,
        "category": category,
        "purpose": purpose,
        "scenarios": list(scenarios),
        "hardware": {
            "ram_gib": ram_gib,
            "vram_gib": vram_gib,
            "disk_gib": disk_gib,
            "backends": list(backends),
        },
        "license": license,
        "deps": list(deps),
        "limits": limits,
        "source": source,
        "version": version,
        "roles": list(roles),
        "hardware_source": hardware_source,
        "install": install,
        "detect": list(detect) if detect is not None else None,
        # Optional plugin manifest: a capability can be declared as a versioned plugin
        # without moving it out of the core catalog (2026-11-29 plugin architecture).
        "manifest": manifest,
    }
    # Identity metadata is additive: entries written before P1 stay readable, and the
    # resolver/identity view supplies defaults instead of forcing every row to restate them.
    if direction is not None:
        if direction not in DIRECTIONS:
            raise ValueError(f"{id}: invalid direction {direction!r}")
        entry["direction"] = direction
    if inputs:
        entry["inputs"] = list(inputs)
    if outputs:
        entry["outputs"] = list(outputs)
    if core_min != "0.0.0":
        entry["core_min"] = core_min
    if plugin is not None:
        entry["plugin"] = plugin
    return entry


_GPL = "GPL-3.0-only"
_MODEL_LICENSE = "上游模型授權（見 LS5.md 與 docs/asset-recovery；本機單副本）"
_CLOUD_LICENSE = "服務商條款（訂閱或按量計費）"

# fmt: off
_ENTRIES: tuple[dict[str, Any], ...] = (
    # ---- formal: wired into existing entry points -------------------------------------------------
    _entry(
        id="core.deterministic_pipeline", name="確定性製片管線（Python／FFmpeg／SQLite）",
        status="formal", category="pipeline", roles=("pipeline",),
        purpose="以既有排程、派送、剪輯與收據完成日常製片，不需生成模型。",
        scenarios=("無 GPU 也能剪輯與收據", "既有素材重剪", "自動排程批次"),
        hardware=(4, 0, 2, ("cpu",)),
        license=_GPL, deps=("Python 3.14", "FFmpeg 9.0.2", "SQLite"),
        limits="只組合既有或已生成的素材；不自行生圖生影。",
        source="production/auto_producer.py + production/film_pipeline.py + production/assemble_story_cut.py",
        version=REPO_VERSION, detect=("repo", "production/auto_producer.py"),
        hardware_source="minimal",
    ),
    _entry(
        id="gen.comfy_flux3_image", name="本機 ComfyUI Flux3 品質生圖",
        status="retired", category="generation", roles=("image",),
        purpose="本機 GPU 生成與補拍角色與背景參考圖。",
        scenarios=("角色參考圖", "背景補拍", "分鏡首幀"),
        hardware=(32, 12, 30, ("cuda", "comfyui")),
        license=_MODEL_LICENSE, deps=("ComfyUI 0.45.0", "NVIDIA GPU + CUDA", "Flux3 權重"),
        limits="需 GPU 與已核准工作流；雲端不可安裝本機自訂節點。已退役（ComfyUI）；本機生圖改由 npr.illustration（NPR 插畫）與 blender.npr-scene（Blender 場景）插件取代。",
        source="production/comfy_local_exec.py（ComfyUI 0.45.0 品質工作流）",
        version="0.45.0", detect=("comfy_flux", "main.py"),
        manifest={
            "schema": "ls5-plugin/1",
            "author": "LS5 core",
            "source": {"kind": "built-in", "path": "production/comfy_local_exec.py"},
            "settings": {"schema": {"type": "object", "properties": {
                "steps": {"type": "integer", "default": 50},
                "cfg": {"type": "number", "default": 3.5},
            }}},
            "permissions": {"fs": True, "net": False, "exec": True},
            "lifecycle": {"installed": True, "enabled": True, "kind": "capability-adapter"},
        },
        install={"target": "model_root", "model_subdir": "", "size_gib": 30,
                 "source_ref": "development/IMAGE_MODEL_SELECTION_20261119.md"},
    ),
    _entry(
        id="gen.comfy_fasth3_video", name="本機 ComfyUI FastH3 生影",
        status="retired", category="generation", roles=("video",),
        purpose="本機 GPU 生成鏡頭影片，含首尾幀與參考條件。",
        scenarios=("單鏡生影", "補拍", "首尾幀控制"),
        hardware=(32, 12, 45, ("cuda", "comfyui")),
        license=_MODEL_LICENSE, deps=("ComfyUI 0.46.0", "NVIDIA GPU + CUDA", "H3 權重與 LoRA"),
        limits="需 GPU 與已核准工作流；長鏡需分段。已退役（ComfyUI）；本機生影改由 blender.npr-scene（Blender 場景）與 npr.illustration（NPR 插畫）插件取代。",
        source="production/comfy_local_exec.py + comfy_h3.py（ComfyUI 0.46.0）",
        version="0.46.0", detect=("comfy_h3", "main.py"),
        install={"target": "model_root", "model_subdir": "", "size_gib": 45,
                 "source_ref": "development/FILM_PIPELINE.md"},
    ),
    _entry(
        id="voice.voxcpm2_local", name="本機 VoxCPM2 配音",
        status="formal", category="generation", roles=("voice",),
        purpose="以已採用聲線在本機批次合成台詞。",
        scenarios=("日常集數配音", "台詞重配", "聲線比對"),
        hardware=(16, 8, 6, ("cuda",)),
        license=_MODEL_LICENSE, deps=("VoxCPM2 權重", "vox-native-tts 環境"),
        limits="只用已採用且授權的聲線；不使用未授權聲音。",
        source="production/local_voice_exec.py + production/queue_voice.py",
        version="VoxCPM2", detect=("model_root", "VoxCPM2"),
        install={"target": "model_root", "model_subdir": "VoxCPM2", "size_gib": 6,
                 "source_ref": "https://openbmb.cn/docs/en/guides/voxcpm/voxcpm-2"},
    ),
    _entry(
        id="asr.faster_whisper_local", name="本機 faster-whisper 語音辨識",
        status="formal", category="analysis", roles=("asr",),
        purpose="本機 CPU 辨識配音與 QC 台詞，不送雲端。",
        scenarios=("配音回讀 QC", "字幕時間軸核對"),
        hardware=(8, 0, 1, ("cpu",)),
        license="MIT（程式）／模型上游授權", deps=("faster-whisper 權重（.tools 內釘版本）",),
        limits="小模型；只做 QC 輔助，不作最終字幕權威。",
        source="production/queue_voice.py + production/last_day_audio_scan.py",
        version="revision 536b0662", detect=("repo", ".tools/faster-whisper-small/536b0662742c02347bc0e980a01041f333bce120"),
        install={"target": "repo", "model_subdir": ".tools/faster-whisper-small", "size_gib": 1,
                 "source_ref": "requirements-lock.txt"},
    ),
    _entry(
        id="script.qwen35_4b_local", name="本機 Qwen3.5-4B 文字模型（可選）",
        status="optional", category="generation", roles=("llm",),
        purpose="本機產生分鏡文字、字幕草稿與語意整理。",
        scenarios=("字幕草稿", "分鏡文字", "提詞整理"),
        hardware=(8, 0, 3, ("cpu",)),
        license=_MODEL_LICENSE, deps=("llama-server（.runtime）", "Qwen3.5-4B Q4_K_M GGUF"),
        limits="4B 等級本地文字模型；llama.cpp 已於 2026-11-30 恢復為正式可選本地推論引擎，可接入正式創作入口；長篇與高難度創作仍可切換更強模型。語音與字幕辨識由 asr.faster-whisper 負責。",
        source="production/auto_subtitles.py + ls5_paths.MODEL_ROOT",
        version="Qwen3.5-4B Q4_K_M",
        detect=("model_root", "Qwen3.5-4B-Q4_K_M.gguf"),
        install={"target": "model_root", "model_subdir": "Qwen3.5-4B-Q4_K_M.gguf", "size_gib": 3,
                 "source_ref": "development/FILM_PIPELINE.md"},
        hardware_source="installed_estimate",
    ),
    _entry(
        id="vision.gemma4_e4b_local", name="本機 Gemma 4 E4B 視覺審查",
        status="retired", category="analysis", roles=("vision",),
        purpose="本機檢查關鍵影格與成片畫面，不把影像送出本機。",
        scenarios=("關鍵影格審查", "成片抽幀檢查", "參考圖比對"),
        hardware=(16, 0, 7, ("cpu",)),
        license=_MODEL_LICENSE, deps=("llama-server（.runtime/ls4-vision）", "Gemma 4 E4B Q4_K_M + 投影器"),
        limits="審查輔助；最終採用仍須人工或既有驗片入口。此能力保留退役狀態（非 llama.cpp 引擎禁令）；llama.cpp 已恢復為正式可選本地推論引擎，文字模型與 assistant 已可用。",
        source="local_vision_review.py + ls5_paths.VISION_ROOT",
        version="gemma-4-E4B-it-Q4_K_M",
        detect=("vision_root", "gemma-4-e4b/gemma-4-E4B-it-Q4_K_M.gguf"),
        install={"target": "vision_root", "model_subdir": "gemma-4-e4b", "size_gib": 7,
                 "source_ref": "development/LOCAL_VISION_REVIEW.md"},
        hardware_source="installed_estimate",
    ),
    _entry(
        id="ops.managed_scheduler", name="受管排程與暫停續跑",
        status="formal", category="operations", roles=("ops",),
        purpose="夜間排程、暫停、續跑與對帳，維持單一寫入者。",
        scenarios=("每日批次", "斷線續跑", "排程暫停"),
        hardware=(2, 0, 1, ("cpu",)),
        license=_GPL, deps=("SQLite receipts",),
        limits="不改系統排程；僅操作既有排程入口。",
        source="production/managed_scheduler.py", version=REPO_VERSION,
        detect=("repo", "production/managed_scheduler.py"), hardware_source="minimal",
    ),
    _entry(
        id="ops.auto_producer", name="自動製片作業佇列",
        status="formal", category="operations", roles=("ops",),
        purpose="建立與推進製片作業、收據與失敗分類。",
        scenarios=("一鍵產片", "階段重試", "失敗隔離"),
        hardware=(4, 0, 2, ("cpu",)),
        license=_GPL, deps=("SQLite receipts", "FFmpeg"),
        limits="作業需既有資料根與素材；不改正式資料格式。",
        source="production/auto_producer.py", version=REPO_VERSION,
        detect=("repo", "production/auto_producer.py"), hardware_source="minimal",
    ),
    _entry(
        id="ops.control_center", name="控制中心（唯讀優先）",
        status="formal", category="operations", roles=("ops",),
        purpose="讀取服務、資源、版本與日誌狀態。",
        scenarios=("服務狀態", "資源餘量", "版本核對"),
        hardware=(2, 0, 1, ("cpu",)),
        license=_GPL, deps=("既有服務入口",),
        limits="讀取為主；變更動作需明確授權。",
        source="production/control_center.py", version=REPO_VERSION,
        detect=("repo", "production/control_center.py"), hardware_source="minimal",
    ),
    _entry(
        id="ops.disk_manager", name="磁碟空間與封存管理",
        status="formal", category="operations", roles=("ops",),
        purpose="檢查空間、安全封存與還原檔案，避免模型重複佔用。",
        scenarios=("空間不足", "封存備份", "模型單副本核對"),
        hardware=(2, 0, 1, ("cpu",)),
        license=_GPL, deps=("ffmpeg 環境",),
        limits="大型模型只保留單一實體副本；不刪未授權資料。",
        source="production/disk_manager.py", version=REPO_VERSION,
        detect=("repo", "production/disk_manager.py"), hardware_source="minimal",
    ),
    _entry(
        id="ops.issue_knowledge_base", name="失敗知識庫與 L0 自癒",
        status="formal", category="operations", roles=("ops",),
        purpose="把歷史失敗轉為確定性檢查與有限重試。",
        scenarios=("已知錯誤快速修復", "重試上限控管"),
        hardware=(2, 0, 1, ("cpu",)),
        license=_GPL, deps=("SQLite receipts", "production/failure_codes.py"),
        limits="只處理已記錄的失敗類型；未知錯誤仍需人工。",
        source="production/issue_knowledge_base.py", version=REPO_VERSION,
        detect=("repo", "production/issue_knowledge_base.py"), hardware_source="minimal",
    ),
    _entry(
        id="ops.adaptive_router", name="生成階段靜態路由與額度",
        status="formal", category="operations", roles=("ops",),
        purpose="以確定性規則選本機或雲端階段，並保留額度帳。",
        scenarios=("階段選路", "每日額度", "LoRA 相容檢查"),
        hardware=(2, 0, 1, ("cpu",)),
        license=_GPL, deps=("SQLite receipts", "production/comfy_workflow_studio.py"),
        limits="不自行購買或提高雲端額度；付費需既有授權。",
        source="production/adaptive_router.py", version=REPO_VERSION,
        detect=("repo", "production/adaptive_router.py"), hardware_source="minimal",
    ),
    _entry(
        id="ops.comfy_workflow_studio", name="Comfy 工作流版本與相容性檢查",
        status="formal", category="operations", roles=("ops",),
        purpose="管理工作流版本、節點相容性與成本估算。",
        scenarios=("工作流版本比對", "雲端相容性預檢", "成本估算"),
        hardware=(2, 0, 1, ("cpu",)),
        license=_GPL, deps=("SQLite receipts",),
        limits="不相容的節點或目標會被拒絕，不強制送出。",
        source="production/comfy_workflow_studio.py", version=REPO_VERSION,
        detect=("repo", "production/comfy_workflow_studio.py"), hardware_source="minimal",
    ),
    _entry(
        id="skills.story_contracts", name="故事與剪輯技能契約",
        status="formal", category="operations", roles=("ops",),
        purpose="固定剪輯節拍、字幕與音樂等成品契約。",
        scenarios=("逐鏡節奏", "雙語字幕長度", "音樂峰值"),
        hardware=(2, 0, 1, ("cpu",)),
        license=_GPL, deps=("production/skill_contracts.json",),
        limits="契約是規則資料；不替代實際驗片。",
        source="production/skill_rules.py + production/skill_contracts.json", version=REPO_VERSION,
        detect=("repo", "production/skill_contracts.json"), hardware_source="minimal",
    ),
    _entry(
        id="assemble.segment_cache", name="片段快取與重用",
        status="formal", category="operations", roles=("ops",),
        purpose="以雜湊重用既有片段，避免重工與重複生成。",
        scenarios=("重剪重用", "補拍比較", "收據核對"),
        hardware=(2, 0, 2, ("cpu",)),
        license=_GPL, deps=("FFmpeg", "SQLite"),
        limits="只重用雜湊相符的片段；不猜測替代素材。",
        source="production/segment_cache.py", version=REPO_VERSION,
        detect=("repo", "production/segment_cache.py"), hardware_source="minimal",
    ),
    # ---- optional: shipped but off by default, requires user account/authorization or a special pipeline ----
    _entry(
        id="cloud.voai_tts", name="VOAI 雲端配音",
        status="retired", category="cloud", roles=("voice",),
        purpose="以雲端聲線補足本機無法涵蓋的語氣或音色。",
        scenarios=("雲端配音", "本機無 GPU 時出聲", "聲線試音"),
        hardware=(0, 0, 0, ("cloud",)),
        license=_CLOUD_LICENSE, deps=("VOAI API Key（DPAPI 儲存）", "點數額度"),
        limits="按點數計費；每集上限 500 點；只用已授權台詞與聲線。已退役（voai）；本機配音改由 voice.voxcpm2（本機 TTS）插件取代。",
        source="voai.py + production/provider_hub.py + provider_settings.py",
        version="provider-hub v2", detect=("cloud", "voai"),
    ),
    _entry(
        id="cloud.comfy_cloud", name="Comfy Cloud 雲端生圖生影",
        status="retired", category="cloud", roles=("image", "video"),
        purpose="不需本機 GPU 的雲端生成與合作夥伴節點。",
        scenarios=("無 GPU 生影", "夥伴節點高階生成", "本機不足時補拍"),
        hardware=(0, 0, 0, ("cloud",)),
        license=_CLOUD_LICENSE, deps=("Comfy Cloud 訂閱或點數", "provider 設定"),
        limits="不能安裝任意第三方自訂節點；需在既有檔案庫是付費授權。已退役（ComfyUI）；生成改由 npr.illustration（NPR 插畫）與 blender.npr-scene（Blender 場景）插件取代。",
        source="production/comfy_workflow_studio.py（prepare_cloud_submission）+ production/provider_hub.py",
        version="cloud api v2", detect=("cloud", "comfy"),
    ),
    _entry(
        id="cloud.gemini_media", name="Gemini 雲端多模態與生圖音樂",
        status="optional", category="cloud", roles=("llm", "image", "vision", "music"),
        purpose="雲端補充文字、影像審查、生圖與背景音樂。",
        scenarios=("雲端審片建議", "雲端生圖", "背景音樂"),
        hardware=(0, 0, 0, ("cloud",)),
        license=_CLOUD_LICENSE, deps=("Gemini API Key", "付費確認"),
        limits="按量計費；music_enabled 預設關閉；需明確付費授權。",
        source="production/gemini_media_adapters.py + production/provider_hub.py",
        version="gemini media adapters", detect=("cloud", "gemini"),
    ),
    _entry(
        id="publish.youtube", name="YouTube 發布",
        status="optional", category="publishing", roles=("publish",),
        purpose="在既有授權下上傳與排程發布成片。",
        scenarios=("成片發布", "排程上架"),
        hardware=(0, 0, 0, ("cloud",)),
        license=_CLOUD_LICENSE, deps=("OAuth 憑證",),
        limits="預設關閉；發布屬正式授權動作，需既有核准。",
        source="production/youtube_publisher.py", version=REPO_VERSION,
        detect=("repo", "production/youtube_publisher.py"),
    ),
    _entry(
        id="voice.moss_tts_local", name="本機 MOSS TTS（特定舊片流程）",
        status="optional", category="generation", roles=("voice",),
        purpose="特定舊片與試音的替換聲線，非常態預設。",
        scenarios=("舊片續作配音", "試音對照"),
        hardware=(24, 12, 20, ("cuda",)),
        license=_MODEL_LICENSE, deps=("MOSS-TTS Local Transformer v1.5", "MOSS Audio Tokenizer v2"),
        limits="只在既有舊片入口使用；新案以 VoxCPM2 為預設。",
        source="production/last_day_tts_worker.py + production/moss_pilot.py",
        version="MOSS-TTS-Local-Transformer-v1.5",
        detect=("model_root", "MOSS-TTS-Local-Transformer-v1.5"),
        install={"target": "model_root", "model_subdir": "MOSS-TTS-Local-Transformer-v1.5",
                 "size_gib": 20,
                 "source_ref": "https://huggingface.co/OpenMOSS-Team/MOSS-TTS-Local-Transformer-v1.5"},
    ),
    _entry(
        id="gen.mova_motion_local", name="本機 MOVA 動態補幀（Last Day 專用）",
        status="optional", category="generation", roles=("video",),
        purpose="舊片《Last Day》系列的動態鏡頭，不在日常管線。",
        scenarios=("舊片補拍", "動態鏡頭重製"),
        hardware=(16, 12, 12, ("cuda",)),
        license=_MODEL_LICENSE, deps=("MOVA-360p 權重",),
        limits="Last Day 專用；日常集數不啟用。",
        source="production/last_day_mova.py + ls5_paths.MODEL_ROOT",
        version="MOVA-360p", detect=("model_root", "MOVA-360p"),
        install={"target": "model_root", "model_subdir": "MOVA-360p", "size_gib": 12,
                 "source_ref": "development/FILM_PIPELINE.md"},
    ),
    _entry(
        id="agent.codex_cli", name="Codex CLI（開發輔助）",
        status="optional", category="agent", roles=("agent",),
        purpose="開發與維護時的外部代理入口，非產片常駐依賴。",
        scenarios=("程式修改", "自動化維護"),
        hardware=(0, 0, 0, ("cloud",)),
        license="OpenAI 服務條款", deps=("已登入的 Codex CLI",),
        limits="非必要產片依賴；沿用既有訂閱額度。",
        source="production/provider_hub.py detect_providers", version="external",
        detect=("which", "codex"),
    ),
    _entry(
        id="agent.claude_code", name="Claude Code（開發輔助）",
        status="optional", category="agent", roles=("agent",),
        purpose="開發與審閱時的外部代理入口。",
        scenarios=("程式審閱", "長文創作輔助"),
        hardware=(0, 0, 0, ("cloud",)),
        license="Anthropic 服務條款", deps=("已登入的 Claude CLI",),
        limits="非必要產片依賴；不繞過限制或額度。",
        source="production/provider_hub.py detect_providers", version="external",
        detect=("which", "claude"),
    ),
    _entry(
        id="agent.gemini_cli", name="Gemini CLI（開發輔助）",
        status="optional", category="agent", roles=("agent",),
        purpose="開發與多模態檢查的外部代理入口。",
        scenarios=("程式審閱", "多模態輔助"),
        hardware=(0, 0, 0, ("cloud",)),
        license="Google 服務條款", deps=("已登入的 Gemini CLI",),
        limits="非必要產片依賴；不外傳私人素材。",
        source="production/provider_hub.py detect_providers", version="external",
        detect=("which", "gemini"),
    ),
    _entry(
        id="anim.blender_native", name="Blender 原生 3D 與動畫（按需選用）",
        status="optional", category="3d_animation", roles=("3d", "animation"),
        purpose="依鏡頭實際需要進行建模、拓撲、預演、程序化動畫與混合渲染；不強制所有鏡頭使用 3D。",
        scenarios=("角色與場景空間一致性", "鏡頭預演與幾何控制", "既有機制復用"),
        hardware=(8, 0, 2, ("cpu", "cuda")),
        license="GPL-2.0-or-later（Blender 官方）", deps=("本機 Blender LTS",),
        limits="按鏡頭實際需要啟用；無 3D 需求時維持 2D／既有管線。",
        source="production/animation_cli.py + Blender CLI", version="external",
        detect=("which", "blender"),
    ),
    # ---- experimental: research prototypes, not verified end to end ---------------------------------------
    _entry(
        id="research.moss_pilot", name="MOSS 靜幀試作",
        status="experimental", category="research", roles=("image",),
        purpose="研究用的本機圖像編輯試作，未進日常管線。",
        scenarios=("離線試作", "風格對照"),
        hardware=(24, 12, 20, ("cuda",)),
        license=_MODEL_LICENSE, deps=("moss_pilot runtime", "MOSS 權重"),
        limits="僅試作；不得宣稱可用於正式交付。",
        source="production/moss_pilot.py", version="pilot",
        detect=("repo", "production/moss_pilot.py"),
    ),
    _entry(
        id="research.ref2va_pilot", name="Ref2VA 參考生影試作",
        status="experimental", category="research", roles=("video",),
        purpose="多參考圖生影的研究入口，尚未成為正式步驟。",
        scenarios=("研究試跑", "參考條件比較"),
        hardware=(32, 12, 45, ("cuda",)),
        license=_MODEL_LICENSE, deps=("ComfyUI", "H3 權重"),
        limits="研究用；未經正式驗收。",
        source="production/ref2va_pilot.py", version="pilot",
        detect=("repo", "production/ref2va_pilot.py"),
    ),
    _entry(
        id="research.ltx_refine", name="LTX 細節二採預檢",
        status="experimental", category="research", roles=("video",),
        purpose="材質細節不足時的二採研究預檢。",
        scenarios=("材質細節檢視", "二採規劃"),
        hardware=(32, 12, 40, ("cuda",)),
        license=_MODEL_LICENSE, deps=("LTX 2.5 權重（授權受限）",),
        limits="權重匿名取得受限；只做預檢，未接正式入口。",
        source="production/ltx_refine_preflight.py", version="LTX 2.5",
        detect=("repo", "production/ltx_refine_preflight.py"),
    ),
    _entry(
        id="research.sdxl_depth", name="SDXL 深度條件預檢",
        status="experimental", category="research", roles=("image",),
        purpose="以深度條件固定構圖的研究預檢。",
        scenarios=("構圖對照", "研究驗證"),
        hardware=(16, 8, 8, ("cuda",)),
        license=_MODEL_LICENSE, deps=("SDXL 權重", "深度模型"),
        limits="研究用；未接正式入口。",
        source="production/sdxl_depth_preflight.py", version="preflight",
        detect=("repo", "production/sdxl_depth_preflight.py"),
    ),
    # ---- not_integrated: artifacts or settings exist, but no production entry point ----------------------
    _entry(
        id="cloud.runcomfy", name="RunComfy 供應商設定",
        status="not_integrated", category="cloud", roles=("video",),
        purpose="provider 設定中的欄位，尚無正式 adapter。",
        scenarios=("待評估",),
        hardware=(0, 0, 0, ("cloud",)),
        license=_CLOUD_LICENSE, deps=("provider_settings 佔位",),
        limits="只有金鑰欄位；無呼叫路徑，不得視為已支援。",
        source="provider_settings.py（PROVIDERS 佔位）", version="n/a",
    ),
    _entry(
        id="cloud.openai_api", name="OpenAI API 金鑰儲存",
        status="not_integrated", category="cloud", roles=("llm",),
        purpose="provider 設定中的金鑰儲存，產片管線未接入。",
        scenarios=("待評估",),
        hardware=(0, 0, 0, ("cloud",)),
        license="OpenAI 服務條款", deps=("provider_settings 金鑰欄位",),
        limits="tier_3_allow_paid_apis=False；不得擅自啟用付費 API。",
        source="provider_settings.py（openai 金鑰欄位）", version="n/a",
    ),
    _entry(
        id="research.flashvsr_plus", name="FlashVSR 升頻模型（隔離）",
        status="not_integrated", category="research", roles=("video",),
        purpose="已下載的升頻權重，只在隔離分支出現，正式樹無入口。",
        scenarios=("待評估",),
        hardware=(16, 12, 12, ("cuda",)),
        license=_MODEL_LICENSE, deps=("FlashVSR 權重", "隔離 worktree 實作"),
        limits="隔離候選；不得標為正式或據此下載更多權重。",
        source="模型目錄（FlashVSR-v1.1／FlashVSR_Plus）與隔離 worktree", version="v1.1",
    ),
    _entry(
        id="research.seedvr2_upscale", name="SeedVR2 升頻比較",
        status="not_integrated", category="research", roles=("video",),
        purpose="既有比較預檢，尚未接正式升頻步驟。",
        scenarios=("待評估",),
        hardware=(16, 12, 12, ("cuda",)),
        license=_MODEL_LICENSE, deps=("SeedVR2 權重",),
        limits="只做比較；無正式入口。",
        source="production/seedvr2_compare.py", version="compare",
        detect=("model_root", "SEEDVR2"),
    ),
    _entry(
        id="candidate.interactive_onboarding", name="首次啟動與三深度教學（W10 候選）",
        status="not_integrated", category="candidate", roles=("onboarding",),
        purpose="隔離候選的引導流程，尚未進入正式樹。",
        scenarios=("首次啟動引導",),
        hardware=(0, 0, 0, ("cpu",)),
        license=_GPL, deps=("production/capability_catalog.py",),
        limits="隔離候選；不得標為正式；待 Home 整合。",
        source="內部候選規格（首次啟動與教學）", version="candidate",
    ),
    _entry(
        id="candidate.tech_wiki", name="可搜尋技術百科（W13 候選）",
        status="not_integrated", category="candidate", roles=("wiki",),
        purpose="以本清冊為唯一資料來源的搜尋介面，尚未進入正式樹。",
        scenarios=("能力查詢", "硬體需求查詢"),
        hardware=(0, 0, 0, ("cpu",)),
        license=_GPL, deps=("production/capability_catalog.py",),
        limits="隔離候選；不得另建重複清冊。",
        source="內部候選規格（技術百科）", version="candidate",
    ),
    _entry(
        id="candidate.trellis2_gguf", name="TRELLIS.2 GGUF（本機 3D 資產候選）",
        status="not_integrated", category="candidate", roles=("3d",),
        purpose="實際產片需要高品質 3D 資產且現役能力不足時按需評估與部署。",
        scenarios=("高品質 3D 道具／場景資產生成",),
        hardware=(16, 12, 16, ("cuda",)),
        license="上游第三方授權（以 microsoft/TRELLIS.2 與 Aero-Ex/ComfyUI-Trellis2-GGUF 為準）",
        deps=("ComfyUI", "TRELLIS.2 GGUF 權重"),
        limits="非強制安裝清單；僅按實片需求與 12GB VRAM 相容性擇優啟用，不得標為正式。",
        source="https://github.com/microsoft/TRELLIS.2 + https://github.com/Aero-Ex/ComfyUI-Trellis2-GGUF",
        version="candidate",
    ),
    _entry(
        id="candidate.hunyuan3d_2_1", name="Hunyuan3D 2.1（幾何與 PBR 材質候選）",
        status="not_integrated", category="candidate", roles=("3d",),
        purpose="需高品質幾何與 PBR 材質時按需評估的本機 3D 候選。",
        scenarios=("PBR 材質與幾何生成",),
        hardware=(16, 12, 16, ("cuda",)),
        license="上游第三方授權（以 Tencent-Hunyuan/Hunyuan3D-2.1 與 visualbruno/ComfyUI-Hunyuan3d-2-1 為準）",
        deps=("ComfyUI", "Hunyuan3D 2.1 權重"),
        limits="非強制安裝清單；不得標為正式或自動下載。",
        source="https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1 + https://github.com/visualbruno/ComfyUI-Hunyuan3d-2-1",
        version="candidate",
    ),
    _entry(
        id="candidate.pixal3d_gguf", name="Pixal3D GGUF（參考圖一致性 3D 候選）",
        status="not_integrated", category="candidate", roles=("3d",),
        purpose="強調參考圖一致性之 3D 資產生成候選。",
        scenarios=("參考圖轉一致性 3D 資產",),
        hardware=(16, 12, 12, ("cuda",)),
        license="上游第三方授權（以 pixelartistry/PixelArtistry-Trellis2-GGUF 為準）",
        deps=("ComfyUI", "Pixal3D GGUF 權重"),
        limits="非強制安裝清單；不得標為正式或自動下載。",
        source="https://github.com/pixelartistry/PixelArtistry-Trellis2-GGUF",
        version="candidate",
    ),
    _entry(
        id="candidate.unirig", name="UniRig（自動骨架與蒙皮候選）",
        status="not_integrated", category="candidate", roles=("3d", "animation"),
        purpose="3D 角色自動綁定骨架與蒙皮的按需候選。",
        scenarios=("角色骨架綁定與動作復用",),
        hardware=(16, 12, 10, ("cuda",)),
        license="上游第三方授權（以 VAST-AI-Research/UniRig 為準）",
        deps=("Python", "UniRig 權重"),
        limits="非強制安裝清單；僅於實際需要角色綁定時按需部署。",
        source="https://github.com/VAST-AI-Research/UniRig",
        version="candidate",
    ),
    _entry(
        id="candidate.mmgp", name="mmgp（低顯示記憶體最佳化候選）",
        status="not_integrated", category="candidate", roles=("3d", "ops"),
        purpose="低 VRAM 環境執行重型 3D／擴散模型時的記憶體管理候選。",
        scenarios=("12GB 以下 VRAM 最佳化",),
        hardware=(16, 8, 1, ("cuda",)),
        license="上游第三方授權（以 deepbeepmeep/mmgp 為準）",
        deps=("PyTorch", "mmgp"),
        limits="非強制安裝清單；已有原生 VRAM 管理足夠時不引入。",
        source="https://github.com/deepbeepmeep/mmgp",
        version="candidate",
    ),
    _entry(
        id="cloud.hy3d_3_6", name="Hy3D 3.6 雲端 3D API（預設停用）",
        status="not_integrated", category="cloud", roles=("3d",),
        purpose="保留雲端 3D API 接口與既有授權／計費路由，供純雲端或混合模式按需啟用。",
        scenarios=("免本機重型下載之雲端 3D 資產",),
        hardware=(0, 0, 0, ("cloud",)),
        license=_CLOUD_LICENSE,
        deps=("既有雲端授權與金鑰",),
        limits="預設停用；不新增訂閱，未授權禁止呼叫。",
        source="https://cloud.tencent.com/document/product/1823",
        version="n/a",
    ),
    # ---- retired: kept for reading historical receipts only ----------------------------------------------
    _entry(
        id="retired.browser_export", name="瀏覽器匯出（已退役）",
        status="retired", category="retired", roles=("ops",),
        purpose="只讀取舊片瀏覽器匯出的原收據。",
        scenarios=("舊收據核對",),
        hardware=(0, 0, 0, ("cpu",)),
        license=_GPL, deps=("舊收據資料",),
        limits="已退役；不得重開或重用。",
        source="episode_exports.py 模組說明", version="retired",
    ),
    _entry(
        id="retired.mova_load_probe", name="MOVA 載入探針（已退役）",
        status="retired", category="retired", roles=("ops",),
        purpose="只讀取已退役的本機 MOVA 載入探針收據。",
        scenarios=("舊收據核對",),
        hardware=(0, 0, 0, ("cpu",)),
        license=_GPL, deps=("舊收據資料",),
        limits="已退役；不得作為新流程入口。",
        source="production/mova_probe.py 模組說明", version="retired",
    ),
    # ---- incompatible: hard constraints proven by existing code ------------------------------------------
    _entry(
        id="constraint.custom_nodes_on_cloud", name="自訂節點在 Comfy Cloud（不相容）",
        status="incompatible", category="constraint", roles=("constraint",),
        purpose="記錄本機自訂節點無法安裝到 Comfy Cloud 的硬限制。",
        scenarios=("雲端相容性預檢",),
        hardware=(0, 0, 0, ("cloud",)),
        license=_GPL, deps=("production/comfy_workflow_studio.py",),
        limits="此組合不相容；工作流需改用雲端支援或夥伴節點。",
        source="production/comfy_workflow_studio.py check_compatibility", version=REPO_VERSION,
    ),
    _entry(
        id="constraint.partner_nodes_local", name="夥伴節點在本機（不相容）",
        status="incompatible", category="constraint", roles=("constraint",),
        purpose="記錄 Comfy Cloud 夥伴節點只能在雲端執行的限制。",
        scenarios=("本機相容性預檢",),
        hardware=(0, 0, 0, ("cuda",)),
        license=_GPL, deps=("production/comfy_workflow_studio.py",),
        limits="此組合不相容；夥伴節點需送出到 Comfy Cloud 並取得付費授權。",
        source="production/comfy_workflow_studio.py check_compatibility", version=REPO_VERSION,
    ),
    # ---- plugin-provided capabilities (P1 identity; raw manifest fields stay unchanged) ----
    # Plugin manifests and the catalog are two vocabularies. The entries below make the
    # plugin-only capabilities first-class catalog ids so stage tables, recommendations and
    # the UI share one identity; source points at the installed plugin that provides it.
    _entry(
        id="gen.npr_illustration", name="NPR 插畫插件生成（npr.illustration）",
        status="optional", category="generation", roles=("image",),
        direction="produce", inputs=("director-card", "timeline"), outputs=("keyframe-image",),
        core_min="2.0.0", plugin="npr.illustration",
        purpose="以已安裝的 npr.illustration 插件產生逐鏡關鍵影格。",
        scenarios=("KEYFRAMES 插件生成", "角色一致性參考圖", "分鏡首幀"),
        hardware=(0, 0, 0, ("cpu",)),
        license=_GPL, deps=("production/auto_producer.py", "production/plugin_registry.py"),
        limits="由插件提供，核心不內建渲染器；是否可執行由插件 manifest／宿主驗證。",
        source="plugin:npr.illustration（KEYFRAMES 正式路由）",
        version="1.2.0", hardware_source="plugin",
    ),
    _entry(
        id="gen.blender_animation", name="Blender NPR 場景動畫插件（blender.npr-scene）",
        status="optional", category="3d_animation", roles=("video", "animation"),
        direction="produce", inputs=("director-card", "timeline", "keyframe-image"), outputs=("shot-video",),
        core_min="2.0.0", plugin="blender.npr-scene",
        purpose="以已安裝的 blender.npr-scene 插件產生逐鏡影片。",
        scenarios=("CLIPS 插件生成", "Blender 場景建構", "NPR 動畫"),
        hardware=(8, 0, 2, ("cpu",)),
        license=_GPL, deps=("production/auto_producer.py", "production/plugin_registry.py"),
        limits="由插件提供；Blender 與模型版本由插件 manifest 宣告，核心不改其設定。",
        source="plugin:blender.npr-scene（CLIPS 正式路由）",
        version="0.4.0", hardware_source="plugin",
    ),
    _entry(
        id="content.style-profiles", name="共用風格檔資料插件（content.ls5-core）",
        status="optional", category="content", roles=("content",),
        direction="consume", inputs=("director-card",), outputs=("style-profile",),
        core_min="2.0.0", plugin="content.ls5-core",
        purpose="提供跨鏡一致的風格檔資料（純資料插件，不執行插件碼）。",
        scenarios=("角色一致性風格", "專案共用風格檔"),
        hardware=(0, 0, 0, ("cpu",)),
        license=_GPL, deps=("production/plugin_registry.py",),
        limits="純資料；未接入消費端前不影響成片（後續 L0/L1 切片）。",
        source="plugin:content.ls5-core（skill-pack 資料插件）",
        version="1.0.0", hardware_source="plugin",
    ),
    _entry(
        id="agent.external_cli", name="外部 CLI 開發代理插件（agent.external-cli）",
        status="optional", category="agent", roles=("agent",),
        direction="control", inputs=("text",), outputs=("text",),
        core_min="2.0.0", plugin="agent.external-cli",
        purpose="開發期故事草稿的 CLI 代理轉接；不進正式製片與 QC 路徑。",
        scenarios=("開發期故事生成", "低風險文字代理"),
        hardware=(0, 0, 0, ("cpu",)),
        license=_GPL, deps=("production/plugin_registry.py",),
        limits="僅開發期；正式產線以 provider writing-assistance 為準。",
        source="plugin:agent.external-cli（dev-time only）",
        version="0.1.0", hardware_source="plugin",
    ),
    # ---- retired engines/vendors that old receipts may still name (never re-usable) ----
    _entry(
        id="engine.comfyui", name="ComfyUI 引擎插件（已退役）",
        status="retired", category="engine", roles=("engine",),
        direction="produce", inputs=("workflow",), outputs=("image", "video"),
        plugin="engine.comfyui",
        purpose="以本機 ComfyUI 引擎執行已核准工作流。",
        scenarios=("舊工作流執行", "舊母帶重現"),
        hardware=(32, 12, 30, ("cuda", "comfyui")),
        license=_GPL, deps=("ComfyUI 0.45/0.46", "NVIDIA GPU + CUDA"),
        limits="已退役（ComfyUI）；不可重新安裝、選用或推薦。本機生成改由 npr.illustration／blender.npr-scene 插件負責。",
        source="plugin:engine.comfyui（舊 receipt 仍保留此 id）",
        version="0.1.0", detect=("comfy_flux", "main.py"),
        hardware_source="installed_estimate",
    ),
    _entry(
        id="assistant.local_llm", name="llama.cpp 本機助理插件（可選）",
        status="optional", category="assistant", roles=("llm", "assistant"),
        direction="produce", outputs=("text",),
        plugin="assistant.llama-cpp",
        purpose="以本機 llama.cpp 提供助理對話與文字整理。",
        scenarios=("本機助理", "離線文字整理"),
        hardware=(16, 0, 7, ("cpu",)),
        license=_GPL, deps=("llama-server", "GGUF 模型"),
        limits="llama.cpp 已於 2026-11-30 恢復為正式可選本地推論引擎；可安裝/選用/推薦；正式創作入口可經 provider 或本地 plugin 路徑。歷史收據仍保留此 id。",
        source="plugin:assistant.llama-cpp（舊 receipt 仍保留此 id）",
        version="0.1.0", hardware_source="installed_estimate",
    ),
)
# fmt: on


def _public(entry: dict[str, Any]) -> dict[str, Any]:
    """Copy an entry without its internal detection spec."""
    return {key: value for key, value in entry.items() if key != "detect"}


def catalog() -> list[dict[str, Any]]:
    """Return the JSON-serializable capability catalog (single source of truth)."""
    entries = [_public(entry) for entry in _ENTRIES]
    validate_catalog(entries)
    return entries


def get_capability(capability_id: str) -> dict[str, Any]:
    """Return one catalog entry; historical/alias ids resolve to their canonical entry."""
    canonical = canonical_id(capability_id)
    for entry in catalog():
        if entry["id"] == canonical:
            return entry
    raise KeyError(capability_id)


def capabilities_by_role(role: str, *, statuses: tuple[str, ...] = ("formal", "optional")) -> list[dict[str, Any]]:
    return [entry for entry in catalog() if role in entry["roles"] and entry["status"] in statuses]

# ---------------------------------------------------------------------------
# Capability identity: one stage table, aliases, retirement gate and resolver
# ---------------------------------------------------------------------------

#: Production stage table (single source for auto_producer and new-work). A stage may list
#: several capabilities in preference order; the first one with an eligible plugin wins.
#: auto_dispatch stages run through production.auto_producer._plugin_capable;
#: required entries are the P0 fail-closed required plugins of tools/new_work_production.
STAGE_CAPABILITIES: dict[str, dict[str, Any]] = {
    "AUDIO_PREP": {"capabilities": ("voice.voxcpm2_local",), "plugin": "voice.voxcpm2",
                   "required": True},
    "KEYFRAMES": {"capabilities": ("gen.npr_illustration",), "plugin": "npr.illustration",
                  "auto_dispatch": True, "required": True},
    "CLIPS": {"capabilities": ("gen.blender_animation",), "plugin": "blender.npr-scene",
              "auto_dispatch": True, "required": True},
}

#: Adaptive-deployment stage table (single source for production/adaptive_deploy.py).
#: capabilities holds the current, non-retired candidates; replaces records the retired ids
#: the stage used before P1 so an unsupported stage can explain the retirement instead of
#: putting a forbidden engine back into a plan.
ADAPTIVE_STAGE_CAPABILITIES: dict[str, dict[str, dict[str, Any]]] = {
    "local": {
        "pipeline": {"capabilities": ("core.deterministic_pipeline",)},
        "image": {"capabilities": ("gen.npr_illustration",),
                  "replaces": ("gen.comfy_flux3_image",)},
        "video": {"capabilities": ("gen.blender_animation",),
                  "replaces": ("gen.comfy_fasth3_video",)},
        "voice": {"capabilities": ("voice.voxcpm2_local",)},
        "llm": {"capabilities": ("cloud.gemini_media",)},
        "vision": {"capabilities": (), "replaces": ("vision.gemma4_e4b_local",)},
        "asr": {"capabilities": ("asr.faster_whisper_local",)},
    },
    "cloud": {
        "pipeline": {"capabilities": ("core.deterministic_pipeline",)},
        "image": {"capabilities": ("cloud.gemini_media",), "replaces": ("cloud.comfy_cloud",)},
        "video": {"capabilities": (), "replaces": ("cloud.comfy_cloud",)},
        "voice": {"capabilities": (), "replaces": ("cloud.voai_tts",)},
        "llm": {"capabilities": ("cloud.gemini_media",)},
        "vision": {"capabilities": ("cloud.gemini_media",)},
        "asr": {"capabilities": ("asr.faster_whisper_local",)},
    },
}


def canonical_id(capability_id: str) -> str:
    """Return the canonical catalog id for a raw/manifest/historical capability id."""
    return CAPABILITY_ALIASES.get(str(capability_id), str(capability_id))


def _aliases_of(canonical: str) -> list[str]:
    return sorted(alias for alias, target in CAPABILITY_ALIASES.items() if target == canonical)


def _default_direction(entry: dict[str, Any]) -> str:
    """Direction for pre-P1 entries that never declared one (keeps the identity view total)."""
    roles = set(entry.get("roles") or [])
    category = str(entry.get("category") or "")
    if category == "agent":
        return "control"
    if roles & {"asr", "vision", "analysis", "wiki", "onboarding", "constraint"}:
        return "consume"
    if category in {"pipeline", "operations"}:
        return "transform"
    return "produce"


def status_of(capability_id: str) -> str | None:
    """Catalog status of a capability; None for ids that are plugin-only/unknown."""
    try:
        return get_capability(capability_id)["status"]
    except KeyError:
        return None


def retirement_reason(capability_id: str) -> str | None:
    """Concrete refusal reason for a retired/incompatible capability, else None.

    Unknown ids return None: the catalog is the identity layer for capabilities it knows, and
    a plugin-only extension capability is not silently treated as retired.
    """
    canonical = canonical_id(capability_id)
    try:
        entry = get_capability(canonical)
    except KeyError:
        return None
    status = entry["status"]
    if status not in RETIRED_STATUSES:
        return None
    state = "已退役" if status == "retired" else "與目前核心不相容"
    limits = str(entry.get("limits") or "").strip()
    reason = f"能力 {canonical} {state}；不可安裝、選用或推薦。"
    return f"{reason}{limits}" if limits else reason


def plugin_retirement_reason(plugin_id: str) -> str | None:
    """Concrete refusal reason for a retired plugin id, else None."""
    return RETIRED_PLUGIN_IDS.get(str(plugin_id))


def is_retired(capability_id: str) -> bool:
    return retirement_reason(capability_id) is not None


def identity(capability_id: str) -> dict[str, Any]:
    """Read-only identity view used by tests, API callers and later discovery slices."""
    requested = str(capability_id)
    canonical = canonical_id(requested)
    try:
        entry = get_capability(canonical)
    except KeyError:
        return {"schema": "ls5-capability-identity-v1", "id": canonical, "requested": requested,
                "known": False, "status": None, "retired": False, "reason": None,
                "aliases": _aliases_of(canonical), "direction": None, "inputs": [],
                "outputs": [], "plugin": None, "core_min": "0.0.0", "name": None, "roles": []}
    reason = retirement_reason(canonical)
    return {"schema": "ls5-capability-identity-v1", "id": canonical, "requested": requested,
            "known": True, "status": entry["status"], "retired": reason is not None,
            "reason": reason, "aliases": _aliases_of(canonical),
            "direction": entry.get("direction") or _default_direction(entry),
            "inputs": list(entry.get("inputs") or []),
            "outputs": list(entry.get("outputs") or []),
            "plugin": entry.get("plugin"), "core_min": entry.get("core_min") or "0.0.0",
            "name": entry["name"], "roles": list(entry["roles"])}


def plugin_usage(capability_ids: Any) -> dict[str, Any]:
    """Read-only verified-use view for one plugin's declared capabilities (plugin centre).

    Each declared capability is normalised through the catalog aliases and mapped to its
    catalog status/roles plus the production and adaptive stage tables that route it. The
    stage tables are the same single source production selection and P2 discovery read, so a
    "used_in" stage here is a wired integration point, not an invocation claim: no run
    evidence is invented and nothing is written.
    """
    declared: list[str] = []
    for item in capability_ids or []:
        if isinstance(item, str) and item.strip() and item.strip() not in declared:
            declared.append(item.strip())
    rows: list[dict[str, Any]] = []
    roles: set[str] = set()
    stages: set[str] = set()
    adaptive: list[str] = []
    for raw in declared:
        canonical = canonical_id(raw)
        try:
            entry = get_capability(canonical)
        except KeyError:
            entry = None
        row_stages = [stage for stage, definition in STAGE_CAPABILITIES.items()
                      if canonical in (definition.get("capabilities") or ())]
        row_adaptive = [f"{mode}:{stage}" for mode, table in ADAPTIVE_STAGE_CAPABILITIES.items()
                        for stage, definition in table.items()
                        if canonical in (definition.get("capabilities") or ())]
        row_roles = list(entry.get("roles") or ()) if entry else []
        reason = retirement_reason(canonical)
        rows.append({
            "capability": canonical,
            "declared": raw,
            "known": entry is not None,
            "status": entry["status"] if entry else None,
            "roles": row_roles,
            "stages": row_stages,
            "adaptive_stages": row_adaptive,
            "plugin": entry.get("plugin") if entry else None,
            "retired": reason is not None,
            "reason": reason,
        })
        roles.update(row_roles)
        stages.update(row_stages)
        adaptive.extend(row_adaptive)
    return {
        "capabilities": rows,
        "roles": sorted(roles),
        "stages": sorted(stages),
        "adaptive_stages": sorted(set(adaptive)),
        "retired": any(row["retired"] for row in rows),
        "unknown": [row["capability"] for row in rows if not row["known"]],
    }


def stage_definition(stage: str) -> dict[str, Any] | None:
    return STAGE_CAPABILITIES.get(str(stage))


def stage_capabilities(stage: str) -> tuple[str, ...]:
    definition = STAGE_CAPABILITIES.get(str(stage)) or {}
    return tuple(definition.get("capabilities") or ())


def auto_stage_capabilities() -> dict[str, tuple[str, ...]]:
    """Stages served by production.auto_producer._plugin_capable, in preference order."""
    return {stage: tuple(row["capabilities"]) for stage, row in STAGE_CAPABILITIES.items()
            if row.get("auto_dispatch")}


def plugin_stage_plugins() -> dict[str, tuple[str, str]]:
    """auto_dispatch stage -> (first capability, expected plugin id)."""
    result: dict[str, tuple[str, str]] = {}
    for stage, row in STAGE_CAPABILITIES.items():
        capabilities, plugin = tuple(row.get("capabilities") or ()), row.get("plugin")
        if row.get("auto_dispatch") and capabilities and plugin:
            result[stage] = (capabilities[0], str(plugin))
    return result


def required_production_plugins() -> tuple[tuple[str, str], ...]:
    """P0 fail-closed required plugins, in stage-table order (voice, KEYFRAMES, CLIPS)."""
    result = []
    for row in STAGE_CAPABILITIES.values():
        capabilities, plugin = tuple(row.get("capabilities") or ()), row.get("plugin")
        if row.get("required") and capabilities and plugin:
            result.append((capabilities[0], str(plugin)))
    return tuple(result)


def adaptive_stage_capabilities(mode: str) -> dict[str, tuple[str, ...]]:
    table = ADAPTIVE_STAGE_CAPABILITIES.get(str(mode))
    if table is None:
        raise KeyError(mode)
    return {stage: tuple(row.get("capabilities") or ()) for stage, row in table.items()}


def adaptive_capability_map(mode: str) -> dict[str, str | None]:
    """stage -> first non-retired capability for one adaptive mode (None means unsupported)."""
    table = ADAPTIVE_STAGE_CAPABILITIES.get(str(mode))
    if table is None:
        raise KeyError(mode)
    result: dict[str, str | None] = {}
    for stage, row in table.items():
        active = next((canonical_id(capability) for capability in row.get("capabilities") or ()
                       if retirement_reason(capability) is None), None)
        result[stage] = active
    return result


def adaptive_stage_replaced(mode: str, stage: str) -> tuple[str, ...]:
    """Retired capability ids this adaptive stage used before P1 (reason material only)."""
    row = (ADAPTIVE_STAGE_CAPABILITIES.get(str(mode)) or {}).get(str(stage)) or {}
    return tuple(str(capability) for capability in row.get("replaces") or ())


def _version_tuple(value: str) -> tuple[int, ...] | None:
    try:
        return tuple(int(part) for part in str(value).split("."))
    except (TypeError, ValueError):
        return None


def _catalog_core_problem(entry: dict[str, Any]) -> str | None:
    """Catalog-level compatibility: a declared core_min above the running plugin core blocks."""
    minimum = entry.get("core_min")
    if not minimum or minimum == "0.0.0":
        return None
    need = _version_tuple(minimum)
    if need is None:
        return f"invalid catalog core_min: {minimum!r}"
    from production import plugin_registry  # lazy: the catalog stays importable on its own
    have = _version_tuple(str(plugin_registry.CORE_VERSION))
    if have is None:
        return f"invalid running core version: {plugin_registry.CORE_VERSION!r}"
    width = max(len(have), len(need))
    padded_have = have + (0,) * (width - len(have))
    padded_need = need + (0,) * (width - len(need))
    if padded_have < padded_need:
        return f"requires plugin core >= {minimum}, running {plugin_registry.CORE_VERSION}"
    return None


def resolve_capability(data_dir: Path, capability_id: str, *, stage: str | None = None) -> dict[str, Any]:
    """Resolve one capability to eligible enabled plugins (read-only; never writes or installs).

    Result shape (ls5-capability-resolution-v1): canonical capability, catalog status, a
    retirement reason when the id must never be used again, ordered considered rows with
    eligibility, skipped rows with reasons, and the first eligible resolved candidate.
    Ordering is the existing registry contract: locked first, then priority, then plugin id.
    """
    from production import plugin_registry  # lazy: registry owns state/version/compat checks

    data = Path(data_dir)
    requested = str(capability_id)
    canonical = canonical_id(requested)
    entry = None
    try:
        entry = get_capability(canonical)
    except KeyError:
        pass
    result: dict[str, Any] = {
        "schema": RESOLUTION_SCHEMA,
        "stage": stage,
        "capability": canonical,
        "requested": requested,
        "status": entry["status"] if entry else None,
        "retired": [],
        "resolved": None,
        "considered": [],
        "skipped": [],
        "reasons": [],
    }
    refusal = retirement_reason(canonical)
    if refusal is not None:
        result["retired"].append({"capability": canonical, "status": result["status"],
                                  "reason": refusal})
        result["skipped"].append({"capability": canonical, "plugin": None, "version": None,
                                  "reasons": [refusal]})
        result["reasons"].append(refusal)
        return result
    try:
        state = plugin_registry._load_state(data)
        versions = plugin_registry.installed_versions(data)
        candidates = plugin_registry.select_candidates(data, canonical)
    except (plugin_registry.PluginError, OSError) as exc:
        result["reasons"].append(f"plugin registry unavailable: {type(exc).__name__}: {exc}")
        return result
    # P0 identity tie-break (G13): the production stage table names the plugin identity that
    # receipts and gates expect. A second plugin declaring the same capability (for example
    # the model-config-only voice.voxcpm2-cpu variant) must not displace it on a tie just
    # because its id sorts higher. An explicit user lock or configured priority still wins,
    # because those sort before this tie-break; only the id fallback is replaced.
    expected_plugin = (STAGE_CAPABILITIES.get(str(stage)) or {}).get("plugin") if stage else None
    if expected_plugin:
        candidates = sorted(
            candidates,
            key=lambda row: (bool(row.get("locked")), int(row.get("priority") or 0),
                             str(row.get("id")) == str(expected_plugin),
                             str(row.get("id"))),
            reverse=True)
    catalog_problem = _catalog_core_problem(entry) if entry else None
    for candidate in candidates:
        plugin_id = candidate["id"]
        record = state["plugins"].get(plugin_id) or {}
        manifest = record.get("manifest") or {}
        version = candidate.get("version") or record.get("current")
        row: dict[str, Any] = {
            "capability": canonical, "plugin": plugin_id, "version": version,
            "priority": int(candidate.get("priority", 0)),
            "locked": bool(candidate.get("locked", False)),
            "mode": candidate.get("mode") or "auto",
            "eligible": False, "reasons": [],
        }
        problems: list[str] = row["reasons"]
        if catalog_problem:
            problems.append(catalog_problem)
        if not candidate.get("enabled"):
            problems.append("plugin is disabled")
        refusal = plugin_retirement_reason(plugin_id)
        if refusal:
            problems.append(refusal)
        if manifest.get("kind") != "capability-adapter":
            problems.append(f"plugin kind {manifest.get('kind')!r} is not an executable capability-adapter")
        declared_ids = {canonical_id(str(item)) for item in manifest.get("capabilities") or []}
        if canonical not in declared_ids:
            problems.append(f"manifest does not declare capability {canonical}")
        for declared in sorted(declared_ids):
            if retirement_reason(declared) is not None:
                problems.append(f"manifest declares a retired capability: {declared}")
        entry_path = manifest.get("entry")
        if not isinstance(entry_path, str) or not entry_path.strip():
            problems.append("manifest entry is missing")
        elif (Path(entry_path).is_absolute() or ".." in Path(entry_path).parts
              or Path(entry_path).suffix.lower() != ".py"):
            problems.append(f"manifest entry is not a relative .py path: {entry_path!r}")
        else:
            version_dir = plugin_registry.plugins_root(data) / plugin_id / "versions" / str(version)
            if not version_dir.is_dir():
                problems.append(f"installed version directory is missing: {plugin_id}@{version}")
            elif not (version_dir / entry_path).is_file():
                problems.append(f"entry file is missing: {entry_path}")
            if not (version_dir / "manifest.json").is_file():
                problems.append("installed manifest file is missing")
        try:
            compatibility = plugin_registry.check_compatibility(manifest, installed=versions)
        except Exception as exc:  # noqa: BLE001 - a validation failure is ineligibility, not a crash
            compatibility = {"ok": False, "reasons": [f"{type(exc).__name__}: {exc}"]}
        if not compatibility.get("ok"):
            problems.extend(compatibility.get("reasons") or ["incompatible"])
        if not problems:
            row["eligible"] = True
        result["considered"].append(row)
        if problems:
            result["skipped"].append({"capability": canonical, "plugin": plugin_id,
                                      "version": version, "reasons": problems})
        elif result["resolved"] is None:
            result["resolved"] = {
                "capability": canonical, "plugin": plugin_id, "version": version,
                "priority": row["priority"], "locked": row["locked"], "mode": row["mode"],
                "status": result["status"],
            }
    if result["resolved"] is None and not result["reasons"]:
        result["reasons"].append(
            f"no eligible plugin provides capability {canonical}"
            + (f" ({len(result['skipped'])} candidate(s) skipped)" if result["skipped"] else ""))
    return result


def resolve_stage(data_dir: Path, stage: str, *, expected_plugin: str | None = None) -> dict[str, Any]:
    """Resolve one production stage through the stage table to an eligible plugin candidate.

    The stage table is the only stage->capability source; expected_plugin records the P0
    identity contract (new-work still fails closed when a different plugin would be selected).
    """
    result: dict[str, Any] = {
        "schema": RESOLUTION_SCHEMA,
        "stage": str(stage),
        "expected_plugin": expected_plugin,
        "capability": None,
        "resolved": None,
        "considered": [],
        "skipped": [],
        "retired": [],
        "reasons": [],
    }
    definition = STAGE_CAPABILITIES.get(str(stage))
    if definition is None:
        result["reasons"].append(f"no production stage mapping for {stage}")
        return result
    result["requested"] = list(definition.get("capabilities") or ())
    for capability in definition.get("capabilities") or ():
        one = resolve_capability(data_dir, capability, stage=str(stage))
        result["considered"].extend(one["considered"])
        result["skipped"].extend(one["skipped"])
        result["retired"].extend(one["retired"])
        if result["resolved"] is None and one["resolved"] is not None:
            result["resolved"] = one["resolved"]
            result["capability"] = one["capability"]
        elif one["resolved"] is None:
            result["reasons"].extend(reason for reason in one["reasons"]
                                     if reason not in result["reasons"])
    if result["resolved"] is None and not result["reasons"]:
        result["reasons"].append(f"no eligible plugin for stage {stage}")
    if expected_plugin is not None:
        result["matches_expected"] = bool(
            result["resolved"] and result["resolved"]["plugin"] == expected_plugin)
        if result["resolved"] is not None and not result["matches_expected"]:
            result["reasons"].append(
                f"resolved plugin {result['resolved']['plugin']!r} does not match the P0 "
                f"expected plugin {expected_plugin!r}")
    return result


def _discovery_request(stage: str | None, capability_ids: Any, role: str | None,
                       ) -> tuple[list[str], str | None]:
    """Ordered capability ids for one discovery request and the P0 expected plugin, if any.

    Priority is explicit capability ids, then the production stage table, then catalog roles.
    The expected plugin is only carried over from the stage table so the P0 identity contract
    can be reported, never invented for ad-hoc capability/role requests.
    """
    if capability_ids:
        requested: list[str] = []
        for item in capability_ids:
            name = canonical_id(str(item).strip())
            if name and name not in requested:
                requested.append(name)
        definition = STAGE_CAPABILITIES.get(str(stage)) if stage is not None else None
        return requested, (definition or {}).get("plugin")
    if stage is not None and str(stage) in STAGE_CAPABILITIES:
        definition = STAGE_CAPABILITIES[str(stage)]
        return ([canonical_id(str(item)) for item in definition.get("capabilities") or ()],
                definition.get("plugin"))
    if role:
        return ([canonical_id(str(entry["id"])) for entry in capabilities_by_role(str(role))],
                None)
    return [], None


def _selection_reason(selected: dict[str, Any], chain: list[dict[str, Any]],
                      expected_plugin: str | None = None) -> str:
    """Concrete, deterministic reason the first candidate won (receipt-friendly)."""
    capability = selected.get("capability")
    same = [row for row in chain if row.get("capability") == capability]
    if selected.get("locked"):
        return f"user lock (locked=true) wins for capability {capability}"
    if len(same) == 1:
        return f"only eligible plugin for capability {capability}"
    priority = int(selected.get("priority") or 0)
    if any(int(row.get("priority") or 0) == priority for row in same[1:]):
        names = ", ".join(str(row.get("plugin")) for row in same[:2])
        if expected_plugin and selected.get("plugin") == expected_plugin:
            return (f"configured priority {priority} tied; P0 identity plugin "
                    f"{expected_plugin} wins the tie ({names})")
        return (f"configured priority {priority} tied; deterministically resolved by plugin "
                f"id ({names})")
    return f"highest configured priority {priority} for capability {capability}"


def discover(data_dir: Path, *, stage: str | None = None, capability_ids: Any = None,
             role: str | None = None, include_alternatives: bool = True) -> dict[str, Any]:
    """Deterministic ordered plugin candidates for a stage, capability list or role.

    Resolution is fully deterministic and read-only (no install, enable, configure or write):

    1. capabilities come from the caller (ordered ids), the production stage table or the
       catalog role index;
    2. every capability is resolved through resolve_capability, so installed/enabled state,
       manifest compatibility, core/contract/platform ranges, retired/incompatible
       capabilities and plugin retirement are the same hard gates as P1;
    3. candidate order is the existing registry contract: user lock first (a lock must win),
       then configured priority, then plugin id (descending), so the first candidate is exactly
       what plugin_registry.select_plugin would pick for a single capability;
    4. optional manifest alternatives (capability ids an installed candidate declares as
       acceptable substitutes) are appended after the direct candidates, tagged with the
       declaring plugin and resolved through the same hard gates.

    The result schema is ls5-capability-discovery-v1: the ordered fallback_chain (dispatch
    order), every considered candidate with eligibility, the skipped rows with concrete
    reasons, the selected first candidate plus its selection reason, and reasons when nothing
    is eligible (the caller must fail closed). matches_expected records the P0 identity
    contract when a stage table declares an expected plugin.
    """
    data = Path(data_dir)
    requested, expected_plugin = _discovery_request(stage, capability_ids, role)
    result: dict[str, Any] = {
        "schema": DISCOVERY_SCHEMA,
        "stage": str(stage) if stage is not None else None,
        "role": str(role) if role is not None else None,
        "requested": requested,
        "capabilities": [],
        "expected_plugin": expected_plugin,
        "matches_expected": None,
        "selected": None,
        "capability": None,
        "fallback_chain": [],
        "considered": [],
        "skipped": [],
        "retired": [],
        "alternatives": {"declared": [], "used": [], "skipped": []},
        "reasons": [],
    }
    if not requested:
        result["reasons"].append(
            "no stage mapping, capability id or role was supplied for capability discovery")
        return result
    if stage is not None and str(stage) in STAGE_CAPABILITIES:
        source = "stage-table"
    elif capability_ids:
        source = "requested"
    else:
        source = "role"
    seen_considered: set[tuple[str, str]] = set()
    seen_chain: set[tuple[str, str]] = set()

    def merge(one: dict[str, Any], row_source: str, *, declared_by: str | None = None,
              summary: bool = True) -> None:
        for entry in one.get("retired") or []:
            result["retired"].append({**entry, "source": row_source})
        for row in one.get("considered") or []:
            key = (str(row.get("capability")), str(row.get("plugin")))
            if key in seen_considered:
                continue
            seen_considered.add(key)
            item: dict[str, Any] = {
                "capability": row.get("capability"),
                "plugin": row.get("plugin"),
                "version": row.get("version"),
                "priority": int(row.get("priority") or 0),
                "locked": bool(row.get("locked")),
                "mode": row.get("mode") or "auto",
                "eligible": bool(row.get("eligible")),
                "reasons": list(row.get("reasons") or []),
                "source": row_source,
            }
            if declared_by is not None:
                item["declared_by"] = declared_by
            result["considered"].append(item)
            if item["eligible"] and key not in seen_chain:
                seen_chain.add(key)
                chain_row = {name: item[name] for name in
                             ("capability", "plugin", "version", "priority", "locked", "mode",
                              "source")}
                if declared_by is not None:
                    chain_row["declared_by"] = declared_by
                result["fallback_chain"].append(chain_row)
        for reason in one.get("reasons") or []:
            if reason not in result["reasons"]:
                result["reasons"].append(reason)
        if summary:
            result["capabilities"].append({
                "capability": one.get("capability"),
                "requested": one.get("requested"),
                "status": one.get("status"),
                "retired": bool(one.get("retired")),
                "considered": len(one.get("considered") or []),
                "eligible": sum(1 for row in one.get("considered") or []
                                if row.get("eligible")),
                "reasons": list(one.get("reasons") or []),
            })

    for capability in requested:
        merge(resolve_capability(data, capability, stage=stage), source)
    if include_alternatives and result["considered"]:
        declarations: list[dict[str, Any]] = []
        seen_declarations: set[tuple[str, str]] = set()
        try:
            from production import plugin_registry
            state = plugin_registry._load_state(data)
        except Exception:  # noqa: BLE001 - discovery is read-only and must stay degradable
            state = {"plugins": {}}
        for row in result["considered"]:
            if row.get("source") != source:
                continue
            manifest = (state["plugins"].get(row.get("plugin")) or {}).get("manifest") or {}
            for alternative in manifest.get("alternatives") or []:
                capability = canonical_id(str(alternative))
                key = (str(row.get("plugin")), capability)
                if key in seen_declarations:
                    continue
                seen_declarations.add(key)
                declarations.append({"declared_by": row.get("plugin"),
                                     "declared_version": row.get("version"),
                                     "capability": capability})
        result["alternatives"]["declared"] = declarations
        for declaration in declarations:
            capability = declaration["capability"]
            if capability in requested:
                result["alternatives"]["skipped"].append(
                    {**declaration, "reasons": ["already a directly requested capability"]})
                continue
            refusal = retirement_reason(capability)
            if refusal is not None:
                result["alternatives"]["skipped"].append({**declaration, "reasons": [refusal]})
                result["skipped"].append({
                    "capability": capability, "plugin": None, "version": None,
                    "reasons": [refusal], "source": "manifest-alternatives",
                    "declared_by": declaration["declared_by"]})
                continue
            one = resolve_capability(data, capability, stage=stage)
            if not any(row.get("eligible") for row in one.get("considered") or []):
                reasons = list(one.get("reasons") or
                               [f"no eligible plugin provides alternative capability {capability}"])
                result["alternatives"]["skipped"].append({**declaration, "reasons": reasons})
                result["skipped"].append({
                    "capability": capability, "plugin": None, "version": None,
                    "reasons": reasons, "source": "manifest-alternatives",
                    "declared_by": declaration["declared_by"]})
                continue
            before = len(result["fallback_chain"])
            merge(one, "manifest-alternatives", declared_by=declaration["declared_by"],
                  summary=False)
            used = result["fallback_chain"][before:]
            result["alternatives"]["used"].append({
                **declaration,
                "candidates": [{"plugin": row["plugin"], "version": row["version"]}
                               for row in used]})
    for row in result["considered"]:
        if row["eligible"]:
            continue
        skipped = {
            "capability": row["capability"], "plugin": row["plugin"],
            "version": row["version"], "reasons": list(row["reasons"]),
            "source": row["source"],
        }
        if row.get("declared_by"):
            skipped["declared_by"] = row["declared_by"]
        result["skipped"].append(skipped)
    if result["fallback_chain"]:
        selected = dict(result["fallback_chain"][0])
        selected["status"] = status_of(str(selected.get("capability")))
        selected["reason"] = _selection_reason(selected, result["fallback_chain"],
                                               result.get("expected_plugin"))
        result["selected"] = selected
        result["capability"] = selected["capability"]
    elif not result["reasons"]:
        result["reasons"].append("no eligible plugin for " + ", ".join(requested))
    if expected_plugin is not None:
        chosen = result["selected"] if isinstance(result["selected"], dict) else {}
        result["matches_expected"] = bool(
            chosen and chosen.get("plugin") == expected_plugin)
        if chosen and not result["matches_expected"]:
            result["reasons"].append(
                f"selected plugin {chosen.get('plugin')!r} does not match the expected "
                f"P0 plugin {expected_plugin!r}")
    return result


def capability_resolution_record(discovery: dict[str, Any] | None, *,
                                 fallback_used: dict[str, Any] | None = None) -> dict[str, Any]:
    """Per-stage ls5-capability-resolution-v1 record for run receipts and evidence.

    Additive to the P1 resolver evidence: it keeps capability/considered/skipped/selected
    (with version) and adds the ordered fallback chain plus the fallback actually used, so a
    receipt proves both the deterministic decision and whether execution deviated from it.
    """
    value = discovery if isinstance(discovery, dict) else {}
    selected = value.get("selected") if isinstance(value.get("selected"), dict) else None
    reasons = [str(item) for item in value.get("reasons") or []]
    reason = selected.get("reason") if selected else ("; ".join(reasons) or None)
    return {
        "schema": RESOLUTION_SCHEMA,
        "discovery_schema": DISCOVERY_SCHEMA,
        "stage": value.get("stage"),
        "capability": (selected or {}).get("capability") or value.get("capability"),
        "expected_plugin": value.get("expected_plugin"),
        "matches_expected": value.get("matches_expected"),
        "selected": selected,
        "fallback_chain": value.get("fallback_chain") or [],
        "considered": value.get("considered") or [],
        "skipped": value.get("skipped") or [],
        "retired": value.get("retired") or [],
        "alternatives": value.get("alternatives") or {"declared": [], "used": [], "skipped": []},
        "fallback_used": fallback_used,
        "reason": reason,
        "reasons": reasons,
    }


def catalog_summary() -> dict[str, Any]:
    counts = {status: 0 for status in STATUSES}
    for entry in catalog():
        counts[entry["status"]] += 1
    return {"schema": CATALOG_SCHEMA, "repo_version": REPO_VERSION, "total": len(_ENTRIES), "counts": counts}


def validate_catalog(entries: list[dict[str, Any]]) -> None:
    """Enforce the status vocabulary and required fields; research/candidates may never be formal."""
    seen: set[str] = set()
    for entry in entries:
        missing = [field for field in REQUIRED_FIELDS if entry.get(field) in (None, "", [])]
        if missing:
            raise ValueError(f"{entry.get('id')}: missing fields {missing}")
        status = entry["status"]
        if status not in STATUSES:
            raise ValueError(f"{entry['id']}: invalid status {status!r}")
        if entry["id"] in seen:
            raise ValueError(f"duplicate capability id: {entry['id']}")
        seen.add(entry["id"])
        hardware = entry["hardware"]
        missing_hw = [field for field in HARDWARE_FIELDS if field not in hardware]
        if missing_hw:
            raise ValueError(f"{entry['id']}: missing hardware fields {missing_hw}")
        if status != "formal":
            continue
        lowered = f"{entry['id']} {entry['category']}".lower()
        if any(word in lowered for word in ("research", "candidate", "experimental", "pilot")):
            raise ValueError(f"{entry['id']}: research or candidate capability cannot be formal")
        if not isinstance(entry["source"], str) or not entry["source"].strip():
            raise ValueError(f"{entry['id']}: formal capability requires a source entry point")


def web_document() -> dict[str, Any]:
    """Document consumed by the web front end and by W13 when it needs the same catalog."""
    return {
        "schema": CATALOG_SCHEMA,
        "generated_from": "production/capability_catalog.py",
        "repo_version": REPO_VERSION,
        "counts": catalog_summary()["counts"],
        "capabilities": catalog(),
    }


def write_web_catalog(path: Path) -> Path:
    """Write deterministic JSON (sorted keys, UTF-8, trailing newline) for reproducible hashes."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(web_document(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    target.write_text(body, encoding="utf-8", newline="\n")
    return target


def _probe_target(target: Path) -> tuple[bool, str]:
    try:
        if target.is_dir():
            marker = target / ".cache" / "huggingface" / "download"
            return True, "既有下載快取" if marker.is_dir() else "目錄存在"
        if target.is_file():
            return True, "檔案存在"
        parent = target.parent
        if parent.is_dir() and target.name in os.listdir(parent):
            return False, "連結目標不存在"
    except OSError as exc:
        return False, f"probe_error:{type(exc).__name__}"
    return False, "未安裝"


def _detect_path(kind: str, rel: str, paths: dict[str, Path]) -> Path | None:
    if kind == "which":
        found = shutil.which(rel)
        return Path(found) if found else None
    if kind == "repo":
        base = paths["repo"]
    elif kind == "model_root":
        base = paths["model_root"]
    elif kind == "vision_root":
        base = paths["vision_root"]
    elif kind == "comfy_flux":
        base = paths["comfy_flux"]
    elif kind == "comfy_h3":
        base = paths["comfy_h3"]
    else:
        return None
    target = base / rel
    if kind == "repo" and not target.exists():
        parts = Path(rel).parts
        if parts and parts[0] in {".tools", ".runtime"}:
            shared = shared_root(parts[0]) / Path(*parts[1:])
            if shared.exists():
                return shared
    return target


def installed_report() -> dict[str, Any]:
    """Lightweight, read-only install detection through resolvers; degrades instead of raising."""
    paths = resolve_paths()
    capabilities: dict[str, Any] = {}
    errors: list[str] = []
    for entry in _ENTRIES:
        detect = entry.get("detect")
        if not detect:
            capabilities[entry["id"]] = {"installed": None, "path": None, "evidence": "no local component"}
            continue
        kind, rel = detect
        if kind == "cloud":
            capabilities[entry["id"]] = {"installed": None, "path": None,
                                          "evidence": "雲端能力：以服務與費用設定為準"}
            continue
        try:
            target = _detect_path(kind, rel, paths)
        except OSError as exc:
            errors.append(f"{entry['id']}: {type(exc).__name__}")
            target = None
        if target is None:
            capabilities[entry["id"]] = {"installed": False, "path": None, "evidence": "未安裝"}
            continue
        installed, evidence = _probe_target(target)
        capabilities[entry["id"]] = {
            "installed": installed,
            "path": str(target) if kind == "which" else None,
            "evidence": evidence,
        }
    return {
        "schema": "ls5-capability-install-report-v1",
        "model_root": str(paths["model_root"]),
        "vision_root": str(paths["vision_root"]),
        "repo": str(paths["repo"]),
        "capabilities": capabilities,
        "degraded": bool(errors),
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LS5 shared capability catalog")
    parser.add_argument("--json", action="store_true", help="print the full JSON catalog")
    parser.add_argument("--summary", action="store_true", help="print status counts")
    parser.add_argument("--check", action="store_true", help="validate the catalog and exit")
    parser.add_argument("--installed", action="store_true", help="print read-only install detection")
    parser.add_argument("--write-web", type=Path, default=None, help="write web/capabilities.json")
    args = parser.parse_args(argv)
    exit_code = 0
    if args.check:
        try:
            catalog()
            print(f"ok: {catalog_summary()}")
        except ValueError as exc:
            print(f"invalid: {exc}")
            exit_code = 1
    if args.installed:
        print(json.dumps(installed_report(), ensure_ascii=False, indent=2))
    if args.write_web is not None:
        print(str(write_web_catalog(args.write_web)))
    if args.json:
        print(json.dumps(catalog(), ensure_ascii=False, indent=2, sort_keys=True))
    if not (args.check or args.installed or args.write_web is not None or args.json):
        print(json.dumps(catalog_summary(), ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
