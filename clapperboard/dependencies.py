"""Optional engine and model installation: status, hardware-matched ComfyUI install, pinned model download.

Nothing here runs without an explicit user request. Existing installs are reused, never duplicated.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import tarfile
import tempfile
import threading
import time
import traceback
import urllib.request
from urllib.error import HTTPError, URLError
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
import zipfile
from pathlib import Path

from clapperboard import comfy_locate, headless
from clapperboard.tool_paths import ROOT, models_root

COMFYUI_TAG = "v0.47.0"
COMFYUI_ZIP = f"https://github.com/comfyanonymous/ComfyUI/archive/refs/tags/{COMFYUI_TAG}.zip"
# Pinned custom nodes a fresh install must fetch itself; archives are the codeload tarballs.
FOLEY_NODE_URL = ("https://codeload.github.com/phazei/ComfyUI-HunyuanVideo-Foley/tar.gz/"
                  "afd2960b8ad9036a9f55a15daf514112ff68e010")
KREA_NODE_URL = ("https://codeload.github.com/lbouaraba/comfyui-krea2edit/tar.gz/"
                 "13ef60f20828949becada815d3cbc371eb5ccaab")
KREA_NODE_ARCHIVE_SHA256 = "b9d5df4fa3002c96663ad7f4d730f11939d4b6ecf4d16db18892d9cc99f645e3"
UV_ZIP = "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"
TORCH_INDEX = "https://download.pytorch.org/whl/{}"
# Newest first; a wheel index is usable when the driver's CUDA runtime is at least that version.
CUDA_WHEELS = ((13.0, "cu130"), (12.9, "cu129"), (12.8, "cu128"), (12.6, "cu126"))
STATE = ROOT / "runs" / "dependencies"
_lock = threading.Lock()


REGULAR_WEIGHTS = 64 * 10**9
LARGE_RAM_MIB = 32768


def physical_memory():
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class Memory(ctypes.Structure):
                _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
                    (name, ctypes.c_ulonglong)
                    for name in (
                        "total",
                        "available",
                        "total_page",
                        "available_page",
                        "total_virtual",
                        "available_virtual",
                        "extended_virtual",
                    )
                ]

            state = Memory(length=ctypes.sizeof(Memory))
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
                return state.total // 2**20, state.available // 2**20
        else:
            info = dict(re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)\s+kB", Path("/proc/meminfo").read_text(), re.M))
            return tuple(int(info[name]) // 1024 for name in ("MemTotal", "MemAvailable"))
    except (AttributeError, KeyError, OSError, ValueError):
        pass
    return None, None


def hardware() -> dict:
    """Read driver and memory inventory without loading an inference engine."""
    ram, free_ram = physical_memory()
    hw = dict(
        gpu=None,
        cuda=None,
        torch_indexes=["cpu"],
        vram_total_mib=None,
        vram_free_mib=None,
        compute_cap=None,
        blackwell=None,
        ram_total_mib=ram,
        ram_free_mib=free_ram,
    )
    if not (smi := shutil.which("nvidia-smi")):
        return hw

    def query(*args):
        try:
            result = subprocess.run(
                [smi, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3
            )
            return result.stdout if getattr(result, "returncode", 0) == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    text = query("-q")
    name = re.search(r"Product Name\s*:\s*(.+)", text)
    cuda = re.search(r"CUDA (?:UMD )?Version\s*:\s*([0-9]+\.[0-9]+)", text)
    if name:
        hw["gpu"] = name[1].strip()
    if cuda:
        hw["cuda"] = cuda[1]
        hw["torch_indexes"] = [tag for minimum, tag in CUDA_WHEELS if float(cuda[1]) >= minimum] + ["cpu"]
    memory = query("--query-gpu=memory.total,memory.free,compute_cap", "--format=csv,noheader,nounits")
    first = memory.splitlines()[:1]
    if first and len(fields := [value.strip() for value in first[0].split(",")]) == 3:
        hw["vram_total_mib"], hw["vram_free_mib"] = [int(value) if value.isdecimal() else None for value in fields[:2]]
        if re.fullmatch(r"\d+\.\d+", fields[2]):
            hw["compute_cap"] = fields[2]
            hw["blackwell"] = fields[2] in ("12.0", "12.1")
    return hw


def safe_model_path(path):
    path = Path(path)
    retired = Path("D:/OTHER/models")
    if path.is_relative_to(retired) or path.is_relative_to(Path("D:/LS5")):
        raise ValueError(f"Unsupported model root: {path}")
    path = path.resolve()
    if comfy_locate._excluded(path) or path.is_relative_to(retired):
        raise ValueError(f"Unsupported model root: {path}")
    return path


def setup_hint(item):
    code = item.get("reason") or item.get("code", "")
    if code == "runtime_missing" and any(Path(path).name == "basalt.exe" for path in item.get("files", ())):
        return "補齊 Basalt 至 runtime/basalt-640211b，再執行 clapperboard ai-review preflight。"
    if code.startswith("insufficient_"):
        return "換用需求較低的本機模型，或在具備足夠顯示記憶體與 RAM 的電腦重試。"
    return {
        "runtime_missing": "在 Studio「引擎與模型」設定或安裝缺少的引擎，再重新整理。",
        "model_missing": "在 Studio「引擎與模型」設定模型資料夾，或同意下載列出的權重。",
        "weight_hash_mismatch": "換成已校驗的權重，再執行 clapperboard doctor --verify-weights。",
        "model_source_rejected": "確認模型檔與來源正確，再於 Studio 設定模型資料夾。",
        "single_model_root_required": "將此引擎所需權重放在同一個模型資料夾，再回 Studio 重新整理。",
        "requires_allow_large": "選用較小模型，或在確認容量後用 clapperboard dependencies resolve 的 --allow-large。",
        "license_confirmation_required": "閱讀模型授權，並在下載按鈕旁勾選同意。",
        "test_only_noncommercial": "選擇允許正式製片的本機模型。僅做非商業評估時須另行同意條款。",
        "component_license_unresolved": "改選有明確授權的模型。",
        "needs_hf_token": "到模型網站取得讀取權限，再在本機設定 HF_TOKEN。",
        "gated_access_denied": "登入模型網站取得下載權限，再以同一帳號的 HF_TOKEN 重試。",
        "paid_confirmation_required": "在作品「外部服務與額度」設定並授權付費供應者。",
        "paid_budget_required": "在作品「外部服務與額度」設定此供應者的預算。",
        "no_verified_download": "依模型授權與相對路徑自行放入已取得的權重，再刷新 Studio。",
    }.get(code, "執行 clapperboard doctor，依列出的缺件或路徑提示修正後重試。")


def with_setup_hint(item):
    return {**item, "next_step": setup_hint(item)}


def model_search_roots(primary=None, *, runtime=None):
    primary = models_root() if primary is None else Path(primary)
    runtime = comfy_locate.configured()[0] if runtime is None else Path(runtime)
    return list(dict.fromkeys((safe_model_path(primary), safe_model_path(runtime / "models"))))


def execution_roots(requested=None, *, runtime=None):
    roots = model_search_roots(runtime=runtime)
    if requested is not None:
        path = safe_model_path(requested)
        if path not in roots:
            raise ValueError("Use the configured models root or the configured ComfyUI models directory")
        if path != roots[0]:
            return [path, roots[0]]
    return roots


def _existing(module, name, **extra):
    from importlib import import_module

    return {**getattr(import_module(f"clapperboard.{module}"), name), **extra}


def _tela_slots(mode):
    from clapperboard import tela

    spec = tela.MODES[mode]
    return {"checkpoint": spec["checkpoint"], **{f"base_{i}": path for i, path in enumerate(spec["base"])}}


def _h3_slots(mode):
    from clapperboard import tela

    spec = tela.MODES[mode]
    paths = dict(zip(("checkpoint", "clip", "video_vae", "audio_vae"), (spec["checkpoint"], *spec["base"])))
    pins = {local: (repo, revision) for repo, revision, _, local, _, _ in tela.H3_PINS}
    license = "MiniMax H3 Community License"
    license_url = "https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE"
    slots = {}
    for slot, relative in paths.items():
        repo, revision = pins[relative]
        url, checksum, size = tela.MODE_WEIGHTS[relative]
        slots[slot] = {"path": relative, "repository": repo, "revision": revision, "url": url,
                       "sha256": checksum, "size": size, "license": license, "license_url": license_url,
                       "upstream_gate": False, "pin_status": "PINNED_PUBLIC_METADATA"}
    repository, revision = "LBH-123-AI/Minimax_h3_latent_Upscaler", "85a0187096046badc0a71ab6bd6be182ab06c0f4"
    filename = Path(tela.H3_UPSCALE_WEIGHT).name
    slots["latent_upscaler"] = {
        "path": tela.H3_UPSCALE_WEIGHT, "optional": True, "repository": repository, "revision": revision,
        "url": f"https://huggingface.co/{repository}/resolve/{revision}/minimax_h3_latent_upscaler_3d_conv_v1/{filename}",
        "sha256": "4f57821f5837f32f7142b67d815606dbd7550f194e5c769f7d6c3f83b146a5e6", "size": 690592992,
        "license": "Apache-2.0", "license_url": f"https://huggingface.co/{repository}/blob/{revision}/README.md",
        "upstream_gate": False, "pin_status": "PINNED_PUBLIC_METADATA",
    }
    if mode != "ref":
        repository, revision = pins[spec["checkpoint"]]
        slots["turbo"] = {
            "path": tela.H3_TURBO_LORA, "optional": True, "repository": repository, "revision": revision,
            "url": f"https://huggingface.co/{repository}/resolve/{revision}/{tela.H3_TURBO_LORA}",
            "sha256": "2339acdf19bfe123f46b971ea35d367a84adb85de43627e1eceafa5a5b2b111e", "size": 1956193000,
            "license": license, "license_url": license_url, "upstream_gate": False, "pin_status": "PINNED_PUBLIC_METADATA",
        }
    return slots


def _ace_slots():
    from clapperboard import ace_step

    root = ace_step.checkpoint_root()
    return {
        f"weight_{i}": {"path": name, "root": root, "sha256": digest}
        for i, (name, digest) in enumerate(ace_step.WEIGHTS.items())
    }


def _basalt_slots():
    from clapperboard import ai_review

    repository, revision = ai_review.DEFAULT_MODEL_REPO, ai_review.DEFAULT_MODEL_REVISION
    path = ai_review.MODEL_RELATIVE_PATH
    return {"model": {
        "path": path.as_posix(), "size": ai_review.DEFAULT_MODEL_SIZE, "sha256": ai_review.DEFAULT_MODEL_SHA256,
        "repository": repository, "revision": revision,
        "url": f"https://huggingface.co/{repository}/resolve/{revision}/{path.name}",
        "license": "Apache-2.0", "license_url": f"https://huggingface.co/{repository}/tree/{revision}",
        "pin_status": "PINNED_PUBLIC_METADATA", "upstream_gate": None,
    }}


def _strata_slots():
    from clapperboard import strata_runtime

    pin_path = strata_runtime.runtime_root() / "install/integrity.json"
    if not pin_path.is_file():
        return {}
    model_dir = Path("Qwen/Qwen4-35B-A3B-Strata")
    return {name: {"path": (model_dir / name).as_posix(), "sha256": sha}
            for name, sha in json.loads(pin_path.read_bytes())["models"].items()}


def _pinned(name):
    return pinned_models()[name]


def _candidate(
    id, engine, license, license_url, slots, *, rank=10, gpu=0, ram=0, gated=False, commercial_gate=False, paid=False
):
    return dict(
        id=id,
        engine=engine,
        license=license,
        license_url=license_url,
        gated=gated,
        commercial_gate=commercial_gate,
        paid=paid,
        min_vram_mib=gpu,
        min_ram_mib=ram,
        quality_rank=rank,
        slots=slots,
    )


_FOLEY_SLOTS = (
    ('checkpoint', 'foley', 'hunyuanvideo_foley_xl.pth'),
    ('sync', 'foley', 'synchformer_state_dict.pth'),
    ('vae', 'foley', 'vae_128d_48k.pth'),
    ('siglip_config', 'foley/hub/models--google--siglip2-base-patch16-512/snapshots/a89f5c5093f902bf39d3cd4d81d2c09867f0724b', 'config.json'),
    ('siglip', 'foley/hub/models--google--siglip2-base-patch16-512/snapshots/a89f5c5093f902bf39d3cd4d81d2c09867f0724b', 'model.safetensors'),
    ('clap_config', 'foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'config.json'),
    ('clap_merges', 'foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'merges.txt'),
    ('clap', 'foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'pytorch_model.bin'),
    ('clap_special_tokens', 'foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'special_tokens_map.json'),
    ('clap_tokenizer', 'foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'tokenizer.json'),
    ('clap_tokenizer_config', 'foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'tokenizer_config.json'),
    ('clap_vocab', 'foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'vocab.json'),
)

_FOLEY_CONVERSIONS = {
    "checkpoint": "hunyuanvideo_foley_xl_fp8_e4m3fn.safetensors",
    "sync": "synchformer_state_dict_fp16.safetensors",
    "vae": "vae_128d_48k_fp16.safetensors",
}

COMFY = "comfyui"
APACHE = "Apache-2.0"
MIT = "MIT"
LTX_CONV = "ltx-2.5-video-vae-conv-bf16.safetensors"
WAN_LICENSE = "https://huggingface.co/Wan-AI/Wan2.2-TI2V-5B/blob/main/LICENSE.txt"
FLUX = "https://huggingface.co/black-forest-labs/FLUX.2-klein-4B"
KREA = "https://huggingface.co/krea/Krea-2"
LOCAL_COMFY_MIN = dict(gpu=6000, ram=16000)
UPSCALE = (
    _candidate("lanczos", "ffmpeg", "FFmpeg build terms", "https://ffmpeg.org/legal.html", {}, rank=0),
    _candidate(
        "realesrgan-x2",
        COMFY,
        "BSD-3-Clause",
        "https://github.com/xinntao/Real-ESRGAN/blob/master/LICENSE",
        lambda: {"upscale": _realesrgan()},
        rank=12,
        gpu=2048,
        ram=4096,
    ),
    _candidate(
        "seedvr2-3b-int8",
        COMFY,
        APACHE,
        "https://github.com/ByteDance-Seed/SeedVR",
        {"unet": "diffusion_models/seedvr2_3b_int8_convrot.safetensors", "vae": "vae/seedvr2_ema_vae_fp16.safetensors"},
        rank=23,
        **LOCAL_COMFY_MIN,
    ),
    _candidate(
        "relayvsr-2x",
        COMFY,
        "See installed publisher terms",
        "https://github.com/Comfy-Org/ComfyUI",
        {
            "unet": "diffusion_models/relayvsr_x2_lightx2v_int8_convrot.safetensors",
            "vae": "vae/relayvsr_flash_vae_x2_fp32.safetensors",
        },
        rank=22,
        **LOCAL_COMFY_MIN,
    ),
)


def _realesrgan():
    from clapperboard import upscale

    return {"path": f"upscale_models/{upscale.WEIGHT}", "sha256": upscale.WEIGHT_SHA256, "url": upscale.SOURCE}


def _krea_edit_slots():
    from clapperboard import krea_edit

    return krea_edit.IDENTITY_MODELS | {
        "lora": {
            "path": krea_edit.IDENTITY_MODELS["lora"],
            "sha256": krea_edit.WEIGHT_SHA256,
            "url": krea_edit.LICENSE["weight_source"],
        }
    }


FLUX2_VAE_OPTIONS = (
    "vae/flux2-vae.safetensors",
    {"path": "vae/flux2-vae.safetensors", "size": 336213556, "local_only": True,
     "license_status": "UNRESOLVED"},
)

IMAGE = (
    _candidate(
        "flux2-klein-4b", COMFY, APACHE, FLUX,
        lambda: _existing("image_first", "KLEIN", vae=list(FLUX2_VAE_OPTIONS)),
        rank=18, **LOCAL_COMFY_MIN
    ),
    _candidate(
        "flux3-klein-distilled",
        COMFY,
        "See installed publisher terms",
        "https://huggingface.co/black-forest-labs",
        {
            "unet": "diffusion_models/flux3-image-klein-int8-convrot.safetensors",
            "clip": "text_encoders/qwen3vl_4b_int8_convrot.safetensors",
            "vae": list(FLUX2_VAE_OPTIONS),
            "prompt_upsampler": {
                "path": "text_encoders/qwen3.5_9b_flux3_prompt_upsampler_w4a8.safetensors",
                "optional": True,
            },
        },
        rank=24,
        **LOCAL_COMFY_MIN,
    ),
    _candidate(
        "qwen-image-2.1-turbo",
        COMFY,
        "Qwen Research License",
        "https://huggingface.co/Qwen",
        {
            "unet": "diffusion_models/qwen_image_2.1_turbo_int8_convrot.safetensors",
            "clip": "text_encoders/qwen3vl_8b_int8_convrot.safetensors",
            "vae": "vae/qwen_image_2.1_vae_bf16.safetensors",
        },
        commercial_gate="TEST_ONLY",
        rank=22,
        **LOCAL_COMFY_MIN,
    ),
    _candidate(
        "krea2-turbo",
        COMFY,
        "Krea 2 Community License",
        KREA,
        lambda: _existing("visual", "MODEL_FILES"),
        rank=20,
        **LOCAL_COMFY_MIN,
    ),
    _candidate(
        "krea2-identity-edit",
        COMFY,
        "Identity Edit V2 / Krea 2 Community",
        "https://huggingface.co/conradlocke/krea2-identity-edit",
        _krea_edit_slots,
        commercial_gate="TEST_ONLY",
        **LOCAL_COMFY_MIN,
    ),
)
WAN_I2V = _candidate(
    "wan2.2-5b", COMFY, APACHE, WAN_LICENSE, lambda: _existing("image_first", "WAN"), rank=19, **LOCAL_COMFY_MIN
)
WAN_FLF = _candidate(
    "wan2.2-14b-flf",
    COMFY,
    APACHE,
    WAN_LICENSE,
    lambda: _existing("image_first", "WAN_FLF"),
    rank=19,
    **LOCAL_COMFY_MIN,
)
LTX = _candidate(
    "ltx-2.5-22b-distilled",
    COMFY,
    "LTX-2.5 Community License",
    "https://github.com/Lightricks/LTX-2/blob/b01610b54a9bdb30dba93335257f8226cfacc791/LICENSE-2_x",
    {
        "unet": "diffusion_models/ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors",
        "clip": "text_encoders/gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors",
        "audio_vae": "vae/ltx-2.5-audio-vae-bf16.safetensors",
        "video_vae": [
            {
                "path": f"vae/{LTX_CONV}",
                "vae_mode": "conv",
            },
            {"path": "vae/ltx-2.5-video-vae-bf16.safetensors", "vae_mode": "tiled_diffusion"},
        ],
        "latent_upscaler": {
            "path": "latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors",
            "optional": True,
        },
    },
    rank=24,
    **LOCAL_COMFY_MIN,
)


def _tela(mode):
    return _candidate(
        "tela-h3",
        "tela",
        "MiniMax-H3 / Sfumato Community",
        "https://github.com/sfumato-ai/tela/blob/v0.4.11/LICENSE",
        lambda: _tela_slots(mode),
        rank=21,
        gpu=8000,
        ram=32768,
    )


def _h3_candidates():
    for variant, mode in (("fl2va", "flf"), ("ref2va", "ref")):
        yield _candidate(f"h3-tela-{variant}", "tela", "MiniMax H3 / Sfumato Community",
                         "https://github.com/sfumato-ai/tela/blob/v0.4.11/LICENSE",
                         lambda mode=mode: _h3_slots(mode), gpu=8000, ram=32768)
        yield _candidate(f"h3-comfy-{variant}", COMFY, "MiniMax H3 Community License",
                         "https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE",
                         lambda mode=mode: _h3_slots(mode), gpu=8000, ram=32768)


def _tela_still():
    # MiniMax-H3-Image through Tela's existing still mode; no second image runtime.
    return _candidate(
        "tela-h3-still",
        "tela",
        "MiniMax-H3-Image Community License / Sfumato Community",
        "https://huggingface.co/MiniMaxAI/MiniMax-H3-Image/blob/main/LICENSE",
        lambda: _tela_slots("still"),
        rank=30,
        gpu=11000,
        ram=32768,
    )


VACE = _candidate(
    "wan-vace-1.3b",
    COMFY,
    APACHE,
    WAN_LICENSE,
    lambda: {
        "unet": _pinned("wan-vace-1.3b"),
        "clip": "text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
        "vae": "vae/wan_2.1_vae.safetensors",
    },
    **LOCAL_COMFY_MIN,
)
BASALT = _candidate(
    "basalt-qwen4-35b",
    "basalt",
    "Basalt MIT / model terms",
    "https://github.com/igmhub/basalt",
    _basalt_slots,
    gpu=9000,
    ram=16000,
)
STRATA = _candidate(
    "strata-qwen4-35b", "strata", "MIT / Apache-2.0",
    "https://github.com/Niko1221/Strata", _strata_slots, gpu=6144, ram=40960,
)

CLOUD = _candidate("comfy-cloud", "comfy-cloud", "Comfy Cloud terms", "https://cloud.comfy.org", {}, rank=0, paid=True)
DEEPSEEK = _candidate(
    "deepseek", "deepseek", "DeepSeek API terms", "https://platform.deepseek.com", {}, rank=0, paid=True
)

STABLE_SFX = _candidate(
    "stable-audio-3-sfx",
    COMFY,
    "Stability AI Community License",
    "https://stability.ai/license",
    {
        "checkpoint": "checkpoints/stable_audio_3_small_sfx.safetensors",
        "clip": "text_encoders/t5gemma_b_b_ul2.safetensors",
    },
    **LOCAL_COMFY_MIN,
)

CAPABILITIES = {
    "video_upscale": UPSCALE,
    "image_edit": (*IMAGE, CLOUD),
    "keyframe_render": (*IMAGE, _tela_still(), CLOUD),
    "video_i2v": (WAN_I2V, _tela("i2v"), LTX, CLOUD),
    "video_flf": (WAN_FLF, _tela("flf"), LTX, CLOUD),
    "video_av": (_tela("i2v"), LTX, CLOUD),
    "h3_video": tuple(_h3_candidates()),
    "video_inpaint": (VACE, CLOUD),
    "character_performance": (VACE,),
    "depth_control": (
        _candidate(
            "da3-small",
            COMFY,
            APACHE,
            "https://github.com/ByteDance-Seed/Depth-Anything-3",
            lambda: {"model": _pinned("da3-small")},
            gpu=2048,
            ram=4096,
        ),
    ),
    "audio_sfx": (STABLE_SFX,),
    "audio_score": (
        _candidate(
            "ace-step-1.5",
            "ace-step",
            MIT,
            "https://github.com/ace-step/ACE-Step-1.5/blob/main/LICENSE",
            _ace_slots,
            gpu=4096,
            ram=8192,
        ),
    ),
    "director_llm": (BASALT, STRATA, DEEPSEEK),
    "vision_review": (BASALT, STRATA),
    "background_removal": (
        _candidate(
            "birefnet",
            COMFY,
            MIT,
            "https://github.com/ZhengPeng7/BiRefNet/blob/main/LICENSE",
            {"model": "background_removal/birefnet.safetensors"},
            gpu=2048,
            ram=4096,
        ),
    ),
    "audio_foley": (
        STABLE_SFX,
        _candidate(
            "hunyuanvideo-foley-xl",
            COMFY,
            "LicenseRef-Tencent-Hunyuan-Community",
            "https://huggingface.co/tencent/HunyuanVideo-Foley/blob/3abd4e833b95b8db0fc9c687afc52483a48e9a97/LICENSE",
            {slot: [f"{category}/{name}", f"{category}/{_FOLEY_CONVERSIONS[slot]}"]
             if slot in _FOLEY_CONVERSIONS else f"{category}/{name}"
             for slot, category, name in _FOLEY_SLOTS},
            gpu=8192,
            ram=24576,
            commercial_gate="TEST_ONLY",
        ),
    ),
    "mesh_3d": tuple(
        _candidate(name, "mesh", MIT, url, {}, gpu=4096, ram=8192)
        for name, url in (
            ("triposr", "https://github.com/VAST-AI-Research/TripoSR/blob/main/LICENSE"),
            ("triposg", "https://github.com/VAST-AI-Research/TripoSG/blob/main/LICENSE"),
        )
    ),
    "observed_mask": (
        _candidate(
            "sam2-groundingdino",
            "observed",
            APACHE,
            "https://github.com/facebookresearch/sam2/blob/main/LICENSE",
            {},
            gpu=4096,
            ram=8192,
        ),
    ),
}


# Release 3.2.0 model-catalog-pins.json SHA-256:
# f39097d926f44b6beec5a02d5a1913d74049be98c2af69da971491dab51e56c9
_HUB_PIN_GROUPS = (
    ('foley', 'phazei/HunyuanVideo-Foley', 'f94bbf32576f02b37715f54cdba3a5e82910dde7',
     'Tencent Hunyuan Community', 'https://huggingface.co/phazei/HunyuanVideo-Foley/blob/f94bbf32576f02b37715f54cdba3a5e82910dde7/LICENSE.txt',
     False, 'PINNED_PUBLIC_METADATA', (
        ('foley', _FOLEY_CONVERSIONS['checkpoint'], '',
         3754152400, '37df8a9ad46a9b52f8e073e3d71394e40352478400369ba7db56d793dd0e99b4'),
        ('foley', _FOLEY_CONVERSIONS['sync'], '',
         474981066, '4876e7dc86cd255bcf79540d93838362aed2e8a9d6f4574a92728c9fc699f511'),
        ('foley', _FOLEY_CONVERSIONS['vae'], '',
         743210820, '216fdd5a4c9774417b209a5d1754db5326c9f47375b232cce1333c13b3f239ab'),
    )),
    ('foley', 'tencent/HunyuanVideo-Foley', '3abd4e833b95b8db0fc9c687afc52483a48e9a97',
     'Tencent Hunyuan Community', 'https://huggingface.co/tencent/HunyuanVideo-Foley/blob/3abd4e833b95b8db0fc9c687afc52483a48e9a97/LICENSE',
     False, 'PINNED_PUBLIC_METADATA', (
        ('foley', 'hunyuanvideo_foley_xl.pth', '',
         5854140970, 'cf7e93dca93063942bc22b53d4fe888e9d9d5a1ad7977873b7b2c6b126cf00ca'),
        ('foley', 'vae_128d_48k.pth', '',
         1486465965, '07e6139ff33bd21ba8a7a7f40ed24aab13ac0d100cd686f8a9f3e03dc5251cb1'),
    )),
    ('foley', 'tencent/HunyuanVideo-Foley', '3abd4e833b95b8db0fc9c687afc52483a48e9a97',
     'MIT notice / Tencent release', 'https://huggingface.co/tencent/HunyuanVideo-Foley/blob/3abd4e833b95b8db0fc9c687afc52483a48e9a97/NOTICE',
     False, 'PINNED_PUBLIC_METADATA', (
        ('foley', 'synchformer_state_dict.pth', '',
         950058171, '8aff082f2df5c3bc52759db0c865c7ee772ae6400b860d1b7e90413f2defb67c'),
    )),
    ('foley', 'google/siglip2-base-patch16-512', 'a89f5c5093f902bf39d3cd4d81d2c09867f0724b',
     'Apache-2.0', 'https://huggingface.co/google/siglip2-base-patch16-512/tree/a89f5c5093f902bf39d3cd4d81d2c09867f0724b',
     False, 'PINNED_PUBLIC_METADATA', (
        ('foley/hub/models--google--siglip2-base-patch16-512/snapshots/a89f5c5093f902bf39d3cd4d81d2c09867f0724b', 'config.json', '',
         276, 'a15bc39fbcd92498dea6d5d3cb2b0d8b9ba389d6a3f2b565ea66128a2d141934'),
        ('foley/hub/models--google--siglip2-base-patch16-512/snapshots/a89f5c5093f902bf39d3cd4d81d2c09867f0724b', 'model.safetensors', '',
         1503344520, 'fe0e601c625e69eed8e73500d39e9b6164403fe03db8048e87913c3cefbbb3fe'),
    )),
    ('foley', 'laion/larger_clap_general', 'ada0c23a36c4e8582805bb38fec3905903f18b41',
     'Apache-2.0', 'https://huggingface.co/laion/larger_clap_general/tree/ada0c23a36c4e8582805bb38fec3905903f18b41',
     False, 'PINNED_PUBLIC_METADATA', (
        ('foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'config.json', '',
         643, '6268f76a067e3104bf9001e97d7dcc0fcfb16f3086cfb478ee72d95900d7fc1d'),
        ('foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'merges.txt', '',
         456318, '1ce1664773c50f3e0cc8842619a93edc4624525b728b188a9e0be33b7726adc5'),
        ('foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'pytorch_model.bin', '',
         776444665, '314eb00cce6ad68d25237b8446b659ccdb136ed4672c1bca470f142f72455026'),
        ('foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'special_tokens_map.json', '',
         280, '06e405a36dfe4b9604f484f6a1e619af1a7f7d09e34a8555eb0b77b66318067f'),
        ('foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'tokenizer.json', '',
         2108774, 'dc239041d98de27ffc3975473a1a23e3db4c937b23c138c38bbc66588bd247e5'),
        ('foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'tokenizer_config.json', '',
         1362, 'e2eb445cfdbf4711de620cbdf10478b0423950799e85652d9f28da47066ab86d'),
        ('foley/hub/models--laion--larger_clap_general/snapshots/ada0c23a36c4e8582805bb38fec3905903f18b41', 'vocab.json', '',
         798293, 'ed19656ea1707df69134c4af35c8ceda2cc9860bf2c3495026153a133670ab5e'),
    )),
    (
        'seedvr2',
        'Comfy-Org/SeedVR2',
        'a31b4bb015e3c4c5e0f518cfbe071c808e3929ce',
        'Apache-2.0',
        'https://github.com/ByteDance-Seed/SeedVR/blob/main/LICENSE',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'diffusion_models', 'seedvr2_3b_int8_convrot.safetensors', 'diffusion_models',
                3458259704, 'c3dec8bcc5916843a8a858572970597462e1f2dc598d6dfd818f6cd40f53a157',
            ),
            (
                'vae', 'seedvr2_ema_vae_fp16.safetensors', 'vae',
                501324814, '20678548f420d98d26f11442d3528f8b8c94e57ee046ef93dbb7633da8612ca1',
            ),
        ),
    ),
    (
        'relayvsr',
        'Comfy-Org/RelayVSR',
        '202c35eb0a5bb64b7017d5a09ea9acea87b7a081',
        'Apache-2.0',
        'https://huggingface.co/kopper/RelayVSR/blob/751954dc8adf34aa1d636a39fc548b9089703c85/LICENSE',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'diffusion_models', 'relayvsr_x2_lightx2v_int8_convrot.safetensors', 'diffusion_models',
                5163295248, '240e75e0c17cf2845d559b25254a230ff7458f81449d7a8c5e7e3fb8275c7b3c',
            ),
            (
                'vae', 'relayvsr_flash_vae_x2_fp32.safetensors', 'vae',
                127759464, 'b5bb0339acb5b52545911ea29a51b4c5b805776a779222b5a14591571f42e21c',
            ),
        ),
    ),
    (
        'flux3',
        'black-forest-labs/flux-3-image-klein-comfy',
        '09192d1abae1e57e1a2fcbc5b701cd1d9e2abd51',
        'LicenseRef-FLUX-Kommunity',
        'https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy/blob/09192d1abae1e57e1a2fcbc5b701cd1d9e2abd51/LICENSE.md',
        'auto',
        'GATED_PUBLIC_METADATA_ONLY',
        (
            (
                'diffusion_models', 'flux3-image-klein-int8-convrot.safetensors', 'diffusion_models',
                5827874779, None,
            ),
        ),
    ),
    (
        'flux3',
        'black-forest-labs/flux-3-image-klein-comfy',
        '09192d1abae1e57e1a2fcbc5b701cd1d9e2abd51',
        'LicenseRef-FLUX-Kommunity (package); exact component grant unconfirmed',
        'https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy/blob/09192d1abae1e57e1a2fcbc5b701cd1d9e2abd51/LICENSE.md',
        'auto',
        'GATED_PUBLIC_METADATA_ONLY',
        (
            (
                'text_encoders', 'qwen3vl_4b_int8_convrot.safetensors', 'text_encoders',
                4858559240, None,
            ),
            (
                'text_encoders', 'qwen3.5_9b_flux3_prompt_upsampler_w4a8.safetensors', 'text_encoders',
                6724090780, None,
            ),
            (
                'vae', 'flux2-vae.safetensors', 'vae',
                336211292, None,
            ),
        ),
    ),
    (
        'qwen21',
        'Comfy-Org/Qwen-Image-2.1',
        'aacf31a6d48e707f352ecba714cee0680da3479b',
        'LicenseRef-Qwen-Research',
        'https://huggingface.co/Qwen/Qwen-Image-2.1/blob/d26bb61231c349cf6b7896fa83353113880e1ba3/LICENSE',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'diffusion_models', 'qwen_image_2.1_turbo_int8_convrot.safetensors', 'diffusion_models',
                7256787829, '8144a0182964aa8403ad6dbc011db837304167d235161b9aabaa8532e967314c',
            ),
            (
                'vae', 'qwen_image_2.1_vae_bf16.safetensors', 'vae',
                675509688, 'bb21f7473051e1ac368515dd3f2e15cd44d7a11748ee8823e1ddca3e4876b7c9',
            ),
        ),
    ),
    (
        'qwen21',
        'Comfy-Org/Qwen-Image-2.1',
        'aacf31a6d48e707f352ecba714cee0680da3479b',
        'LicenseRef-Qwen-Research (package); exact component grant unconfirmed',
        'https://huggingface.co/Qwen/Qwen-Image-2.1/blob/d26bb61231c349cf6b7896fa83353113880e1ba3/LICENSE',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'text_encoders', 'qwen3vl_8b_int8_convrot.safetensors', 'text_encoders',
                9350798360, '8bfd0f6e12abf2d2d697ecc888e5e90b0d6741d6708f05799f53afa560452e8f',
            ),
        ),
    ),
    (
        'ltx25',
        'Lightricks/LTX-2.5',
        '69ecadd4932572caf956135d41cbcdbd697aa442',
        'LicenseRef-LTX-2.x-Community',
        'https://github.com/Lightricks/LTX-2/blob/b01610b54a9bdb30dba93335257f8226cfacc791/LICENSE-2_x',
        'auto',
        'GATED_PUBLIC_METADATA_ONLY',
        (
            (
                'diffusion_models', 'ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors', 'diffusion_models',
                21504034224, None,
            ),
            (
                'vae', 'ltx-2.5-video-vae-bf16.safetensors', 'vae',
                1472223346, None,
            ),
            (
                'vae', 'ltx-2.5-audio-vae-bf16.safetensors', 'vae',
                364866540, None,
            ),
            (
                'latent_upscale_models', 'ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors', 'latent_upscale_models',
                995778752, None,
            ),
        ),
    ),
    (
        'ltx25',
        'Lightricks/LTX-2.5',
        '69ecadd4932572caf956135d41cbcdbd697aa442',
        'LicenseRef-LTX-2.x-Community',
        'https://github.com/Lightricks/LTX-2/blob/b01610b54a9bdb30dba93335257f8226cfacc791/LICENSE-2_x',
        'auto',
        'GATED_AUTHORIZED_ARTIFACT',
        (
            (
                'vae', 'ltx-2.5-video-vae-conv-bf16.safetensors', 'vae',
                1452269922, '685b06ee3d9b2039647698fc4ea33175112462fc374e2777312c907897dfce8d',
            ),
        ),
    ),
    (
        'ltx25',
        'Lightricks/LTX-2.5',
        '69ecadd4932572caf956135d41cbcdbd697aa442',
        'LicenseRef-LTX-2.x-Community (package); Gemma 4 base Apache-2.0',
        'https://github.com/Lightricks/LTX-2/blob/b01610b54a9bdb30dba93335257f8226cfacc791/LICENSE-2_x',
        'auto',
        'GATED_PUBLIC_METADATA_ONLY',
        (
            (
                'text_encoders', 'gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors', 'text_encoders',
                15372969374, None,
            ),
        ),
    ),
    (
        'stable_audio',
        'Comfy-Org/stable-audio-3',
        '75aad8836271cb5a5123fb58304fae5d3bb4b0f9',
        'LicenseRef-Stability-AI-Community',
        'https://huggingface.co/stabilityai/stable-audio-3-small-sfx/blob/05ca3857881c94a2b84026b1111c537d78f5f9f0/LICENSE.md',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'checkpoints', 'stable_audio_3_small_sfx.safetensors', 'checkpoints',
                2270384940, 'ed9cf1b6172f1a8c2921a9560c21109ff3239524563ced9dce6dcdef41e2f515',
            ),
        ),
    ),
    (
        'stable_audio',
        'Comfy-Org/stable-audio-3',
        '75aad8836271cb5a5123fb58304fae5d3bb4b0f9',
        'LicenseRef-Gemma-Terms-of-Use',
        'https://ai.google.dev/gemma/terms',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'text_encoders', 't5gemma_b_b_ul2.safetensors', 'text_encoders',
                1187264003, '1e1eba25be8872edb0d3c6335c6658fd6388e7b14b60da6e454e404cfcd8150e',
            ),
        ),
    ),
    (
        'birefnet',
        'Comfy-Org/BiRefNet',
        '884af709e9b795d89dafbf97f29c8d6a2386f5c6',
        'MIT',
        'https://github.com/ZhengPeng7/BiRefNet/blob/main/LICENSE',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'background_removal', 'birefnet.safetensors', 'background_removal',
                444473596, '9ab37426bf4de0567af6b5d21b16151357149139362e6e8992021b8ce356a154',
            ),
        ),
    ),
    (
        'krea',
        'Comfy-Org/Krea-2',
        '588feaf955b08b9ac4723eeb751752ab045dba71',
        'LicenseRef-Krea-2-Community',
        'https://huggingface.co/Comfy-Org/Krea-2/blob/588feaf955b08b9ac4723eeb751752ab045dba71/LICENSE.pdf',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'diffusion_models', 'krea2_turbo_fp8_scaled.safetensors', 'diffusion_models',
                13141730784, 'eb4dd8c612cfd10f64f25b057e6e6bbcb5737c94a7372177e456dbf7579502f1',
            ),
        ),
    ),
    (
        'krea',
        'Comfy-Org/Krea-2',
        '588feaf955b08b9ac4723eeb751752ab045dba71',
        'Apache-2.0',
        'https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct/blob/ebb281ec70b05090aa6165b016eac8ec08e71b17/LICENSE',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'text_encoders', 'qwen3vl_4b_fp8_scaled.safetensors', 'text_encoders',
                5242467968, '54bd5144df0bbc25dd6ccadfcb826b521445a1b06ae5a42570bdd2974ca87094',
            ),
        ),
    ),
    (
        'krea',
        'Comfy-Org/Wan-2.1',
        'd6258323e18f14c60d37899da97ca555f3118259',
        'Apache-2.0',
        'https://huggingface.co/Wan-AI/Wan2.1-T2V-1.3B/blob/main/LICENSE.txt',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'vae', 'wan_2.1_vae.safetensors', 'split_files/vae',
                253815318, '2fc39d31359a4b0a64f55876d8ff7fa8d780956ae2cb13463b0223e15148976b',
            ),
        ),
    ),
    (
        'wan22',
        'Comfy-Org/Wan-2.2',
        '5df3a4a3ed0628002308022198249dbbbd045d09',
        'Apache-2.0',
        'https://huggingface.co/Wan-AI/Wan2.2-TI2V-5B/blob/921dbaf3f1674a56f47e83fb80a34bac8a8f203e/LICENSE.txt',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'diffusion_models', 'wan2.2_ti2v_5B_fp16.safetensors', 'split_files/diffusion_models',
                9999658848, '456f901338bd9eadbded3828b819109a9b68e8a525ca5cf8d0049a69fcfeca1e',
            ),
            (
                'diffusion_models', 'wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors', 'split_files/diffusion_models',
                14294742832, '6122e79d55e0f235698d11d657f3b196c5273c830da00b2b013c5a048d5e6a42',
            ),
            (
                'diffusion_models', 'wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors', 'split_files/diffusion_models',
                14294742832, '5471a457b6ac404202a5fbe6c11595a3d5641fc766b00f38763f72303fffc21e',
            ),
            (
                'text_encoders', 'umt5_xxl_fp8_e4m3fn_scaled.safetensors', 'split_files/text_encoders',
                6735906897, 'c3355d30191f1f066b26d93fba017ae9809dce6c627dda5f6a66eaa651204f68',
            ),
            (
                'vae', 'wan2.2_vae.safetensors', 'split_files/vae',
                1409400960, 'e40321bd36b9709991dae2530eb4ac303dd168276980d3e9bc4b6e2b75fed156',
            ),
            (
                'vae', 'wan_2.1_vae.safetensors', 'split_files/vae',
                253815318, '2fc39d31359a4b0a64f55876d8ff7fa8d780956ae2cb13463b0223e15148976b',
            ),
        ),
    ),
    (
        'flux2',
        'black-forest-labs/FLUX.2-klein-4b-fp8',
        '5b4408e59397a4a37ccb46afe426d8ed86379441',
        'Apache-2.0',
        'https://huggingface.co/black-forest-labs/FLUX.2-klein-4b-fp8/blob/5b4408e59397a4a37ccb46afe426d8ed86379441/LICENSE.md',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'diffusion_models', 'flux-2-klein-4b-fp8.safetensors', '',
                4070624520, '97ed34fe0567e436200f2faee3939b88f2b5d99f8af2a4dc16532c4245c0ccb6',
            ),
        ),
    ),
    (
        'flux2',
        'Comfy-Org/Flux-2-Klein-4B',
        '5b3abca5c0dc1ecd4eaf3340868d09063fc1c965',
        'Apache-2.0',
        'https://huggingface.co/Qwen/Qwen3-4B/blob/1cfa9a7208912126459214e8b04321603b3df60c/LICENSE',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'text_encoders', 'qwen_3_4b.safetensors', 'split_files/text_encoders',
                8044982048, '6c671498573ac2f7a5501502ccce8d2b08ea6ca2f661c458e708f36b36edfc5a',
            ),
        ),
    ),
    (
        'flux2',
        'Comfy-Org/Flux-2-Klein-4B',
        '5b3abca5c0dc1ecd4eaf3340868d09063fc1c965',
        'Apache-2.0',
        'https://huggingface.co/black-forest-labs/FLUX.2-klein-4b-fp8/blob/5b4408e59397a4a37ccb46afe426d8ed86379441/LICENSE.md',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'vae', 'flux2-vae.safetensors', 'split_files/vae',
                336211292, '868fe7b343cc8f3a19dbcfcafbc3d5f888802be3f89bd81b65b3621a066ce8f3',
            ),
        ),
    ),
    (
        'krea_edit',
        'conradlocke/krea2-identity-edit',
        'f33b26291c640e8ec50b0da420bfee3c9a660daa',
        'LicenseRef-Krea2-Identity-Edit-V2 AND LicenseRef-Krea-2-Community',
        'https://huggingface.co/conradlocke/krea2-identity-edit/blob/f33b26291c640e8ec50b0da420bfee3c9a660daa/LICENSE_V2.md',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'loras', 'krea2_identity_edit_v2.safetensors', '',
                1828285728, 'c53843f9451963a6cb3c22dc4975205056b93a6575fb9347dd2bc6e055ef9877',
            ),
        ),
    ),
    (
        'krea_edit',
        'Comfy-Org/Qwen-Image',
        '1f12b17be14c89b026c51a91d67c32f84bb047bc',
        'Apache-2.0',
        'https://huggingface.co/Qwen/Qwen-Image/blob/75e0b4be04f60ec59a75f475837eced720f823b6/LICENSE',
        False,
        'PINNED_PUBLIC_METADATA',
        (
            (
                'vae', 'qwen_image_vae.safetensors', 'split_files/vae',
                253806246, 'a70580f0213e67967ee9c95f05bb400e8fb08307e017a924bf3441223e023d1f',
            ),
        ),
    ),
)


def candidate_slots(candidate):
    slots = candidate["slots"]
    families = _PIN_FAMILIES.get(candidate["id"], ())
    resolved = {}
    for slot, value in (slots() if callable(slots) else slots).items():
        resolved[slot] = []
        for alternative in value if isinstance(value, list) else [value]:
            option = {"path": alternative} if isinstance(alternative, str) else dict(alternative)
            if not option.get("local_only"):
                for family in families:
                    if pin := UPSTREAM_PINS.get((family, option["path"])):
                        option.update(pin)
                        break
            resolved[slot].append(option)
    return resolved


def _hub_pins():
    pins = {}
    for family, repo, revision, license_id, license_url, gate, status, artifacts in _HUB_PIN_GROUPS:
        for category, name, prefix, size, sha256 in artifacts:
            local = f"{category}/{name}"
            remote = f"{prefix}/{name}" if prefix else name
            pins[family, local] = {
                "repository": repo,
                "revision": revision,
                "url": f"https://huggingface.co/{repo}/resolve/{revision}/{remote}",
                "size": size,
                "sha256": sha256,
                "license": license_id,
                "license_url": license_url,
                "gated": bool(gate),
                "upstream_gate": gate,
                "pin_status": status,
                "lfs": bool(gate) and sha256 is None,
            }
    return pins


UPSTREAM_PINS = _hub_pins()
_PIN_FAMILIES = {
    "seedvr2-3b-int8": ("seedvr2",),
    "relayvsr-2x": ("relayvsr",),
    "flux2-klein-4b": ("flux2",),
    "flux3-klein-distilled": ("flux3",),
    "qwen-image-2.1-turbo": ("qwen21",),
    "ltx-2.5-22b-distilled": ("ltx25",),
    "stable-audio-3-sfx": ("stable_audio",),
    "birefnet": ("birefnet",),
    "hunyuanvideo-foley-xl": ("foley",),
    "krea2-turbo": ("krea",),
    "krea2-identity-edit": ("krea_edit", "krea"),
    "wan2.2-5b": ("wan22",),
    "wan2.2-14b-flf": ("wan22",),
    "wan-vace-1.3b": ("krea", "wan22"),
    }


def pinned_models() -> dict:
    """Weights with a pinned source, revision, checksum and license text (download-capable)."""
    from clapperboard import depth_control

    models = {}
    for name, model in depth_control.MODELS.items():
        path = model.get("repository_prefix", "") + model["path"]
        models[name] = {
            "path": model["path"],
            "license": model["license"],
            "url": f"https://huggingface.co/{model['repository']}/resolve/{model['revision']}/{path}",
            "sha256": model["sha256"],
            "license_url": model["license_source"],
            "license_sha256": model["license_sha256"],
        }
    return models


def _runtime_missing(candidate):
    engine = candidate["engine"]
    if engine == COMFY:
        runtime, python = comfy_locate.configured()
        paths = [runtime / "main.py", python]
        if candidate["id"] == "hunyuanvideo-foley-xl":
            from clapperboard.sound import FOLEY_NODE_NAME

            paths.append(runtime / "custom_nodes" / FOLEY_NODE_NAME / "__init__.py")
        if candidate["id"].startswith("h3-comfy-"):
            paths.append(runtime / "comfy_extras" / "nodes_minimax_h3.py")
        if candidate["id"] == "h3-comfy-ref2va":
            from clapperboard.tela import H3_TINY_NODE

            paths.append(runtime / "custom_nodes" / H3_TINY_NODE / "__init__.py")
        return [str(path) for path in paths if not path.is_file()]
    if engine == "tela":
        from clapperboard import tela

        return [
            reason
            for found, reason in (
                (tela.binary().is_file(), "tela.exe"),
                (tela.tokenizer_path(models_root()), "Qwen2 tokenizer"),
            )
            if not found
        ]
    if engine == "basalt":
        from clapperboard import ai_review

        return [str(p) for p in (ai_review.DEFAULT_BASALT_DIR / "bin/basalt.exe",) if not p.is_file()]
    if engine == "strata":
        from clapperboard import strata_runtime

        return strata_runtime.missing_paths()
    if engine in ("ace-step", "observed"):
        from clapperboard import diagnose

        probe = diagnose.probe_sound if engine == "ace-step" else diagnose.probe_observed
        info = probe()
        return [] if info["available"] else info["missing"] or [f"{engine} weights"]
    if engine == "ffmpeg":
        from clapperboard.produce import FFMPEG, FFPROBE

        return [str(p) for p in (FFMPEG, FFPROBE) if not Path(p).is_file()]
    if engine == "mesh":
        return ["Supply the existing mesh worker --python, --upstream and --weights paths"]
    return []


def _token():
    value = os.environ.get("HF_TOKEN")
    if value is None:
        try:
            value = (Path.home() / ".cache/huggingface/token").read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return None
    return value.strip() or None


def _evidence_for(identifier):
    from clapperboard import operational_knowledge as k

    names = {
        identifier,
        {"tela-h3": "engine-tela", "basalt-qwen4-35b": "basalt-structured", "ace-step-1.5": "ace-step-score"}.get(
            identifier
        ),
    }
    if not k.INDEX.is_file():
        return []
    return [
        row["id"]
        for row in k.rows("capability")
        if row["id"].partition(":")[2] in names and k.verify(row)["status"] == "OK"
    ]


def _model_file(option, roots, *, source_check=True):
    path = Path(option["path"])
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Unsafe model slot: {path}")
    for root in (Path(option["root"]),) if "root" in option else roots:
        root = safe_model_path(root)
        candidate = safe_model_path(root / path)
        if not candidate.is_relative_to(root):
            raise ValueError(f"Model slot escapes its root: {path}")
        if candidate.is_file() and (size := candidate.stat().st_size) > 0:
            if option.get("size", size) != size:
                continue
            if source_check and candidate.suffix.lower() == ".safetensors":
                from clapperboard import visual

                visual.check_model_source(candidate)
            return candidate, size
    return None, 0


def installed_model(relative, *, primary=None, runtime=None, check_source=True):
    roots = model_search_roots(primary, runtime=runtime)
    path, _ = _model_file({"path": str(relative)}, roots, source_check=check_source)
    return path or roots[0] / relative


def model_bundle(directory, legacy, markers):
    """Choose one root. A present primary bundle must pass the engine's existing verification."""
    base = safe_model_path(models_root())
    primary = safe_model_path(base / directory)
    if not primary.is_relative_to(base):
        raise ValueError(f"Model bundle escapes its configured root: {primary}")
    if any((primary / name).exists() for name in markers):
        return primary
    old = safe_model_path(legacy)
    return old if old.is_dir() else primary


