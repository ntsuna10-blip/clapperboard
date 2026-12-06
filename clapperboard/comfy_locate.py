"""Find an existing local ComfyUI install and record it in config/tools.local.json."""
from __future__ import annotations

import argparse
import json
import os
import re
import string
from pathlib import Path

from clapperboard.tool_paths import ROOT, models_root, settings

LOCAL_CONFIG = ROOT / "config" / "tools.local.json"
DEFAULT_RUNTIME = ROOT / "runtime" / "comfyui-v0.47.0"
DEFAULT_PYTHON = ROOT / "runtime" / "comfy-python" / "Scripts" / "python.exe"
EXCLUDED = (Path("D:/LS5"),)
# Every model folder a workflow may use; ComfyUI ignores the ones that do not exist.
MODEL_FOLDERS = (
    "audio", "audio_encoders", "background_removal", "checkpoints", "clip", "clip_vision", "controlnet",
    "detection", "diffusion_models", "embeddings", "foley", "frame_interpolation", "geometry_estimation",
    "gligen", "hypernetworks", "latent_upscale_models", "loras", "model_patches", "optical_flow",
    "photomaker", "style_models", "text_encoders", "unet", "upscale_models", "vae", "vae_approx",
)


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


def desktop_base() -> Path | None:
    config = Path(os.environ.get("APPDATA", Path.home())) / "ComfyUI" / "config.json"
    try:
        value = json.loads(config.read_text(encoding="utf-8-sig")).get("basePath")
        return Path(value).expanduser() if isinstance(value, str) and Path(value).expanduser().is_absolute() else None
    except (OSError, ValueError, AttributeError):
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
    if base := desktop_base():
        dirs.append(base)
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


def extra_model_folders(config: Path) -> list[tuple[bool, Path]]:
    """Read ComfyUI's extra paths mapping, including its literal multiline paths.

    Only the documented path fields are read. This discovery does not load YAML
    tags, aliases, or arbitrary objects.
    """
    try:
        lines = config.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return []
    groups, group, block = [], None, None
    for line in lines:
        line = re.split(r"\s+#", line, maxsplit=1)[0].rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if block is not None and indent > block[0]:
            group[block[1]].append(line.strip())
            continue
        block = None
        key, separator, value = line.strip().partition(":")
        if not separator:
            continue
        if indent == 0:
            group = {}
            groups.append(group)
        elif group is not None:
            value = value.strip().strip("'\"")
            if value in ("|", "|-", "|+"):
                block = (indent, key)
                group[key] = []
            elif value and not value.startswith(("!", "&", "*", "{", "[")):
                group[key] = [value]
    results = []
    for group in groups:
        base_path = (group.get("base_path") or ["."])[0]
        base = (config.parent / Path(os.path.expandvars(base_path)).expanduser()).resolve()
        preferred = (group.get("is_default") or [""])[0].lower() in {"true", "yes"}
        for key, values in group.items():
            if key in {"base_path", "is_default", "custom_nodes", "configs", "datasets"}:
                continue
            for value in values:
                folder = (base / Path(os.path.expandvars(value.strip("'\""))).expanduser()).resolve()
                results.append((preferred, folder.parent if folder.name.lower() == key else folder))
        if "base_path" in group and not any(key not in {"base_path", "is_default"} for key in group):
            results.append((preferred, base))
    return results


def model_folder_choices(root: Path = ROOT, *, installs=None) -> list[Path]:
    local = root / "config" / "tools.local.json"
    current = json.loads(local.read_bytes()).get("models") if local.is_file() else None
    if installs is None:
        installs = locate()
    comfy = list(dict.fromkeys([configured(root)[0], *(Path(item["comfyui"]) for item in installs)]))
    desktop = desktop_base()
    contexts = comfy if desktop is None else [desktop, *comfy]
    preferred, defaults, extras = [], [], []
    for folder in contexts:
        defaults.append(folder / "models")
        for config in (folder / "extra_model_paths.yaml", folder / "extra_models_config.yaml"):
            for first, path in extra_model_folders(config):
                (preferred if first else extras).append(path)
    choices = [_resolve(current, root)] if isinstance(current, str) and current.strip() else []
    retired = Path("D:/OTHER/models")
    choices.extend(path for path in (item.resolve() for item in (*preferred, *defaults, *extras))
                   if path.is_dir() and not _excluded(path) and not path.is_relative_to(retired))
    choices.append(root / "models")
    return list(dict.fromkeys(choices))


def extra_model_paths(runtime: Path, models: Path | None = None, root: Path = ROOT) -> Path:
    """Keep runtime/extra_model_paths.yaml pointing at the one shared weight store.

    Generated here so install, upgrade, downgrade and re-point all leave the same file behind.
    Written only when it changed; the return value is the config path.
    """
    models = models_root(root=root) if models is None else Path(models)
    lines = ["# Generated by Clapperboard; D:/models is the only weight store.", "clapperboard:",
             f"  base_path: {models.as_posix()}", "  is_default: true"]
    lines.extend(f"  {name}: {name}" for name in MODEL_FOLDERS)
    text = "\n".join(lines) + "\n"
    target = Path(runtime) / "extra_model_paths.yaml"
    if not target.is_file() or target.read_text(encoding="utf-8") != text:
        target.parent.mkdir(parents=True, exist_ok=True)
        pending = target.with_suffix(".yaml.part")
        pending.write_text(text, encoding="utf-8")
        pending.replace(target)
    return target


def save(entry: dict, path: Path = LOCAL_CONFIG, *, root: Path = ROOT) -> dict:
    current = json.loads(path.read_bytes()) if path.is_file() else {}
    current |= {"comfyui": entry["comfyui"], "comfyui_python": entry["python"]}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.part")
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    extra_model_paths(Path(entry["comfyui"]), root=root)
    return current


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="clapperboard comfyui", description="尋找本機已安裝的 ComfyUI")
    sub = ap.add_subparsers(dest="action", required=True)
    find = sub.add_parser("locate", help="搜尋常見位置並列出可用的 ComfyUI")
    find.add_argument("--save", action="store_true", help="把第一個可用結果寫入 config/tools.local.json")
    models = sub.add_parser("models-folder", help="依本機設定與既有 ComfyUI 偵測模型資料夾")
    models.add_argument("--root", type=Path, default=ROOT, help="拍板安裝目錄")
    models.add_argument("--output", type=Path, help="將第一個候選寫為安裝程式可讀的 UTF-8 文字")
    a = ap.parse_args(argv)
    if a.action == "models-folder":
        choices = model_folder_choices(a.root.resolve())
        if a.output:
            a.output.write_text(str(choices[0]), encoding="utf-8-sig")
        else:
            print(json.dumps({"path": str(choices[0]), "choices": list(map(str, choices))}, ensure_ascii=False))
        return 0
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


if __name__ == "__main__":
    raise SystemExit(main())
