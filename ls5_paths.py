"""Loopback and model locations shared by the LS5 launchers."""
from hashlib import sha256
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_PORT = 18656
RUNTIME_PATH = "/api/ls5/runtime"
DATA_ROOT_HEADER = "X-LS5-Data-Root"
TRIAL_DATA = ROOT / "data" / "trial-data"
MODEL_ROOT = Path(os.environ.get("LS5_MODEL_DIR") or ROOT / "models")
VISION_ROOT = Path(os.environ.get("LS5_VISION_DIR", ROOT / ".runtime" / "ls4-vision"))


def story_data_root(default=TRIAL_DATA):
    return Path(os.environ.get("LS5_DATA_DIR") or default).resolve()


def data_root_fingerprint(path):
    canonical = os.path.normcase(str(Path(path).resolve()))
    return sha256(canonical.encode("utf-8")).hexdigest()


def studio_port():
    try:
        port = int(os.environ.get("LS5_STUDIO_PORT", DEFAULT_PORT))
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise ValueError("LS5_STUDIO_PORT must be between 1 and 65535")
    return port


def studio_origin():
    return f"http://127.0.0.1:{studio_port()}"