def observed_runtime(runtime=None):
    from clapperboard import observed_worker

    runtime = comfy_locate.configured()[0] if runtime is None else Path(runtime)
    parent = runtime.resolve().parent
    models = model_bundle("observed", parent / "observed-models", observed_worker.PINS)
    return parent / "observed-python/python.exe", models


def _evaluate(
    candidate, roots, hw, selected_optional, accept_license, allow_large, allow_paid, *, check_sources=True, denied=()
):
    interventions, blockers, files, selected, missing, model_pins, model_artifacts = [], [], {}, {}, {}, {}, {}
    total = 0
    slots = candidate_slots(candidate)
    used_paths = set()
    for slot, alternatives in slots.items():
        if all(alt.get("optional") for alt in alternatives) and slot not in selected_optional:
            continue
        model_pins[slot] = [
            {key: alt[key] for key in (
                "path", "repository", "revision", "url", "size", "sha256",
                "license", "license_url", "upstream_gate", "pin_status",
            )}
            for alt in alternatives if "pin_status" in alt
        ]
        if not model_pins[slot]:
            del model_pins[slot]
        for index, option in enumerate(alternatives):
            if option.get("pin_status") == "UNRESOLVED_COMPONENT_LICENSE":
                blockers.append({
                    "code": "component_license_unresolved", "slot": slot,
                    "path": option["path"], "license_url": option["license_url"],
                })
                break
            try:
                path, size = _model_file(option, roots, source_check=check_sources)
            except (OSError, ValueError, TypeError) as exc:
                blockers.append({"code": "model_source_rejected", "slot": slot, "detail": str(exc)})
                break
            if path:
                files[slot] = str(path)
                selected[slot] = option["path"]
                artifact = {"size": size, "source": "local"}
                if option.get("local_only"):
                    artifact["source"] = "local_variant"
                    if "license_status" in option:
                        artifact["license_status"] = option["license_status"]
                elif option.get("pin_status"):
                    artifact.update({
                        "upstream_revision": option["revision"],
                        "expected_sha256": option["sha256"],
                    })
                model_artifacts[slot] = artifact
                if path not in used_paths:
                    total += size
                    used_paths.add(path)
                if index and alternatives[0]["path"] != option["path"] and alternatives[0].get("gated"):
                    if slot in denied:
                        reason = "gated_access_denied"
                    elif not _token():
                        reason = "needs_hf_token"
                    elif not accept_license:
                        reason = "license_confirmation_required"
                    else:
                        reason = "preferred_model_not_installed"
                    interventions.append(
                        {
                            "code": "preferred_slot_blocked",
                            "slot": slot,
                            "reason": reason,
                            "preferred": alternatives[0]["path"],
                            "selected": option["path"],
                        }
                    )
                break
        else:
            option = alternatives[0]
            missing[slot] = option["path"]
            if option.get("gated"):
                reason = (
                    "gated_access_denied" if slot in denied else
                    "license_confirmation_required" if not accept_license else
                    "needs_hf_token" if not _token() else None
                )
                if reason:
                    interventions.append({
                        "code": "download_blocked", "slot": slot, "reason": reason,
                        "path": option["path"], "license_url": option["license_url"],
                    })
    for memory, minimum in (("vram", candidate["min_vram_mib"]), ("ram", candidate["min_ram_mib"])):
        amount = hw.get(f"{memory}_total_mib")
        if not candidate["paid"] and amount is not None and amount < minimum:
            blockers.append({"code": f"insufficient_{memory}", "required_mib": minimum, "observed_mib": amount})
    if candidate["engine"] == "tela" and files and not any(
        all(Path(path).is_relative_to(root) for path in files.values()) for root in roots
    ):
        blockers.append({"code": "single_model_root_required", "engine": "tela"})
    runtime = _runtime_missing(candidate)
    if runtime:
        blockers.append({"code": "runtime_missing", "files": runtime})
    if candidate["paid"]:
        blockers.append(
            {
                "code": "paid_budget_required" if allow_paid else "paid_confirmation_required",
                "provider": candidate["engine"],
                "action": "Authorize the work via external_budget.require",
            }
        )
    if candidate["commercial_gate"] == "TEST_ONLY" and not accept_license:
        blockers.append(
            {"code": "test_only_noncommercial", "action": "Explicitly accept the noncommercial evaluation terms"}
        )
    large = total > REGULAR_WEIGHTS
    if large and not allow_large:
        blockers.append({"code": "requires_allow_large", "bytes": total})
    if large and hw.get("ram_total_mib") is not None and hw["ram_total_mib"] < LARGE_RAM_MIB:
        blockers.append({"code": "insufficient_large_stack_ram", "required_mib": LARGE_RAM_MIB})
    evidence = _evidence_for(candidate["id"]) if check_sources and not missing and not blockers else []
    vae_mode = next(
        (
            o.get("vae_mode")
            for o in slots.get("video_vae", ())
            if selected.get("video_vae") == o["path"]
        ),
        None,
    )
    flags = {
        "vae_mode": vae_mode,
        "decoder": {"conv": "VAEDecode", "tiled_diffusion": "VAEDecodeTiled"}.get(vae_mode),
        "quantization": ("fp8_e4m3fn" if candidate["id"] == "hunyuanvideo-foley-xl" else
                         "int8" if any("int8" in name.lower() for name in selected.values()) else None),
        "tiling": vae_mode == "tiled_diffusion",
        "ram_mib": LARGE_RAM_MIB if large else None,
    }
    license = {key: candidate[key] for key in ("license", "license_url", "gated", "commercial_gate")}
    license["gated"] = license["gated"] or any(
        alt.get("gated") for options in slots.values() for alt in options
    )
    memory_wait = [
        name
        for name, minimum in (("vram", candidate["min_vram_mib"]), ("ram", candidate["min_ram_mib"]))
        if hw.get(f"{name}_free_mib") is not None and hw[f"{name}_free_mib"] < minimum
    ]
    return dict(
        id=candidate["id"],
        engine=candidate["engine"],
        ready=not missing and not blockers,
        files=files,
        model_names=selected,
        model_pins=model_pins,
        model_artifacts=model_artifacts,
        missing=missing,
        blockers=blockers,
        interventions=interventions,
        weights_bytes=total,
        tier="large" if large else "regular",
        runtime_flags=flags,
        hardware={**hw, "min_vram_mib": candidate["min_vram_mib"], "min_ram_mib": candidate["min_ram_mib"]},
        compatibility={"runtime_missing": runtime, "slots_missing": missing, "wait_for_free_memory": memory_wait},
        license=license,
        quality={"rank": candidate["quality_rank"], "verified_evidence": evidence},
        cost={"paid": candidate["paid"], "authorized": False if candidate["paid"] else True},
        unload_policy="POST /free then supervised process exit" if candidate["engine"] == COMFY else "worker exit",
    )


