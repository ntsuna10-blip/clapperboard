"""Optional engine: sfumato-ai/tela (MiniMax-H3 C++/CUDA inference) behind the shared GPU lease.

Tela is source-available under the Sfumato Community License (not GPL-compatible). Clapperboard
never bundles it; the user downloads the pinned official release after accepting that license.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

from clapperboard import gpu_process
from clapperboard.dependencies import LARGE_RAM_MIB, REGULAR_WEIGHTS, model_search_roots, safe_model_path
from clapperboard.tool_paths import ROOT, models_root, settings

VERSION = "v0.4.11"
RELEASE = f"https://github.com/sfumato-ai/tela/releases/download/{VERSION}"
ASSETS = {  # SHA-256 from the release's SHA256SUMS.txt
    "tela-windows-x86_64.zip": "ee8327bd9f0ef267f01377f3daf216c4cc4a340d9f11370a5ebedd84958620fa",
    "tela_w4a4-windows-x86_64.dll": "89185f64d9551b9e45daa474f55fb4981e2d807f70c9c401d006da45aa51e4d0",
}
LICENSE_URL = f"https://github.com/sfumato-ai/tela/blob/{VERSION}/LICENSE"
LICENSE_SUMMARY = ("Sfumato Source-Available Community License 1.0。個人非商用、符合條件的非商業研究與教育，"
                   "以及年營收和累計外部募資均低於 100 萬美元的組織可依社群條款使用。"
                   "MiniMax-H3 與其他權重適用各自的授權。")
RUNTIME = ROOT / "runtime" / f"tela-{VERSION}"
BASE = ["text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
        "vae/minimax_h3_video_vae_int8_convrot.safetensors", "vae/minimax_h3_audio_vae_fp32.safetensors"]
# Director-facing modes. REGULAR_WEIGHTS is the normal adoption threshold for all required inference weights of a
# mode (user policy 2026-12-06: 64 GB). Larger stacks may run with --allow-large when they pay off: Tela streams and
# offloads layers, and the shared GPU lease reserves extra host RAM. Prefer installed weights; NVFP4 is optional.
NVFP4 = {  # Blackwell SM120 checkpoints from sfumato-ai/MiniMax-H3-NVFP4 (pinned revision, LFS SHA-256)
    "diffusion_models/minimax-h3-fl2va-nvfp4.safetensors": (
        "https://huggingface.co/sfumato-ai/MiniMax-H3-NVFP4/resolve/10a77d08dde3111d99c5f5cb20206183dd826333/dit/minimax-h3-fl2va-nvfp4.safetensors",
        "3128710e4f35bf059a66aa2ffa35c3c85054ded666a80ade8792f37d871b6f1a", 12830127120),
}
# Single-file INT8 conversions behind every mode (pinned revision, size and LFS SHA-256). The author's own
# INT8 bucket is gated; these are the public Comfy-Org conversions the release's quickstart downloads.
H3_PINS = (
    ("Comfy-Org/MiniMax-H3", "4b53a35191437de05370da548e59aeabe2a5a09a",
     "text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
     "text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors", 27141342152,
     "bc2ced0fbea64757fa9acddccfc0b3f4819d1dcf1da6c124d690d368be283923"),
    ("Comfy-Org/MiniMax-H3", "4b53a35191437de05370da548e59aeabe2a5a09a",
     "vae/minimax_h3_video_vae_int8_convrot.safetensors",
     "vae/minimax_h3_video_vae_int8_convrot.safetensors", 2811065184,
     "52a2c8c73583c86e4f41cdcce3a6ad0ea562987bc0bf3d60a0cef5f5c8e60c0e"),
    ("Comfy-Org/MiniMax-H3", "4b53a35191437de05370da548e59aeabe2a5a09a",
     "vae/minimax_h3_audio_vae_fp32.safetensors",
     "vae/minimax_h3_audio_vae_fp32.safetensors", 605254808,
     "8e505d95dd1561d47abd43d4238fd40d9bb1ae9e147ed0a4cba778d76ae4db48"),
    ("Comfy-Org/MiniMax-H3", "4b53a35191437de05370da548e59aeabe2a5a09a",
     "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors",
     "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors", 20970379616,
     "e889202c41dafb67b10d67b97f0d8541508036a6090af23425a5c2615d03c47a"),
    ("Comfy-Org/MiniMax-H3-Image", "a70325ac34ca5c0c83df578bb5e02237460c1d8d",
     "diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors",
     "diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors", 20979314802,
     "83eb140f1ff95c068f8a6886e6d3f3d0d4ab2e07bb2fe6d2ef992a51146ee622"),
    ("Comfy-Org/MiniMax-H3-Image", "a70325ac34ca5c0c83df578bb5e02237460c1d8d",
     "vae/minimax_h3_image_vae_fp16.safetensors",
     "vae/minimax_h3_image_vae_fp16.safetensors", 1168505312,
     "d80e9c2e5cfc9844869961ff5a58c9a9e52182df6bfb30b26018dd7f348721af"),
    ("H3-Tiny/MiniMax-H3-Tiny-ComfyUI", "d2fcb8e74751895630ffa54107b9f0cd0c952ee0",
     "minimax_h3_tiny_17b_fewstep_ref2va_int8_convrot.safetensors",
     "diffusion_models/minimax_h3_tiny_17b_fewstep_ref2va_int8_convrot.safetensors", 18057583936,
     "6bf0ee7c3927dbcbac9fa58f10c394ae8a53f66e9328869ad06fd9b3c6e5ecb3"),
)
MODE_WEIGHTS = {
    local: (f"https://huggingface.co/{repository}/resolve/{revision}/{remote}", sha256, size)
    for repository, revision, remote, local, size, sha256 in H3_PINS
}
VIDEO_BASE = BASE
FL2VA = {"checkpoint": "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors", "base": VIDEO_BASE,
         "flags": ["--quant", "dit=int8", "--quant", "text=int4", "--quant", "vae-video-dec=int8"]}
MODES = {
    "t2v": {**FL2VA, "inputs": []},
    "i2v": {**FL2VA, "inputs": ["first"]},
    "flf": {**FL2VA, "inputs": ["first", "last"]},
    "ref": {"checkpoint": "diffusion_models/minimax_h3_tiny_17b_fewstep_ref2va_int8_convrot.safetensors", "base": VIDEO_BASE,
            "flags": ["--quant", "dit=int8", "--quant", "text=int4", "--quant", "vae-video-dec=int8"], "inputs": ["ref"]},
    "still": {"checkpoint": "diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors",
              "base": ["text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors", "vae/minimax_h3_image_vae_fp16.safetensors"],
              "flags": ["--quant", "dit=int8", "--quant", "text=int4", "--lora", "none"], "inputs": []},
}


# MiniMax-H3 prompt formats, ported from the author's LS5 production code (comfy_h3 / prompt_formats).
REF_FIELDS = ("subject_definitions", "summary", "retention_analysis", "detailed_description",
              "overall_soundscape", "non_diegetic_music")
FL_FIELDS = ("integrated_multimodal_description", "overall_soundscape", "non_diegetic_music")
REF_GOALS = {"identity": "the character's appearance", "setting": "the recognizable setting",
             "prop": "the prop's physical design", "composition": "the intended image layout"}


def native_frames(frames: int) -> int:
    """H3 renders 5 + 17n frames at 24 fps, at least 4 s; shorter shots keep the opening frames."""
    if not 2 <= frames <= 360:
        raise ValueError("H3 單鏡需為 15 秒內、24 fps")
    return 5 + (max(frames, 96) + 11) // 17 * 17


def _sentences(*parts):
    clean = [" ".join(p.split()) for p in parts if p and p.strip()]
    return " ".join(p if p.endswith((".", "!", "?", "。", "！", "？")) else p + "." for p in clean)


def _sections(*pairs):
    return "\n\n".join(f"{label}:\n{value}" for label, value in pairs)


def h3_prompt(mode: str, *, scene="", action="", camera="", ending="", soundscape="", music="",
              frames=None, references=(), dialogue="", dialogue_language="zh") -> str:
    """Structured prompt: FL2VA (t2v/i2v/flf) or Ref2VA six sections. references: [(role, description)]."""
    sound = (("overall_soundscape", " ".join(soundscape.split()) or "N/A"),
             ("non_diegetic_music", " ".join(music.split()) or "N/A"))
    description = _sentences(scene, action, camera, ending)
    if dialogue.strip():
        if "\n" in dialogue or "\r" in dialogue:
            raise ValueError("逐字對白請寫在同一行")
        description += f" <d>[{dialogue_language}] {dialogue.strip()}</d>"
    if mode == "ref":
        if not 1 <= len(references) <= 9 or any(role not in REF_GOALS for role, _ in references):
            raise ValueError("Ref2VA 需要 1–9 張角色、場景、道具或構圖參考")
        subjects = [f"<Subject {i}> is {' '.join(d.split())} from <Picture {i}> ({REF_GOALS[r]})."
                    for i, (r, d) in enumerate(references, 1)]
        retention = [f"<Subject {i}>: " + ("attribute_transfer — use " if r == "composition" else "fully_preserved — retain ")
                     + REF_GOALS[r] + (" to frame the shot." if r == "composition" else " throughout the shot.")
                     for i, (r, _) in enumerate(references, 1)]
        return _sections(("subject_definitions", "\n".join(subjects)), ("summary", "[reference generation] " + _sentences(action)),
                         ("retention_analysis", "\n".join(retention)), ("detailed_description", "[Shot 1] " + description), *sound)
    anchors = []
    if mode in ("i2v", "flf"):
        anchors.append("<Picture 1> (from [Shot 1]) aligns with the 0.00-second mark of the target video")
        description = "Begin from <Picture 1>. " + description
    if mode == "flf":
        total = native_frames(frames or 96)
        anchors.append(f"<Picture 2> (from [Shot 1]) aligns with the {(total - 1) / 24:.2f}-second mark of the target video")
        description += " End with framing and subjects aligned with <Picture 2>."
    body = _sections(("integrated_multimodal_description", "[Shot 1] " + description), *sound)
    return ("How the reference pictures align with the target video — " + "; ".join(anchors) + ".\n\n" + body) if anchors else body


STRATEGIES = ("anchors", "head", "tail")  # retime is handled in conform() by setpts


def conform_indices(native: int, delivery: int, strategy: str = "anchors") -> list[int]:
    """Source frames kept when fitting an H3 clip to its edit length (ported from LS5 video_conform).

    Surplus frames are dropped evenly so the first and last frames survive; a short shot that H3 rendered
    at its 107-frame minimum keeps its opening frames at real speed.
    """
    if not 2 <= delivery <= native:
        raise ValueError("交付影格數必須介於 2 與原生影格數之間")
    if strategy == "head" or (strategy == "anchors" and native == 107 and delivery < 96):
        return list(range(delivery))
    if strategy == "tail":
        return list(range(native - delivery, native))
    if strategy != "anchors":
        raise ValueError(f"未知的時間策略：{strategy}")
    return [(2 * i * (native - 1) + delivery - 1) // (2 * (delivery - 1)) for i in range(delivery)]


def conform(source: Path, output: Path, delivery: int, strategy: str = "anchors") -> dict:
    """Fit a Tela clip to its timeline length with ffmpeg (CPU) and keep picture and sound in sync.

    head/tail cut both streams at real speed; anchors/retime compress time, so audio is time-stretched by
    the same ratio. Records both SHA-256 values.
    """
    from clapperboard.produce import FFMPEG, FFPROBE

    def probe(*entries):
        return subprocess.run([str(FFPROBE), "-v", "error", *entries, "-of", "csv=p=0", str(source)],
                              capture_output=True, text=True, check=True).stdout.strip()

    native = int(probe("-count_frames", "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames"))
    has_audio = bool(probe("-select_streams", "a", "-show_entries", "stream=index"))
    seconds = delivery / 24
    if strategy == "retime":
        video = f"setpts={delivery / native:.6f}*PTS"
    else:
        keep = conform_indices(native, delivery, strategy)
        if keep == list(range(keep[0], keep[-1] + 1)):
            expr = f"between(n\\,{keep[0]}\\,{keep[-1]})"
        else:
            kept = set(keep)
            drop = "+".join(f"eq(n\\,{i})" for i in range(keep[-1] + 1) if i not in kept)
            expr = f"lte(n\\,{keep[-1]})" + (f"*not({drop})" if drop else "")
        video = f"select={expr},setpts=N/24/TB"
    if not has_audio:
        audio = ["-an"]
    elif strategy == "head" or (strategy == "anchors" and conform_indices(native, delivery) == list(range(delivery))):
        audio = ["-af", f"atrim=0:{seconds:.6f}"]
    elif strategy == "tail":
        audio = ["-af", f"atrim=start={(native - delivery) / 24:.6f}:duration={seconds:.6f},asetpts=PTS-STARTPTS"]
    else:
        audio = ["-af", f"atempo={native / delivery:.6f},atrim=0:{seconds:.6f}"]
    output = Path(output)
    subprocess.run([str(FFMPEG), "-y", "-v", "error", "-i", str(source), "-vf", video, *audio, "-r", "24",
                    "-frames:v", str(delivery), "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p",
                    *(["-c:a", "aac", "-b:a", "192k"] if has_audio else []), str(output)], check=True)
    return {"strategy": strategy, "audio": "synced" if has_audio else "none",
            "source": {"path": str(source), "sha256": _sha256(Path(source)), "frames": native},
            "output": {"path": str(output), "sha256": _sha256(output), "frames": delivery}}


def binary() -> Path:
    configured = settings().get("tela")
    return (ROOT / Path(configured)).resolve() if configured else RUNTIME / "tela.exe"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def status() -> dict:
    exe, models = binary(), models_root()
    roots = model_search_roots(models)
    modes = {}
    for name, mode in MODES.items():
        files = [*mode["base"], mode["checkpoint"]]
        root = next((root for root in roots if all((root / p).is_file() for p in files)), roots[0])
        missing = [p for p in files if not (root / p).is_file()]
        total = sum((root / p).stat().st_size if (root / p).is_file()
                    else (MODE_WEIGHTS | NVFP4).get(p, (0, 0, 0))[2] for p in files)
        modes[name] = {"available": exe.is_file() and not missing, "missing": missing, "model_root": str(root),
                       "weights_gb": round(total / 1e9, 1), "tier": "regular" if total <= REGULAR_WEIGHTS else "large"}
    return {"engine": "tela", "version": VERSION, "binary": str(exe), "installed": exe.is_file(),
            "models_root": str(models), "license": LICENSE_SUMMARY, "license_url": LICENSE_URL, "modes": modes}


def install() -> dict:
    """Download the pinned official Windows release and verify each asset's SHA-256 before use."""
    from clapperboard.dependencies import _download

    if binary().is_file():
        return status()
    with tempfile.TemporaryDirectory() as tmp:
        files = {}
        for name, expected in ASSETS.items():
            path = _download(f"{RELEASE}/{name}", Path(tmp) / name)
            if _sha256(path) != expected:
                raise ValueError(f"SHA-256 不符：{name}")
            files[name] = path
        staging = RUNTIME.with_name(RUNTIME.name + ".part")
        shutil.rmtree(staging, ignore_errors=True)
        with zipfile.ZipFile(files["tela-windows-x86_64.zip"]) as z:
            z.extractall(staging)
        exes = list(staging.rglob("tela.exe"))
        if not exes:
            raise ValueError("Release 中找不到 tela.exe")
        root = exes[0].parent
        shutil.copy2(files["tela_w4a4-windows-x86_64.dll"], root / "tela_w4a4.dll")
        if RUNTIME.exists():
            shutil.rmtree(RUNTIME)
        shutil.move(str(root), str(RUNTIME))
        shutil.rmtree(staging, ignore_errors=True)
    (RUNTIME / "INSTALL.json").write_text(json.dumps(
        {"version": VERSION, "assets": ASSETS, "license": LICENSE_URL, "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")},
        indent=2), encoding="utf-8")
    return status()


