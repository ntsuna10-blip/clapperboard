"""Run an explicitly selected local observation provider against pinned RGB frames."""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess

from clapperboard import dependencies, gpu, gpu_process, headless, plugins, visual
from clapperboard.produce import ProduceError, sha256, write_json

GROUP = "clapperboard.observers"
BUILTIN = "grounded-sam2"
API_VERSION = 1


def plan(spec, run_dir, action, tools):
    python = Path(tools["python"])
    if not python.is_file():
        raise ValueError(f"Observed Python runtime is missing: {python}")
    worker = Path(__file__).with_name("observed_worker.py")
    return {"cmd": [str(python), "-I", str(worker), str(run_dir)], "cwd": run_dir,
            "env": {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}, "progress_spec": None}


def verify(run, spec):
    """Check output coverage and mask integrity before presenting an evidence receipt."""
    result = json.loads((run / "detections.json").read_bytes())
    expected = Path(spec["frames"])
    if result["request_sha256"] != sha256(run / "request.json") or sha256(expected) != spec["frames_sha256"]:
        raise ProduceError("Observation request or frame manifest changed")
    tracking = "track_seeds" in spec
    schema = "clapperboard-observed-tracks/1" if tracking else "clapperboard-observed-detections/1"
    if result.get("schema") != schema:
        raise ProduceError("Unexpected observation result schema")
    for row, record in zip(json.loads(expected.read_bytes()), result["frames"], strict=True):
        if any(record[key] != row[key] for key in ("shot", "frame", "path", "sha256")):
            raise ProduceError("Observation output refers to the wrong frame")
        objects = record["tracks" if tracking else "detections"]
        if tracking and [obj["seed_id"] for obj in objects] != list(spec["track_seeds"]):
            raise ProduceError("Observation output changed tracked identities")
        for obj in objects:
            path = (run / obj["mask"]).resolve()
            if path.parent != run or sha256(path) != obj["mask_sha256"]:
                raise ProduceError("Invalid observation mask")


def main(argv=None):
    if argv and argv[0] == "compare":
        from clapperboard import observed_compare
        return observed_compare.main(argv[1:])
    parser = argparse.ArgumentParser(prog="clapperboard observe", epilog="使用 observe compare --help 查詢同機位比對。", description="從逐幀 RGB 素材產生偵測與遮罩收據")
    parser.add_argument("frames", type=Path, help="含 shot、frame、path、sha256 的 JSON 陣列")
    parser.add_argument("output", type=Path, help="新的觀測收據目錄")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--prompt")
    group.add_argument("--track-seeds", type=Path, help="首幀物件 ID 對應至像素 xyxy 框的 JSON")
    parser.add_argument("--provider", default=BUILTIN)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    parser.add_argument("--wait-gpu", type=float, default=gpu.PATIENT, metavar="SECONDS",
                        help="GPU 租約最長等待秒數（預設 %(default)s 秒，0 只試一次）")
    args = parser.parse_args(argv)
    frames_path = args.frames.resolve(strict=True)
    run = args.output.resolve()
    python, model_root = dependencies.observed_runtime(visual.RUNTIME)
    request = {"frames": str(frames_path), "frames_sha256": sha256(frames_path),
               "prompt": args.prompt, "device": args.device,
               "models": str(model_root)}
    if args.track_seeds:
        request["track_seeds"] = json.loads(args.track_seeds.read_bytes())
    ep = plugins.provider_entry(args.provider, GROUP, (BUILTIN,), "observer")
    if ep is None:
        planner = plan
        identity = plugins.builtin_identity(Path(__file__), BUILTIN, "clapperboard.observed:plan")
        identity.update(group=GROUP, worker_sha256=sha256(Path(__file__).with_name("observed_worker.py")))
    else:
        planner, identity = plugins.load(ep, kind="observer")
    lifecycle = (gpu_process.guarded_process(engine="observe", timeout=args.wait_gpu)
                 if args.device == "cuda" else nullcontext())
    with lifecycle as lease:
        run.mkdir(parents=True, exist_ok=False)
        write_json(run / "request.json", request | {"provider": identity})
        command = plugins.plan(planner, request, run, "observe", {"python": str(python)})
        with (run / "worker.log").open("wb") as log:
            options = dict(cwd=command.cwd, env=command.env, stdout=log,
                           stderr=subprocess.STDOUT, **headless.options())
            if lease is None:
                subprocess.run(command.cmd, check=True, **options)
            else:
                child = lease.popen(command.cmd, **options)
                # On Windows the managed process launches the provider inside its job.
                launch = {"caller_pid": os.getpid(), "managed_process_pid": child.pid}
                write_json(run / "worker-launch.json", launch)
                status = child.wait()
    if lease is not None:
        write_json(run / "worker-launch.json", launch | {"lease": lease.metrics})
        if status:
            raise subprocess.CalledProcessError(status, command.cmd)
    verify(run, request)
    print(run / "detections.json")