_DEFAULT_CANDIDATE_ORDER = {
    "video_upscale": ("relayvsr-2x",),
    "image_edit": ("flux2-klein-4b", "flux3-klein-distilled"),
    "keyframe_render": ("tela-h3-still", "flux2-klein-4b", "flux3-klein-distilled"),
    "video_flf": ("wan2.2-14b-flf",),
    "audio_foley": ("stable-audio-3-sfx",),
}

# Execution stays with the owning command. These entries attach discovery and evidence to resolver IDs.
_WORKFLOW_ENTRYPOINTS = {
    "lanczos": ("visual upscale --method lanczos", "workflow-bsai-vsr"),
    "realesrgan-x2": ("visual upscale --method realesrgan-x2", "realesrgan-x2"),
    "seedvr2-3b-int8": ("visual upscale --method seedvr2-3b-int8", "workflow-bsai-vsr"),
    "relayvsr-2x": ("visual upscale --method relayvsr-2x", "workflow-bsai-vsr"),
    "flux2-klein-4b": ("visual shot-image --provider klein", "workflow-wave2-image"),
    "tela-h3-still": ("tela render still", "engine-tela"),
    "flux3-klein-distilled": ("visual shot-image --provider flux3", "workflow-wave2-image"),
    "qwen-image-2.1-turbo": ("visual shot-image --provider qwen21 --noncommercial", "workflow-wave2-image"),
    "krea2-turbo": ("visual generate", "ls5-independent-production"),
    "krea2-identity-edit": ("visual shot-image --provider krea2edit", "krea2edit-identity-v2"),
    "wan2.2-5b": ("visual shot-video", "wan-5b-i2v"),
    "wan2.2-14b-flf": ("visual shot-video --end-image-receipt", "wan-14b-flf2v"),
    "tela-h3": ("tela render", "engine-tela"),
    "h3-tela-fl2va": ("visual workflow h3 --backend tela", "engine-tela"),
    "h3-tela-ref2va": ("visual workflow h3 --backend tela", "engine-tela"),
    "h3-comfy-fl2va": ("visual workflow h3 --backend comfy", None),
    "h3-comfy-ref2va": ("visual workflow h3 --backend comfy", None),
    "ltx-2.5-22b-distilled": ("visual ltx25", "workflow-wave2-motion"),
    "wan-vace-1.3b": ("visual wan-vace", "workflow-wave2-motion"),
    "da3-small": ("visual workflow native", "workflow-control-maps"),
    "birefnet": ("visual workflow native", "workflow-control-maps"),
    "stable-audio-3-sfx": ("visual workflow native", "workflow-stable-audio"),
    "hunyuanvideo-foley-xl": ("visual workflow native", "hunyuanvideo-foley-xl"),
    "ace-step-1.5": ("sound generate", "ace-step-score"),
    "comfy-cloud": ("visual workflow run --target cloud", None),
}