def fetch_weights(*, optional_nvfp4: bool = False) -> dict:
    """Download the pinned mode weights (resumable) and keep each file only if size and SHA-256 match.

    One downloader at a time: the shared store keeps a guard file so a second invocation fails fast
    instead of racing another process onto the same .part and leaving a size-correct, hash-wrong file.
    """
    from clapperboard.dependencies import _download
    from clapperboard.produce import _lock_guard

    root = models_root()
    root.mkdir(parents=True, exist_ok=True)
    guard_path = root / ".fetch-weights.guard"
    with guard_path.open("a+b") as guard:
        try:
            _lock_guard(guard)
        except OSError as exc:
            raise ValueError(f"另一個 tela fetch-weights 正在下載（{guard_path}）；同一時間只允許一個下載器") from exc
        done = {}
        pins = MODE_WEIGHTS | NVFP4 if optional_nvfp4 else MODE_WEIGHTS
        for relative, (url, expected, size) in pins.items():
            target = root / relative
            if not (target.is_file() and target.stat().st_size == size and _sha256(target) == expected):
                _download(url, target)
                if target.stat().st_size != size or _sha256(target) != expected:
                    target.unlink()
                    raise ValueError(f"SHA-256 不符：{relative}")
            done[relative] = expected
    return done


def tokenizer_path(models: Path) -> Path | None:
    from clapperboard import comfy_locate

    comfy, _ = comfy_locate.configured()
    relative = Path("comfy/text_encoders/qwen25_tokenizer")
    candidates = (RUNTIME / "qwen2-tokenizer", models / "qwen2-tokenizer",
                  models / "text_encoders/qwen2-tokenizer", comfy / relative,
                  comfy_locate.DEFAULT_RUNTIME / relative)
    for candidate in candidates:
        try:
            path = safe_model_path(candidate)
        except ValueError:
            continue
        if all((path / name).is_file() for name in ("vocab.json", "merges.txt")):
            return path
    return None


