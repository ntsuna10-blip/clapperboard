"""Identify the approved local ComfyUI H3 session before dispatch."""
import ctypes
import json
from pathlib import Path
from stat import S_ISDIR, S_ISREG

import comfy_h3
from development.local_comfy_trial import DATA, creation_date, plan
from episode_library import plain_entry


MIN_RAM_BYTES = 32 * 1024**3


def free_ram():
    class MemoryStatus(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                    ("memory", ctypes.c_uint64 * 7)]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("Could not read system memory")
    return status.memory[1]


def metadata(session):
    if any(plain_entry(path, S_ISDIR) is None for path in (session, *session.parents)):
        raise ValueError("H3 session path is unavailable or unsafe")
    files = [session / name for name in ("launch-plan.json", "process.json", "model-paths.yaml")]
    if any((entry := plain_entry(path, S_ISREG)) is None or entry.st_nlink != 1 or entry.st_size > 32_768
           for path in files):
        raise ValueError("H3 runtime metadata is unavailable or unsafe")
    saved, process, model_paths = (json.loads(path.read_bytes()) for path in files)
    expected = plan(Path(saved["cwd"]), Path(model_paths["ls4"]["base_path"]), session, comfy_h3.PORT,
                    version=comfy_h3.VERSION)
    if saved != expected or model_paths != expected["model_paths"]:
        raise ValueError("H3 launch metadata no longer matches source and configuration")
    return saved, process


def check_runtime(stats, input_dir, port):
    if input_dir is None:
        return "PROVIDER_IDENTITY_MISMATCH"
    session = input_dir.parent
    if session.parent != DATA or (session.name != comfy_h3.SESSION and not session.name.startswith("ls5-")):
        return "PROVIDER_IDENTITY_MISMATCH"
    try:
        launch, process = metadata(session)
        if (port != comfy_h3.PORT or process["port"] != port
                or input_dir != session / "input" or stats["system"]["argv"] != launch["command"][1:]
                or not process["creation_date"] or creation_date(process["pid"]) != process["creation_date"]
                or not any(device.get("type") == "cuda" for device in stats["devices"])):
            return "PROVIDER_IDENTITY_MISMATCH"
        if free_ram() < MIN_RAM_BYTES:
            return "RAM_LIMIT"
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return "PROVIDER_IDENTITY_UNVERIFIED"
    return None