_WORKFLOW_ROUTE_NOTES = {
    "lanczos": "Faithful CPU baseline; visual upscale still defaults to Lanczos unless AI/auto is requested.",
    "seedvr2-3b-int8": "Texture alternative; the BSAI clip preserved slightly more reference structure than RelayVSR.",
    "realesrgan-x2": "Lower-VRAM alternative in the Wave 2 comparison.",
    "relayvsr-2x": "Automatic temporal candidate. Verify source audio, locked dimensions and exact frame count.",
    "flux2-klein-4b": "An installed local VAE variant keeps separate identity and license evidence.",
    "flux3-klein-distilled": "Composition candidate; respect the adopted keyframe and artifact-specific grants.",
    "qwen-image-2.1-turbo": "Explicit noncommercial evaluation only.",
    "krea2-identity-edit": "TEST_ONLY identity-edit candidate; pinned optional custom node.",
    "wan-vace-1.3b": "Patch a supplied frame interval and mask; composite when outside pixels must be identical.",
    "da3-small": "RGB depth fallback; prefer the original camera's Blender depth for deterministic scenes.",
    "ltx-2.5-22b-distilled": "Optional audio/video generation with conv VAE first; verify timing before delivery.",
    "hunyuanvideo-foley-xl": "Local, video-conditioned XL with pinned weights; explicit personal-use evaluation.",
    "comfy-cloud": "Requires explicit work budget authorization and target-specific node validation.",
}


