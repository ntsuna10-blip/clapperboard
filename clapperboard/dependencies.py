"""Optional engine and model installation: status, hardware-matched ComfyUI install, pinned model download.

Nothing here runs without an explicit user request. Existing installs are reused, never duplicated.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from clapperboard import comfy_locate
from clapperboard.tool_paths import ROOT, models_root

COMFYUI_TAG = "v0.45.0"
COMFYUI_ZIP = f"https://github.com/comfyanonymous/ComfyUI/archive/refs/tags/{COMFYUI_TAG}.zip"
UV_ZIP = "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"
TORCH_INDEX = "https://download.pytorch.org/whl/{}"
# Newest first; a wheel index is usable when the driver's CUDA runtime is at least that version.
CUDA_WHEELS = ((13.0, "cu130"), (12.9, "cu129"), (12.8, "cu128"), (12.6, "cu126"))
STATE = ROOT / "runs" / "dependencies"
_lock = threading.Lock()


def hardware() -> dict:
    """Detect the NVIDIA driver's CUDA version; choose compatible PyTorch wheel indexes."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return {"gpu": None, "cuda": None, "torch_indexes": ["cpu"]}
    try:
        text = subprocess.run([smi, "-q"], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return {"gpu": None, "cuda": None, "torch_indexes": ["cpu"]}
    name = re.search(r"Product Name\s*:\s*(.+)", text)
    cuda = re.search(r"CUDA (?:UMD )?Version\s*:\s*([0-9]+\.[0-9]+)", text)
    version = float(cuda[1]) if cuda else None
    indexes = [tag for minimum, tag in CUDA_WHEELS if version is not None and version >= minimum]
    return {"gpu": name[1].strip() if name else None, "cuda": cuda[1] if cuda else None,
            "torch_indexes": indexes + ["cpu"]}


def pinned_models() -> dict:
    """Weights with a pinned source, revision, checksum and license text (download-capable)."""
    from clapperboard import depth_control

    models = {}
    for name, model in depth_control.MODELS.items():
        path = model.get("repository_prefix", "") + model["path"]
        models[name] = {"path": model["path"], "license": model["license"],
                        "url": f"https://huggingface.co/{model['repository']}/resolve/{model['revision']}/{path}",
                        "sha256": model["sha256"], "license_url": model["license_source"],
                        "license_sha256": model["license_sha256"]}
    return models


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
    models = {name: {**info, "installed": (root / info["path"]).is_file()} for name, info in pinned_models().items()}
    return {"comfyui": {"path": str(runtime), "python": str(python),
                        "available": (runtime / "main.py").is_file() and python.is_file(),
                        "found": comfy_locate.locate(), "install": _job("comfyui")},
            "tela": tela.status(), "hardware": hardware(), "models_root": str(root),
            "profiles": diagnose.probe_models()["profiles"],
            "downloads": models, "download_job": _job("models")}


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


def _download(url: str, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    offset = part.stat().st_size if part.is_file() else 0
    request = urllib.request.Request(url, headers={"Range": f"bytes={offset}-"} if offset else {})
    with urllib.request.urlopen(request, timeout=60) as response:
        resumed = offset and response.status == 206  # server honoured the range: append
        with part.open("ab" if resumed else "wb") as out:
            shutil.copyfileobj(response, out, 1 << 20)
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
        comfy_locate.save({"comfyui": str(target), "python": str(exe)})
        _set_job("comfyui", state="done", torch=torch_version, cuda=cuda_ok == "True",
                 gpu=hw["gpu"], path=str(target))
    except Exception as exc:
        _set_job("comfyui", state="failed", error=str(exc))
        raise
    return _job("comfyui")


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
            pass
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
    inst = sub.add_parser("install-comfyui", help="依顯示卡安裝 ComfyUI 與相容 PyTorch（下載數 GB）")
    inst.add_argument("--yes", action="store_true", help="同意下載並安裝 ComfyUI（GPL-3.0）與 PyTorch")
    dl = sub.add_parser("download-model", help="下載已釘選來源與授權的模型")
    dl.add_argument("name", choices=sorted(pinned_models()))
    dl.add_argument("--accept-license", action="store_true", help="已閱讀並同意該模型授權")
    a = ap.parse_args(argv)
    if a.action == "status":
        result = status()
    elif a.action == "use-comfyui":
        result = set_comfyui(a.path, a.python)
    elif a.action == "install-comfyui":
        if not a.yes:
            print("需加上 --yes 表示同意下載 ComfyUI 與 PyTorch。")
            return 2
        result = install_comfyui()
    else:
        if not a.accept_license:
            model = pinned_models()[a.name]
            print(f"{a.name} 採 {model['license']}，授權全文：{model['license_url']}；同意後加上 --accept-license。")
            return 2
        result = download_model(a.name)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