def command(mode: str, prompt: str, output: Path, *, first=None, last=None, ref=None, size=None,
            frames=None, seed=None, extra=(), model_root=None) -> list[str]:
    spec = MODES[mode]
    models = safe_model_path(model_root or models_root())
    argv = [str(binary()), "render", "--models", str(models), "--checkpoint",
            Path(spec["checkpoint"]).name, *spec["flags"], "--prompt", prompt, "-o", str(output)]
    for flag, value, need in (("--first-frame", first, "first"), ("--last-frame", last, "last"), ("--ref", ref, "ref")):
        if need in spec["inputs"] and not value:
            raise ValueError(f"{mode} 需要 {flag}")
        if value:
            argv += [flag, str(value)]
    for flag, value in (("--size", size), ("--frames", frames), ("--seed", seed)):
        if value is not None:
            argv += [flag, str(value)]
    extra = list(extra)
    if not any(flag == "--tokenizer" or flag.startswith("--tokenizer=") for flag in extra):
        if tokenizer := tokenizer_path(models):
            argv += ["--tokenizer", str(tokenizer)]
    return argv + extra


def _env() -> dict:
    """Tela muxes audio/video with ffmpeg from PATH; use Clapperboard's configured FFmpeg."""
    import os
    from clapperboard.tool_paths import FFMPEG_BIN_RELATIVE, FFMPEG_DIR_ENV

    ffmpeg = os.environ.get(FFMPEG_DIR_ENV) or str(ROOT / FFMPEG_BIN_RELATIVE)
    return os.environ | {"PATH": ffmpeg + os.pathsep + os.environ.get("PATH", "")}