def workflow_routes(capability=None):
    """Project native entrypoints and model slots from the resolver catalogue without starting an engine."""
    if capability is not None and capability not in CAPABILITIES:
        raise ValueError(f"Unknown capability: {capability}")
    result = {}
    for name, candidates in CAPABILITIES.items():
        if capability is not None and capability != name:
            continue
        rows = []
        for candidate in candidates:
            identifier = candidate["id"]
            if identifier not in _WORKFLOW_ENTRYPOINTS:
                continue
            command, evidence = _WORKFLOW_ENTRYPOINTS.get(identifier, ("", None))
            order = _DEFAULT_CANDIDATE_ORDER.get(name, ())
            if identifier == "lanczos":
                status = "baseline"
            elif not command:
                status = "retired"
            elif (order and identifier == order[0]) or len(candidates) == 1 or (name, identifier) in {
                ("video_i2v", "wan2.2-5b"), ("video_inpaint", "wan-vace-1.3b"), ("video_av", "tela-h3"),
            }:
                status = "default"
            else:
                status = "candidate"
            reason = _WORKFLOW_ROUTE_NOTES.get(identifier)
            if name == "video_i2v" and identifier == "ltx-2.5-22b-distilled":
                command = ""
                reason = "The installed LTX route requires both endpoints; use video_flf or video_av."
            elif identifier == "tela-h3":
                command += " flf" if name == "video_flf" else " i2v"
                if name == "video_av":
                    command += " --audio generate"
            elif command.endswith(" workflow native"):
                command += f" <work> {name}"
                if identifier == "hunyuanvideo-foley-xl":
                    command += " --video <work-relative-mp4> --at-frame <start> --cue-frames <count> --accept-license"
                elif name == "audio_foley":
                    reason = "Generate an effect for an explicit frame range; deliver an exactly aligned WAV."
                    evidence = "workflow-timed-foley"
            elif name == "character_performance":
                command += " --reference-receipt"
                reason = "Bind an adopted identity reference, a motion guide and an editable mask."
                evidence = "workflow-character-performance"
            rows.append({
                "id": identifier, "engine": candidate["engine"], "status": status,
                "slots": {
                    slot: [option["path"] for option in alternatives]
                    for slot, alternatives in candidate_slots(candidate).items()
                },
                "license": candidate["license"], "license_url": candidate["license_url"],
                "commercial_gate": candidate["commercial_gate"], "paid": candidate["paid"],
                "min_vram_mib": candidate["min_vram_mib"], "min_ram_mib": candidate["min_ram_mib"],
                "command": command.split(),
                "evidence": f"capability:{evidence}" if evidence else None,
                "reason": reason,
            })
        if rows:
            result[name] = rows
    return result


