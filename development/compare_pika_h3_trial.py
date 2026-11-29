"""Check, run or compare the two prepared local Pika H3 Flex probes."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import time

from comfy_reconcile import canonical_id
from development.local_comfy_trial import write_new
from development.prepare_pika_h3_trial import MODE_INPUTS
from episode_animatic import bounded_read
from gpu_guard import quiet_hours
from media_runtime import BIN, MAX_VIDEO_BYTES
from production.assemble_comfy import run_encoder
from video_conform import conform_indices, select_filter
from windows_process_job import attach_decoder_job


def read_json(path):
    return json.loads(bounded_read(path.absolute(), 128 * 1024))


def check_pair(folder):
    plans = []
    candidates = []
    for mode, slots in MODE_INPUTS.items():
        stage = folder / mode
        plan = read_json(stage / "plan.json")
        operation = canonical_id(plan["operation_id"])
        if plan["mode"] != mode or tuple(item["slot"] for item in plan["references"]) != slots:
            raise ValueError(f"Unexpected reference roles for {mode}")
        canonical_id(plan["story_operation_id"])
        plans.append(plan)
        result_path = stage / "result.json"
        observed = read_json(result_path) if result_path.is_file() else {
            "operation_id": operation,
            "status": "PENDING_RECONCILIATION" if (stage / "submit-intent.json").exists() else "NOT_SUBMITTED",
        }
        if observed["operation_id"] != operation:
            raise ValueError(f"Result does not match its original {mode} operation")
        summary = {"mode": mode, "operation_id": operation, "status": observed["status"]}
        if observed["status"] == "PASS_TECHNICAL":
            content = bounded_read((stage / "probe.mp4").absolute(), MAX_VIDEO_BYTES)
            if (observed.get("full_decode"), sha256(content).hexdigest(), len(content)) != (
                    "PASS", observed["sha256"], observed["bytes"]):
                raise ValueError(f"The verified {mode} original has changed")
            summary["sha256"] = observed["sha256"]
        candidates.append(summary)
    ref, fl = plans
    common = ("story_operation_id", "story_sha256", "shot", "width", "height", "native_frames", "fps", "seed")
    if any(ref[key] != fl[key] for key in common) or (
            ref["width"], ref["height"], ref["native_frames"], ref["fps"]) != (288, 512, 124, 24):
        raise ValueError("Probes must share story, shot, seed, frame rate and resolution")
    if ref["references"][-1] != fl["references"][0]:
        raise ValueError("Both probes must use the same approved start frame")
    if candidates[0]["operation_id"] == candidates[1]["operation_id"]:
        raise ValueError("Each model route needs a distinct original operation")
    ready = all(row["status"] == "PASS_TECHNICAL" for row in candidates)
    return {**{key: ref[key] for key in common}, "status": "READY_TO_COMPARE" if ready else "WAITING_FOR_TRIALS",
            "candidates": candidates}


def conform_filter(native, delivery):
    selection = select_filter(conform_indices(native, delivery))
    return ",".join(filter(None, (selection, "setpts=N/(24*TB)", "setsar=1")))


def render_comparison(folder, output):
    report = check_pair(folder)
    if report["status"] != "READY_TO_COMPARE":
        return report
    if quiet_hours(time(), 60):
        return {**report, "status": "WAITING_FOR_DAYLIGHT"}
    if output.exists():
        raise FileExistsError("Choose a new comparison folder")
    with TemporaryDirectory(prefix=".ls4-pika-compare-", dir=output.parent) as work:
        stage = Path(work)
        bundle = stage / "bundle"
        bundle.mkdir()
        args = []
        for mode in MODE_INPUTS:
            original = (folder / mode / "probe.mp4").absolute()
            args += ["-threads", "1", "-protocol_whitelist", "file", "-enable_drefs", "0", "-use_absolute_path", "0",
                     "-f", "mov", "-i", str(original)]
        preview = bundle / "comparison.mp4"
        conform = conform_filter(report["native_frames"], 120)
        run_encoder([*args, "-filter_complex_threads", "1", "-filter_complex",
                     f"[0:v]{conform}[a];[1:v]{conform}[b];[a][b]hstack[out]",
                     "-map", "[out]", "-an", "-c:v", "libx264", "-threads:v", "1", "-pix_fmt", "yuv420p",
                     "-movflags", "+faststart", str(preview)], folder=stage, timeout=40)
        raw = subprocess.check_output([str(BIN / "ffprobe.exe"), "-v", "error", "-protocol_whitelist", "file",
                                       "-count_frames", "-show_streams", "-of", "json", str(preview)], timeout=15)
        stream, = json.loads(raw)["streams"]
        if (stream["codec_name"], stream["avg_frame_rate"], int(stream["nb_read_frames"]),
                stream["width"], stream["height"]) != ("h264", "24/1", 120, 576, 512):
            raise ValueError("Comparison did not decode to the expected 120 frames")
        result = {**report, "status": "PASS_TECHNICAL", "human_review": "PENDING", "comparison_frames": 120,
                  "preserved_source_frames": [0, report["native_frames"] - 1],
                  "left": "ref2va", "right": "fl2va", "comparison_sha256": sha256(preview.read_bytes()).hexdigest(),
                  "audio": "Silent comparison. Listen to each unchanged original separately."}
        write_new(bundle / "receipt.json", result)
        bundle.rename(output)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--run", action="store_true", help="Advance the prepared original operations in order")
    parser.add_argument("--render-dir", type=Path, help="Write a five-second local picture comparison when ready")
    args = parser.parse_args()
    report = check_pair(args.folder)
    if args.run and report["status"] != "READY_TO_COMPARE":
        from development.run_pika_h3_trial import run

        attach_decoder_job()
        for candidate in report["candidates"]:
            if candidate["status"] in {"PASS_TECHNICAL", "FAILED", "REJECTED", "CANCELLED"}:
                continue
            outcome = run(args.folder / candidate["mode"])
            if outcome["status"] not in {"PASS_TECHNICAL", "FAILED", "REJECTED", "CANCELLED"}:
                report = {**check_pair(args.folder), "dispatch": {**candidate, "status": outcome["status"]}}
                print(json.dumps(report, ensure_ascii=False))
                return
        report = check_pair(args.folder)
    elif args.render_dir:
        attach_decoder_job()
    if args.render_dir:
        report = render_comparison(args.folder, args.render_dir)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
