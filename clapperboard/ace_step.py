"""Local ACE-Step 1.5 command planner. The upstream runtime is separately installed."""
from __future__ import annotations

import json
from pathlib import Path

from clapperboard.produce import ProduceError, ROOT, sha256

API_VERSION = 1
RUNTIME = ROOT / "runtime" / "ace-step-1.5"
RUNTIME_FILES = ("cli.py", "LICENSE", "python/python.exe")
MODEL = "acestep-v15-turbo"
WEIGHTS = {
    f"{MODEL}/model.safetensors": "3f6e0797fad420a39bd33979eb6e840e30989e34a3794e843d23b60ec6e422d7",
    "Qwen3-Embedding-0.6B/model.safetensors": "0437e45c94563b09e13cb7a64478fc406947a93cb34a7e05870fc8dcd48e23fd",
    "vae/diffusion_pytorch_model.safetensors": "da17edb604c40deaf09e9b24974e590d1ca83a374070e5d0884cfa4bed9a99b0",
}
REVISION = "19671f406d603126926c1b7e2adc169acbcade22"


def checkpoint_root():
    from clapperboard.dependencies import model_bundle

    return model_bundle("ace-step", RUNTIME / "checkpoints", {Path(name).parts[0] for name in WEIGHTS})


def verify():
    root = RUNTIME.resolve()
    for relative in RUNTIME_FILES:
        if not (root / relative).is_file():
            raise ProduceError(f"Missing local ACE-Step runtime: {root / relative}")
    checkpoint = checkpoint_root()
    weights = {}
    for relative, expected in WEIGHTS.items():
        path = checkpoint / relative
        if not path.is_file() or sha256(path) != expected:
            raise ProduceError(f"Missing or changed ACE-Step weights: {path}")
        weights[relative] = {"sha256": expected, "bytes": path.stat().st_size}
    return {"model": MODEL, "repository": "ACE-Music/Ace-Step1.5", "revision": REVISION,
            "license": "MIT", "cli_sha256": sha256(root / "cli.py"), "weights": weights,
            "checkpoint_root": str(checkpoint)}


def plan(spec, run_dir, action, tools):
    import os

    root = RUNTIME.resolve()
    pinned_checkpoint = tools.get("checkpoint_root")
    checkpoint = Path(pinned_checkpoint) if pinned_checkpoint else checkpoint_root()
    config = run_dir / "cue.toml"
    settings = {
        "project_root": root.as_posix(), "checkpoint_dir": checkpoint.as_posix(),
        "save_dir": (run_dir / "output").as_posix(), "config_path": MODEL, "backend": "pt", "device": "cuda",
        "use_flash_attention": False, "offload_to_cpu": True, "offload_dit_to_cpu": False,
        "audio_format": "wav", "caption": tools["prompt"], "lyrics": "[Instrumental]",
        "duration": tools["duration"], "instrumental": True, "task_type": "text2music",
        "inference_steps": 8, "seed": tools["seed"], "seeds": [tools["seed"]], "thinking": False,
        "use_cot_metas": False, "use_cot_caption": False, "use_cot_lyrics": False,
        "use_cot_language": False, "batch_size": 1, "use_random_seed": False,
    }
    config.write_text("".join(f"{key} = {json.dumps(value, ensure_ascii=False)}\n"
                              for key, value in settings.items()), encoding="utf-8")
    # Upstream can try Hugging Face or ModelScope on a missing file. Keep this subprocess offline.
    launcher = (
        "import runpy,sys\n"
        "def offline(event,args):\n"
        "    if event == 'socket.connect': raise OSError('ACE-Step offline runtime')\n"
        "sys.addaudithook(offline)\n"
        "sys.argv=sys.argv[1:]\n"
        "runpy.run_path(sys.argv[0],run_name='__main__')\n"
    )
    env = {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
           "ACESTEP_COMPILE_MODEL": "0", "ACESTEP_CHECKPOINTS_DIR": str(checkpoint),
           "PYTHONUTF8": "1", "PYTHONNOUSERSITE": "1",
           "PYTHONPATH": os.pathsep.join(str(path) for path in (root, root / ".venv/Lib/site-packages"))}
    return {"cmd": [str(root / "python/python.exe"), "-B", "-c", launcher, str(root / "cli.py"),
                    "--config", str(config)], "cwd": root, "env": env, "progress_spec": None}