def test_only_workflow_models():
    """Match the distinctive generator or LoRA, excluding shared encoders and VAEs."""
    return {
        Path(option["path"]).name.casefold()
        for candidate in IMAGE if candidate["commercial_gate"] == "TEST_ONLY"
        for slot, alternatives in candidate_slots(candidate).items()
        if slot == ("lora" if candidate["id"] == "krea2-identity-edit" else "unet")
        for option in alternatives
    }


def resolve(
    capability,
    *,
    preferred=None,
    allow_large=False,
    allow_paid=False,
    accept_license=False,
    optional_slots=(),
    hw=None,
    _roots=None,
    _check_sources=True,
    _compatible=None,
    _spec=None,
    _denied=(),
):
    """Select an installed stack. Model pins describe expected upstream bytes, not a local hash audit."""
    if capability not in CAPABILITIES:
        raise ValueError(f"Unknown capability: {capability}")
    if capability in ("director_llm", "vision_review") and preferred is None and _compatible is None:
        from clapperboard import strata_runtime

        preferred = STRATA["id"] if strata_runtime.selected_provider() == strata_runtime.NAME else BASALT["id"]
    candidates = tuple(c for c in CAPABILITIES[capability] if _compatible is None or c["id"] in _compatible)
    if preferred and not any(candidate["id"] == preferred for candidate in candidates):
        raise ValueError(f"Unknown candidate for {capability}: {preferred}")
    roots = model_search_roots() if _roots is None else [safe_model_path(p) for p in _roots]
    measured = hardware() if hw is None else hw
    rows = [
        _evaluate(
            c,
            roots,
            measured,
            optional_slots,
            accept_license,
            allow_large,
            allow_paid,
            check_sources=_check_sources,
            denied=_denied,
        )
        for c in candidates
    ]
    if allow_paid and _spec is not None:
        from clapperboard import external_budget

        for row in rows:
            if row["cost"]["paid"]:
                try:
                    external_budget.require(_spec, row["engine"])
                except external_budget.BudgetError:
                    continue
                row["blockers"] = [b for b in row["blockers"] if b["code"] != "paid_budget_required"]
                row["cost"]["authorized"] = True
                row["ready"] = not row["blockers"]
    order = _DEFAULT_CANDIDATE_ORDER.get(capability, ())
    preference = {identifier: len(order) - index for index, identifier in enumerate(order)}
    rows.sort(
        key=lambda item: (
            item["id"] == preferred,
            not item["cost"]["paid"],
            preference.get(item["id"], 0),
            len(item["quality"]["verified_evidence"]),
            item["quality"]["rank"],
        ),
        reverse=True,
    )
    if not rows:
        raise ValueError(f"No compatible worker for {capability}")
    chosen = next((row for row in rows if row["ready"]), rows[0])
    # Explicit providers never silently change the model family. Slot fallbacks stay within that family.
    if preferred is not None:
        chosen = rows[0]
    if not chosen["ready"]:
        interventions = [*chosen["interventions"], *chosen["blockers"]]
        interventions.extend(
            {"code": "model_missing", "slot": slot, "path": path} for slot, path in chosen["missing"].items()
        )
        if not any(row["ready"] for row in rows):
            interventions.extend(
                block
                for row in rows
                if row is not chosen
                for block in row["blockers"]
                if block["code"].startswith("paid_")
            )
    else:
        interventions = chosen["interventions"]
    flags = {**chosen["runtime_flags"]}
    if capability.startswith("video_"):
        flags["delivery_codec"] = "h264"
    return {
        **chosen,
        "blockers": [with_setup_hint(item) for item in chosen["blockers"]],
        "runtime_flags": flags,
        "capability": capability,
        "status": "READY" if chosen["ready"] else "BLOCKED",
        "interventions": [with_setup_hint(item) for item in interventions],
        "candidates": [{"id": r["id"], "ready": r["ready"],
                        "blockers": [with_setup_hint(item) for item in r["blockers"]]} for r in rows],
    }


def require(capability, **options):
    row = resolve(capability, **options)
    if not row["ready"]:
        from clapperboard import operational_knowledge

        actionable = {"model_missing", "model_source_rejected", "runtime_missing", "deployment_blocked"}
        for item in row["interventions"]:
            if item["code"] in actionable:
                operational_knowledge.note_failure(f"resolver-{row['id']}", item.get("detail", ""),
                                                   fallback=item["code"].replace("_", " "))
        raise ValueError(f"{capability}/{row['id']}: {json.dumps(row['interventions'], ensure_ascii=False)}")
    return row


_CAPABILITY_INDEX_ALIASES = {
    "basalt-structured": ("basalt-qwen4-35b",),
    "qwen4-art-review": ("basalt-qwen4-35b",),
    "qwen4-multimodal-director": ("basalt-qwen4-35b",),
    "klein-multiref": ("flux2-klein-4b",),
    "wan-segmented": ("wan2.2-5b",),
    "workflow-timed-foley": ("stable-audio-3-sfx",),
    "workflow-character-performance": ("wan-vace-1.3b",),
}


def capability_candidates() -> dict[str, str]:
    candidates = {}
    for capability, group in CAPABILITIES.items():
        for candidate in group:
            candidates.setdefault(candidate["id"], capability)
    return candidates


def resolve_candidate(candidate_id, *, capability=None, hw=None, _roots=None, _check_sources=False, **options):
    target_capability = capability or capability_candidates().get(candidate_id)
    if not target_capability:
        raise ValueError(f"Unknown candidate: {candidate_id}")
    return resolve(
        target_capability,
        preferred=candidate_id,
        hw=hw,
        _roots=_roots,
        _check_sources=_check_sources,
        **options,
    )


def capability_index_candidates(row: dict) -> list[str]:
    candidates = capability_candidates()
    ordered = []
    seen = set()

    def add(identifier):
        if identifier in candidates and identifier not in seen:
            seen.add(identifier)
            ordered.append(identifier)

    for model in row.get("models") or ():
        add(model)
    record_id = row.get("id", "")
    if record_id.startswith("capability:"):
        name = record_id.partition(":")[2]
        add(name)
        for identifier, (_, evidence) in _WORKFLOW_ENTRYPOINTS.items():
            if evidence == name:
                add(identifier)
        for identifier in _CAPABILITY_INDEX_ALIASES.get(name, ()):
            add(identifier)
    return ordered


