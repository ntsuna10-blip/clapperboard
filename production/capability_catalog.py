"""Single shared capability catalog for adaptive deployment (W12), onboarding (W10) and the technical wiki (W13).

The data is derived from inventories and entry points that already exist in this repository, so no
second catalog is created: `production/skill_contracts.json`, `production/provider_hub.py`,
`production/comfy_workflow_studio.py`, `production/adaptive_router.py`, `production/control_center.py`
and the modules under `production/`.

Status vocabulary is fixed. Research prototypes and isolated candidates can never be `formal`.
Machine paths are resolved through the existing settings/resolvers (`ls5_paths.MODEL_ROOT` or
`LS5_MODEL_DIR`, `LS5_VISION_DIR`, `LS5_COMFY_DESKTOP_DIR`); nothing here pins a developer machine.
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
        id="script.qwen35_4b_local", name="本機 Qwen3.5-4B 文字模型",
        status="retired", category="generation", roles=("llm",),
        purpose="本機產生分鏡文字、字幕草稿與語意整理。",
        scenarios=("字幕草稿", "分鏡文字", "提詞整理"),
        hardware=(8, 0, 3, ("cpu",)),
        license=_MODEL_LICENSE, deps=("llama-server（.runtime）", "Qwen3.5-4B Q4_K_M GGUF"),
        limits="4B 等級；長篇與高難度創作仍以人工或雲端為準。已退役（llama.cpp）；本機文字模型不再提供，語音與字幕辨識由 asr.faster-whisper（本機 ASR）插件負責。",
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
        limits="審查輔助；最終採用仍須人工或既有驗片入口。已退役（llama.cpp）；本機視覺審查不再提供，生成由 npr.illustration／blender.npr-scene 插件負責，審查回歸人工與既有驗片入口。",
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
    for entry in catalog():
        if entry["id"] == capability_id:
            return entry
    raise KeyError(capability_id)


def capabilities_by_role(role: str, *, statuses: tuple[str, ...] = ("formal", "optional")) -> list[dict[str, Any]]:
    return [entry for entry in catalog() if role in entry["roles"] and entry["status"] in statuses]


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