def render(mode: str, prompt: str, output: Path, *, allow_large=False, **options) -> dict:
    """Run one tela render under the shared GPU lease and write a receipt beside the output."""
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    state = status()["modes"][mode]
    if not state["available"]:
        raise ValueError(f"Tela {mode} 缺權重：{state['missing']}")
    if state["tier"] == "large" and not allow_large:
        raise ValueError(f"Tela {mode} 權重 {state['weights_gb']} GB 超過常規 64 GB 門檻；確有製片效益時加 --allow-large")
    argv = command(mode, prompt, output, model_root=state.get("model_root"), **options)
    log = output.with_suffix(output.suffix + ".tela.log")
    started = time.monotonic()
    metrics = {}
    ram = LARGE_RAM_MIB if state["tier"] == "large" else None  # streamed/offloaded layers live in host RAM
    with gpu_process.guarded_process(engine="tela", ram_mib=ram, metrics=metrics) as lease, log.open("wb") as out:
        code = lease.popen(argv, cwd=str(RUNTIME), env=_env(), stdin=subprocess.DEVNULL, stdout=out,
                           stderr=subprocess.STDOUT).wait()
    receipt = {"schema": "clapperboard-tela-render/1", "engine": "tela", "version": VERSION, "mode": mode,
               "weights_gb": state["weights_gb"], "tier": state["tier"],
               "argv": argv, "exit_code": code, "wall_seconds": round(time.monotonic() - started, 3),
               "resources": metrics, "log": str(log),
               "output": {"path": str(output), "sha256": _sha256(output)} if output.is_file() else None}
    output.with_suffix(output.suffix + ".receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    if code or receipt["output"] is None:
        raise RuntimeError(f"tela 失敗（{code}），見 {log}")
    return receipt


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="clapperboard tela", description="選配引擎 Tela（MiniMax-H3）")
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("status")
    inst = sub.add_parser("install", help=f"下載官方 {VERSION} Windows 版並核對 SHA-256")
    inst.add_argument("--accept-license", action="store_true")
    fw = sub.add_parser("fetch-weights", help="下載已釘選來源與 SHA-256 的各模式權重（續傳）；已存在且核對通過者略過")
    fw.add_argument("--nvfp4", action="store_true", help="另下載選配的 Blackwell NVFP4 FL2VA 檢查點（12.8 GB）")
    fw.add_argument("--accept-license", action="store_true")
    r = sub.add_parser("render", help="以共用 GPU 仲裁執行一次 Tela 生成")
    r.add_argument("mode", choices=sorted(MODES))
    r.add_argument("--prompt", required=True)
    r.add_argument("-o", "--output", type=Path, required=True)
    for flag in ("--first", "--last", "--ref", "--size"):
        r.add_argument(flag)
    r.add_argument("--frames", type=int)
    r.add_argument("--seed", type=int)
    r.add_argument("--allow-large", action="store_true", help="允許超過 64 GB 常規門檻的模型（層串流／卸載）")
    r.add_argument("--structured", action="store_true", help="以 H3 結構化提示詞包裝 --prompt（動作描述），影格數對齊 5+17n")
    for flag in ("--scene", "--camera", "--soundscape", "--music", "--dialogue"):
        r.add_argument(flag, default="")
    r.add_argument("--audio", default="none", help="none、generate 或音檔路徑（預設 none）")
    r.add_argument("--steps", type=int)
    r.add_argument("--arg", dest="extra", action="append", default=[], help="原樣傳給 tela render 的額外參數，可重複")
    c = sub.add_parser("conform", help="把 Tela 片段依時間軸長度保留首尾影格並等距抽格（CPU）")
    c.add_argument("source", type=Path)
    c.add_argument("output", type=Path)
    c.add_argument("--frames", type=int, required=True)
    c.add_argument("--strategy", choices=(*STRATEGIES, "retime"), default="anchors",
                   help="anchors 保留首尾等距抽格；head 取開頭原速；tail 取結尾原速；retime 全部保留並變速")
    a = ap.parse_args(argv)
    extra = [] if a.action != "render" else ["--audio", a.audio, *(["--steps", str(a.steps)] if a.steps else []), *a.extra]
    if a.action == "status":
        result = status()
    elif a.action == "conform":
        result = conform(a.source, a.output, a.frames, a.strategy)
    elif a.action == "fetch-weights":
        if not a.accept_license:
            print(f"{LICENSE_SUMMARY}\n同意後加上 --accept-license。")
            return 2
        result = fetch_weights(optional_nvfp4=a.nvfp4)
    elif a.action == "install":
        if not a.accept_license:
            print(f"{LICENSE_SUMMARY}\n授權全文：{LICENSE_URL}\n同意後加上 --accept-license。")
            return 2
        result = install()
    else:
        prompt, frames = a.prompt, a.frames
        if a.structured:
            refs = [("identity", "the subject")] if a.mode == "ref" else ()
            prompt = h3_prompt(a.mode, scene=a.scene, action=a.prompt, camera=a.camera, soundscape=a.soundscape,
                               music=a.music, frames=frames, references=refs, dialogue=a.dialogue)
            frames = native_frames(frames) if frames else None
        result = render(a.mode, prompt, a.output, allow_large=a.allow_large, first=a.first, last=a.last, ref=a.ref, size=a.size,
                        frames=frames, seed=a.seed, extra=extra)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