def resolve_record(row: dict, *, hw=None, _roots=None) -> dict[str, dict]:
    measured = hardware() if hw is None else hw
    resolved = {}
    for identifier in capability_index_candidates(row):
        result = resolve_candidate(identifier, hw=measured, _roots=_roots, _check_sources=False)
        resolved[identifier] = {
            "capability": result["capability"],
            "status": result["status"],
            "ready": result["ready"],
            "missing": result["missing"],
            "blockers": result["blockers"],
            "model_artifacts": result["model_artifacts"],
        }
    return resolved


def _download_file(option, root, token):
    from clapperboard import visual

    relative = Path(option["path"])
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Unsafe model download path")
    target = safe_model_path(root / relative)
    if not target.is_relative_to(root):
        raise ValueError("Model download escapes its root")
    expected = option.get("sha256")
    url = option["url"]
    if not expected and option.get("lfs"):
        request = urllib.request.Request(url, method="HEAD")
        if token:
            request.add_unredirected_header("Authorization", f"Bearer {token}")

        # Hugging Face exposes the object digest on the pinned resolve response.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, request, fp, code, msg, headers, newurl):
                return None

        try:
            with urllib.request.build_opener(NoRedirect).open(request, timeout=15) as response:
                expected = response.headers.get("X-Linked-Etag", "").strip('"')
        except HTTPError as exc:
            if exc.code not in (301, 302, 303, 307, 308):
                raise
            with exc:
                expected = exc.headers.get("X-Linked-Etag", "").strip('"')
    if not re.fullmatch(r"[0-9a-f]{64}", expected or ""):
        raise ValueError("Missing verified upstream SHA-256")
    with tempfile.TemporaryDirectory(prefix=".clapperboard-model-", dir=root) as temp:
        path = Path(temp) / target.name
        if token:
            _download(url, path, token=token)
        else:
            _download(url, path)
        if "size" in option and path.stat().st_size != option["size"]:
            raise ValueError("Model byte count mismatch")
        if _sha256(path) != expected:
            raise ValueError("Model SHA-256 mismatch")
        if path.suffix.lower() == ".safetensors":
            visual.check_model_source(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Do not replace an existing file, including one created by a concurrent installer.
        os.link(path, target)


def ensure(
    capability,
    *,
    preferred=None,
    accept_license=False,
    allow_large=False,
    allow_paid=False,
    optional_slots=(),
    hw=None,
    _roots=None,
    _spec=None,
    _approved_paths=None,
):
    """Install only pinned missing objects after license consent; leave local alternatives usable."""
    roots = model_search_roots() if _roots is None else [safe_model_path(p) for p in _roots]
    measured = hardware() if hw is None else hw
    options = dict(
        preferred=preferred,
        accept_license=accept_license,
        allow_large=allow_large,
        allow_paid=allow_paid,
        optional_slots=optional_slots,
        hw=measured,
        _roots=roots,
        _spec=_spec,
    )
    result = resolve(capability, **options)
    candidate = next(c for c in CAPABILITIES[capability] if c["id"] == result["id"])
    slots = candidate_slots(candidate)
    downloads = {}
    bytes_after_install = result["weights_bytes"]
    for name, alternatives in slots.items():
        option = alternatives[0]
        if _approved_paths is not None and option["path"] not in _approved_paths:
            continue
        fallback = result["model_names"].get(name)
        if name in result["missing"] or (fallback and fallback != option["path"] and option.get("gated")):
            if option["path"] not in downloads:
                bytes_after_install += option.get("size", 0)
                if fallback:
                    bytes_after_install -= Path(result["files"][name]).stat().st_size
                downloads[option["path"]] = (name, option, fallback)
    if bytes_after_install > REGULAR_WEIGHTS:
        block = None
        if not allow_large:
            block = {"code": "requires_allow_large", "bytes": bytes_after_install}
        elif measured.get("ram_total_mib") is not None and measured["ram_total_mib"] < LARGE_RAM_MIB:
            block = {"code": "insufficient_large_stack_ram", "required_mib": LARGE_RAM_MIB}
        if block:
            return result | {"interventions": [*result["interventions"], with_setup_hint(block)]}
    interventions = []
    for name, option, fallback in downloads.values():
        if candidate["paid"] or any(
            block["code"].startswith(("insufficient_", "requires_allow_large", "model_source_", "component_license_"))
            for block in result["blockers"]
        ):
            break
        gated = candidate["gated"] or option.get("gated", False)
        token = _token() if gated else None
        if not accept_license:
            reason = "license_confirmation_required"
        elif gated and not token:
            reason = "needs_hf_token"
        elif not option.get("url") or not (option.get("sha256") or option.get("lfs")):
            reason = "no_verified_download"
        elif token and (
            urlsplit(option["url"]).scheme != "https" or urlsplit(option["url"]).hostname != "huggingface.co"
        ):
            reason = "untrusted_token_destination"
        else:
            try:
                roots[0].mkdir(parents=True, exist_ok=True)
                _download_file(option, roots[0], token)
            except HTTPError as exc:
                reason = "gated_access_denied" if exc.code in (401, 403) else f"http_{exc.code}"
            except (OSError, ValueError, URLError) as exc:
                reason = f"install_failed:{type(exc).__name__}"
            else:
                continue
        interventions.append(
            {
                "code": "preferred_slot_blocked" if fallback else "download_blocked",
                "reason": reason,
                "slot": name,
                "path": option["path"],
                "license_url": option.get("license_url", candidate["license_url"]),
            }
        )
    denied = {item["slot"] for item in interventions if item["reason"] == "gated_access_denied"}
    updated = resolve(capability, **options, _denied=denied)
    return updated | {
        "interventions": [
            *map(with_setup_hint, interventions),
            *[
                entry
                for entry in updated["interventions"]
                if not any(
                    entry.get("slot") == item["slot"] and entry["code"] == item["code"] for item in interventions
                )
            ],
        ]
    }


def _job(name: str) -> dict:
    path = STATE / f"{name}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"state": "idle"}


def _set_job(name: str, **fields) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    data = _job(name) | fields | {"updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    tmp = STATE / f"{name}.json.part"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE / f"{name}.json")


def status() -> dict:
    from clapperboard import diagnose, tela

    runtime, python = comfy_locate.configured()
    root = models_root()
    roots = model_search_roots(root, runtime=runtime)
    hw = hardware()
    found = comfy_locate.locate()
    probed = diagnose.probe_models(hw=hw)
    models = {
        name: {**info, "installed": _model_file({"path": info["path"]}, roots, source_check=False)[0] is not None}
        for name, info in pinned_models().items()
    }
    return {"comfyui": {"path": str(runtime), "python": str(python),
                        "available": (runtime / "main.py").is_file() and python.is_file(),
                        "found": found, "install": _job("comfyui")},
            "ffmpeg_job": _job("ffmpeg"), "blender_job": _job("blender"),
            "tela": tela.status(), "hardware": hw, "models_root": str(root),
            "image_analysis": diagnose.probe_image_analysis(),
            "model_folder_choices": list(map(str, comfy_locate.model_folder_choices(installs=found))),
            "profiles": probed["profiles"],
            "downloads": models, "download_job": _job("models"),
            "capabilities": probed["capabilities"]}


def set_comfyui(path: str, python: str | None = None) -> dict:
    comfy = Path(path).expanduser().resolve()
    if not (comfy / "main.py").is_file():
        raise ValueError(f"不是 ComfyUI 目錄（缺 main.py）：{comfy}")
    if comfy_locate._excluded(comfy):
        raise ValueError("不可使用 D:\\LS5 內的 ComfyUI")
    interpreter = Path(python).expanduser().resolve() if python else comfy_locate._python_for(comfy)
    if interpreter is None or not interpreter.is_file():
        raise ValueError("找不到這個 ComfyUI 的 Python，請一併指定 python.exe")
    return comfy_locate.save({"comfyui": str(comfy), "python": str(interpreter)})


def set_model_folder(value: str) -> dict:
    if not value.strip() or not Path(value).expanduser().is_absolute():
        raise ValueError("請選擇模型資料夾的完整路徑。")
    folder = safe_model_path(Path(value).expanduser())
    if folder.exists() and not folder.is_dir():
        raise ValueError(f"路徑不是資料夾：{folder}")
    from clapperboard.produce import write_json

    path = comfy_locate.LOCAL_CONFIG
    current = json.loads(path.read_bytes()) if path.is_file() else {}
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, current | {"models": str(folder)}, final_lf=True)
    # The ComfyUI install keeps its own extra_model_paths.yaml; re-point it at the new store now so an
    # upgrade, downgrade or restart never falls back to an empty runtime models folder.
    comfy_locate.extra_model_paths(comfy_locate.configured()[0], folder)
    return {"path": str(folder), "effective": str(models_root())}


def setup_downloads(ready):
    """List resolver-selected missing files whose downloads have size, license and source pins."""
    options = []
    if (ready["ready"] or ready["cost"]["paid"] or ready["license"]["commercial_gate"] == "TEST_ONLY"
            or any(item["code"] != "runtime_missing" for item in ready["blockers"])):
        return options
    for slot, path in ready["missing"].items():
        options.extend(pin for pin in ready["model_pins"].get(slot, ()) if pin["path"] == path
                       and pin.get("sha256") and pin.get("size") and pin.get("url") and pin.get("license_url"))
    return list({pin["path"]: pin for pin in options}.values())


def install_setup_models(capability, candidate, paths):
    _set_job("models", state="running", model=candidate, error=None)
    try:
        result = ensure(capability, preferred=candidate, accept_license=True, _approved_paths=paths)
        if any(path in paths for path in result["missing"].values()):
            problem = next((item for item in result["interventions"] if item.get("path") in paths
                            and item["code"] != "model_missing"),
                           {"code": "model_missing"})
            raise ValueError(setup_hint(problem))
    except Exception as exc:
        _set_job("models", state="failed", model=candidate, error=str(exc))
        raise
    _set_job("models", state="done", model=candidate, error=None)


def _schannel_download(url: str, part: Path, *, token=None) -> None:
    curl = Path(os.environ["SystemRoot"]) / "System32" / "curl.exe"
    command = [
        str(curl), "-q", "--location", "--fail", "--retry", "3",
        "--silent", "--show-error", "--proto", "=https", "--proto-redir", "=https",
        "--connect-timeout", "60", "--output", str(part),
    ]
    if part.is_file() and part.stat().st_size:
        command.extend(("--continue-at", "-"))
    headers = None
    if token:
        if "\r" in token or "\n" in token:
            raise ValueError("Invalid download token")
        command.extend(("--header", "@-"))
        headers = f"Authorization: Bearer {token}\n".encode("utf-8")
    result = subprocess.run([*command, "--", url], input=headers, stderr=subprocess.PIPE)
    if result.returncode:
        raise OSError(f"Windows curl download failed (exit {result.returncode})")


def _download(url: str, target: Path, *, token=None) -> Path:
    """Fetch resumably; a dropped TLS/HTTP connection continues from the bytes already on disk."""
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    delay = 1
    for attempt in range(5):
        offset = part.stat().st_size if part.is_file() else 0
        request = urllib.request.Request(url, headers={"Range": f"bytes={offset}-"} if offset else {})
        if token:
            request.add_unredirected_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                resumed = offset and response.status == 206  # server honoured the range: append
                with part.open("ab" if resumed else "wb") as out:
                    shutil.copyfileobj(response, out, 1 << 20)
            break
        except (OSError, HTTPError, URLError) as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            if (os.name == "nt" and urlsplit(url).scheme == "https"
                    and isinstance(reason, ssl.SSLCertVerificationError)
                    and os.environ.get("SystemRoot")):
                _schannel_download(url, part, token=token)
                break
            if attempt == 4:
                raise
            print(f"下載中斷（{type(exc).__name__}），{delay} 秒後從 {offset} bytes 續傳", flush=True)
            time.sleep(delay)
            delay = min(delay * 2, 8)
    part.replace(target)
    return target


def _run(command: list, log) -> None:
    log.write("$ " + " ".join(map(str, command)) + "\n")
    log.flush()
    result = subprocess.run([str(part) for part in command], stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f"指令失敗（{result.returncode}）：{command[0]}")


def _uv(work: Path, log) -> Path:
    if found := shutil.which("uv"):
        return Path(found)
    local = ROOT / "runtime" / "uv" / "uv.exe"
    if not local.is_file():
        log.write(f"下載 uv：{UV_ZIP}\n")
        archive = _download(UV_ZIP, work / "uv.zip")
        with zipfile.ZipFile(archive) as z:
            member = next(n for n in z.namelist() if n.endswith("uv.exe"))
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(z.read(member))
    return local


def _extract_node_archive(archive: Path, work: Path) -> Path:
    """Extract one custom-node tarball and return its single top directory."""
    stage = work / f"node-{archive.stem}"
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            name = Path(member.name)
            if name.is_absolute() or ".." in name.parts or member.issym() or member.islnk():
                raise RuntimeError(f"Unsafe custom node archive: {archive.name}")
        tar.extractall(stage)
    roots = [path for path in stage.iterdir() if path.is_dir()]
    if len(roots) != 1:
        raise RuntimeError(f"Custom node archive must hold one directory: {archive.name}")
    return roots[0]


def _install_node(log, work: Path, runtime: Path, name: str, url: str, archive_sha256: str, verify) -> Path:
    target = Path(runtime) / "custom_nodes" / name
    if target.is_dir():
        try:
            verify(target)
        except (OSError, ValueError):
            pass
        else:
            log.write(f"沿用已驗證的 custom node：{name}\n")
            return target
        shutil.rmtree(target)
    archive = _download(url, work / f"{name}.tar.gz")
    if _sha256(archive) != archive_sha256:
        raise RuntimeError(f"Custom node archive checksum mismatch: {name}")
    root = _extract_node_archive(archive, work)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(root), str(target))
    verify(target)
    log.write(f"已安裝釘選 custom node：{name}\n")
    return target


