"""Find an existing local ComfyUI install and record it in config/tools.local.json."""
from __future__ import annotations

import argparse
import json
import os
import string
from pathlib import Path

from clapperboard.tool_paths import ROOT, settings

LOCAL_CONFIG = ROOT / "config" / "tools.local.json"
DEFAULT_RUNTIME = ROOT / "runtime" / "comfyui-v0.45.0"
DEFAULT_PYTHON = ROOT / "runtime" / "comfy-python" / "Scripts" / "python.exe"
EXCLUDED = (Path("D:/LS5"),)


def _resolve(value: str, root: Path = ROOT) -> Path:
    return (root / Path(value).expanduser()).resolve()


def configured(root: Path = ROOT) -> tuple[Path, Path]:
    """ComfyUI directory and its Python, from tools(.local).json or the bundled runtime layout."""
    conf = settings(root=root)
    runtime = _resolve(conf["comfyui"], root) if conf.get("comfyui") else DEFAULT_RUNTIME
    python = _resolve(conf["comfyui_python"], root) if conf.get("comfyui_python") else DEFAULT_PYTHON
    return runtime, python


def _excluded(path: Path) -> bool:
    resolved = path.resolve()
    return any(resolved == root or root in resolved.parents for root in EXCLUDED)


def _python_for(comfy: Path) -> Path | None:
    for candidate in (comfy.parent / "python_embeded" / "python.exe", comfy / ".venv" / "Scripts" / "python.exe",
                      comfy / "venv" / "Scripts" / "python.exe", comfy.parent / ".venv" / "Scripts" / "python.exe",
                      comfy.parent / "comfy-python" / "Scripts" / "python.exe"):
        if candidate.is_file():
            return candidate
    return None


def _candidates() -> list[Path]:
    home = Path.home()
    dirs = [Path(os.environ["COMFYUI_PATH"])] if os.environ.get("COMFYUI_PATH") else []
    dirs += sorted((ROOT / "runtime").glob("comfyui*"))
    for base in (home, home / "Documents", home / "Desktop", home / "Downloads"):
        dirs += [base / "ComfyUI", base / "ComfyUI_windows_portable" / "ComfyUI"]
    for drive in string.ascii_uppercase:
        root = Path(f"{drive}:/")
        if root.exists():
            dirs += [root / "ComfyUI", root / "ComfyUI_windows_portable" / "ComfyUI"]
    desktop = Path(os.environ.get("APPDATA", home)) / "ComfyUI" / "config.json"
    if desktop.is_file():
        try:
            base = json.loads(desktop.read_text(encoding="utf-8")).get("basePath")
        except (OSError, ValueError):
            base = None
        if base:
            dirs.append(Path(base))
    program = Path(os.environ.get("LOCALAPPDATA", home)) / "Programs"
    dirs += sorted(program.glob("*omfy*/resources/ComfyUI"))
    return dirs


def locate() -> list[dict]:
    found, seen = [], set()
    for comfy in _candidates():
        if not (comfy / "main.py").is_file() or _excluded(comfy):
            continue
        key = str(comfy.resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        python = _python_for(comfy)
        if python is None and comfy.parent.name == "resources":  # ComfyUI Desktop keeps its venv in basePath
            continue
        found.append({"comfyui": str(comfy.resolve()), "python": str(python.resolve()) if python else None,
                      "usable": python is not None and not _excluded(python)})
    return found


def save(entry: dict, path: Path = LOCAL_CONFIG) -> dict:
    current = json.loads(path.read_bytes()) if path.is_file() else {}
    current |= {"comfyui": entry["comfyui"], "comfyui_python": entry["python"]}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.part")
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return current


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="clapperboard comfyui", description="尋找本機已安裝的 ComfyUI")
    sub = ap.add_subparsers(dest="action", required=True)
    find = sub.add_parser("locate", help="搜尋常見位置並列出可用的 ComfyUI")
    find.add_argument("--save", action="store_true", help="把第一個可用結果寫入 config/tools.local.json")
    a = ap.parse_args(argv)
    runtime, python = configured()
    found = locate()
    usable = [item for item in found if item["usable"]]
    result = {"configured": {"comfyui": str(runtime), "python": str(python),
                             "available": (runtime / "main.py").is_file() and python.is_file()},
              "found": found}
    if a.save:
        if not usable:
            result["saved"] = None
            print(json.dumps(result, ensure_ascii=False, indent=2))
            print("找不到可用的 ComfyUI（需含 main.py 與其 Python 環境）。可設定 COMFYUI_PATH 後重試。")
            return 1
        save(usable[0])
        result["saved"] = {"path": str(LOCAL_CONFIG), **usable[0]}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