def _install_pinned_nodes(runtime: Path, work: Path, log) -> list[str]:
    """Fetch audited custom nodes without changing the installed Python dependencies."""
    from clapperboard import krea_edit, sound

    return [
        str(_install_node(log, work, runtime, sound.FOLEY_NODE_NAME, FOLEY_NODE_URL,
                          sound.FOLEY_NODE_ARCHIVE_SHA256, lambda _: sound.checked_foley_node(runtime))),
        str(_install_node(log, work, runtime, krea_edit.NODE, KREA_NODE_URL,
                          KREA_NODE_ARCHIVE_SHA256, lambda _: krea_edit.checked_node(runtime))),
        *_install_h3_nodes(runtime),
    ]


def _install_h3_nodes(runtime):
    from clapperboard import tela

    runtime = runtime.resolve()
    with tempfile.TemporaryDirectory(prefix=".h3-nodes-", dir=runtime.parent) as stage:
        return [str(install(runtime, Path(stage)))
                for install in (tela.install_few_step_node, tela.install_blockcache_node)]


def install_comfy_h3_nodes():
    """Add the same pinned nodes to the selected ComfyUI without changing Python or weights."""
    runtime, python = comfy_locate.configured()
    if not python.is_file() or not (runtime / "comfy_extras/nodes_minimax_h3.py").is_file():
        raise ValueError("H3 nodes require a configured ComfyUI with native MiniMax H3 support")
    return {"status": "OK", "runtime": str(runtime), "custom_nodes": _install_h3_nodes(runtime)}


def install_comfyui() -> dict:
    """Install ComfyUI into runtime/ with a PyTorch build matched to this machine's driver."""
    runtime, python = comfy_locate.configured()
    if (runtime / "main.py").is_file() and python.is_file():
        raise ValueError(f"已有可用的 ComfyUI：{runtime}")
    if usable := [item for item in comfy_locate.locate() if item["usable"]]:
        raise ValueError(f"本機已有 ComfyUI：{usable[0]['comfyui']}，請改用「使用此 ComfyUI」")
    target = ROOT / "runtime" / f"comfyui-{COMFYUI_TAG}"
    venv = ROOT / "runtime" / "comfy-python"
    STATE.mkdir(parents=True, exist_ok=True)
    log_path = STATE / "comfyui-install.log"
    _set_job("comfyui", state="running", log=str(log_path), error=None)
    try:
        with log_path.open("w", encoding="utf-8") as log, tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            uv = _uv(work, log)
            if not (target / "main.py").is_file():
                log.write(f"下載 ComfyUI {COMFYUI_TAG}：{COMFYUI_ZIP}\n")
                with zipfile.ZipFile(_download(COMFYUI_ZIP, work / "comfyui.zip")) as z:
                    z.extractall(work / "src")
                (source,) = (work / "src").iterdir()
                shutil.move(str(source), str(target))
            exe = venv / "Scripts" / "python.exe"
            if not exe.is_file():
                _run([uv, "venv", venv, "--python", "3.12"], log)
            hw = hardware()
            for index in hw["torch_indexes"]:
                try:
                    _run([uv, "pip", "install", "--python", exe, "torch", "torchvision", "torchaudio",
                          "--index-url", TORCH_INDEX.format(index)], log)
                    break
                except RuntimeError:
                    log.write(f"{index} 不可用，改試下一個\n")
            else:
                raise RuntimeError("找不到相容的 PyTorch 版本")
            _run([uv, "pip", "install", "--python", exe, "-r", target / "requirements.txt"], log)
            check = subprocess.run([str(exe), "-c", "import torch;print(torch.__version__, torch.cuda.is_available())"],
                                   capture_output=True, text=True)
            log.write(check.stdout + check.stderr)
            if check.returncode:
                raise RuntimeError("PyTorch 驗證失敗")
            torch_version, cuda_ok = check.stdout.split()
            nodes = _install_pinned_nodes(target, work, log)
        comfy_locate.save({"comfyui": str(target), "python": str(exe)})
        _set_job("comfyui", state="done", torch=torch_version, cuda=cuda_ok == "True",
                 gpu=hw["gpu"], path=str(target), custom_nodes=nodes)
    except Exception as exc:
        _set_job("comfyui", state="failed", error=str(exc))
        raise
    return _job("comfyui")


def install_ffmpeg() -> dict:
    """Download FFmpeg into runtime/ffmpeg; the same job the installer used to run as a silent script."""
    from clapperboard import ffmpeg_tool

    _set_job("ffmpeg", state="running", error=None)
    try:
        result = ffmpeg_tool.install()
    except Exception as exc:
        _set_job("ffmpeg", state="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    _set_job("ffmpeg", state="done", path=result["path"], reused=result.get("reused", False))
    return _job("ffmpeg")


BLENDER_WINGET_ID = "BlenderFoundation.Blender"


def install_blender() -> dict:
    """Offer winget as the one-click path; never install without the caller's consent."""
    winget = shutil.which("winget")
    _set_job("blender", state="running", error=None)
    if winget is None:
        _set_job("blender", state="failed", error="找不到 winget",
                 next_step="從 https://www.blender.org/download/ 下載安裝 Blender。")
        raise ValueError("找不到 winget；請從 blender.org 下載 Blender")
    def run():
        return subprocess.run([winget, "install", "--id", BLENDER_WINGET_ID, "--exact", "--silent",
                               "--accept-package-agreements", "--accept-source-agreements"],
                              capture_output=True, text=True, timeout=1800, **headless.options())

    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(run).result()
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-400:]
        _set_job("blender", state="failed", error=detail or f"winget exit {result.returncode}")
        raise ValueError(f"winget 安裝 Blender 失敗：{detail}")
    _set_job("blender", state="done", id=BLENDER_WINGET_ID)
    return _job("blender")


def download_model(name: str) -> dict:
    """Download one pinned weight and its license; keep it only if both checksums match."""
    model = pinned_models().get(name)
    if model is None:
        raise ValueError(f"沒有可自動下載的模型：{name}")
    weight = models_root() / model["path"]
    license_file = weight.with_name(weight.name + ".LICENSE.txt")
    _set_job("models", state="running", model=name, error=None)
    try:
        for url, path, expected in ((model["license_url"], license_file, model["license_sha256"]),
                                    (model["url"], weight, model["sha256"])):
            if path.is_file() and _sha256(path) == expected:
                continue
            _download(url, path)
            if _sha256(path) != expected:
                path.unlink()
                raise RuntimeError(f"校驗失敗：{path.name}")
        _set_job("models", state="done", model=name)
    except Exception as exc:
        _set_job("models", state="failed", model=name, error=str(exc))
        raise
    return _job("models")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def start(task, *args) -> None:
    """Run one install/download at a time in the background (Studio)."""
    if not _lock.acquire(blocking=False):
        raise ValueError("已有安裝或下載進行中")

    def body():
        try:
            task(*args)
        except Exception:
            # Background installs report failure through the dependency status page.
            # Rethrowing here would still be discarded by threading.Thread, so log instead.
            traceback.print_exc()
        finally:
            _lock.release()

    threading.Thread(target=body, daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="clapperboard dependencies", description="選配引擎與模型：狀態、安裝與下載")
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("status", help="列出 ComfyUI、硬體與模型狀態")
    use = sub.add_parser("use-comfyui", help="指定既有 ComfyUI 目錄")
    use.add_argument("path")
    use.add_argument("--python")
    sub.add_parser("set-models", help="設定模型資料夾，保留其他本機設定").add_argument("path")
    inst = sub.add_parser("install-comfyui", help="依顯示卡安裝 ComfyUI 與相容 PyTorch（下載數 GB）")
    inst.add_argument("--yes", action="store_true", help="同意下載並安裝 ComfyUI（GPL-3.0）與 PyTorch")
    inst.add_argument("--h3-nodes", action="store_true", help="只為既有 ComfyUI 安裝已釘選的 H3 節點")
    dl = sub.add_parser("download-model", help="下載已釘選來源與授權的模型")
    dl.add_argument("name", choices=sorted(pinned_models()))
    dl.add_argument("--accept-license", action="store_true", help="已閱讀並同意該模型授權")
    route = sub.add_parser(
        "resolve", help="Resolve an installed capability or obtain explicitly approved missing weights"
    )
    route.add_argument("capability", choices=sorted(CAPABILITIES))
    route.add_argument("--candidate")
    route.add_argument("--ensure", action="store_true")
    route.add_argument("--accept-license", action="store_true")
    route.add_argument("--allow-large", action="store_true")
    route.add_argument("--allow-paid", action="store_true")
    route.add_argument("--optional-slot", action="append", default=[], help="Select one optional model slot")
    route.add_argument("--work", help="Work whose existing external budget authorizes paid tools")
    a = ap.parse_args(argv)
    if a.action == "status":
        result = status()
    elif a.action == "resolve":
        from clapperboard import work

        action = ensure if a.ensure else resolve
        result = action(a.capability, preferred=a.candidate, accept_license=a.accept_license,
                        allow_large=a.allow_large, allow_paid=a.allow_paid,
                        _spec=work.manifest(a.work) if a.work else None,
                        **({"optional_slots": tuple(a.optional_slot)} if a.optional_slot else {}))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ready"] else 2
    elif a.action == "use-comfyui":
        result = set_comfyui(a.path, a.python)
    elif a.action == "set-models":
        result = set_model_folder(a.path)
    elif a.action == "install-comfyui":
        if not a.yes:
            print("需加上 --yes 表示同意下載並安裝選定的元件。")
            return 2
        result = install_comfy_h3_nodes() if a.h3_nodes else install_comfyui()
    else:
        if not a.accept_license:
            model = pinned_models()[a.name]
            print(f"{a.name} 採 {model['license']}，授權全文：{model['license_url']}；同意後加上 --accept-license。")
            return 2
        result = download_model(a.name)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
