"""Generate a local instrumental score from the work's frame-aligned audio cues."""
from __future__ import annotations

import argparse
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import re
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from clapperboard import audio_check, gpu_process, headless, plugins, scene_plan, work
from clapperboard.gpu import PATIENT, GPUQueueTimeout
from clapperboard.produce import FFMPEG, FFPROBE, ProduceError, _lock_guard, sha256, write_json

SCHEMA = "clapperboard-sound/1"
PROVIDER = "ace-step"
RATE = 48000
# Keep this under the verified 12 GB, no-LM profile. A longer film can use authored shorter cues
# or a pre-existing WAV in assemble.
MAX_SECONDS = 120
CUE_KINDS = {"music", "music_hit", "ambience", "soundscape"}
RUN_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")


def score_prompt(cues, frames, fps):
    scene_plan.audio_intent(cues, frames)
    if not any(cue["kind"] in CUE_KINDS for cue in cues):
        raise ValueError("The scene plan has no music or ambience cues")
    notes = "\n".join(f'{cue["frame"] / fps:.3f}s ({cue["kind"]}): {cue["note"]}'
                      for cue in cues if cue["kind"] != "dialogue")
    return ("Instrumental film score and ambience, without speech or singing. "
            "Respect the following sonic progression and rests. Times are cue targets.\n" + notes)


def directory(work_id, run_id=None):
    work.manifest_path(work_id)
    if run_id is not None and not RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid sound run ID")
    root = work.ROOT.resolve()
    return work.external_path(root, f"runs/works/{work_id}/sound" + (f"/{run_id}" if run_id else ""))


def read_receipt(work_id, run_id):
    run = directory(work_id, run_id)
    source = work.external_path(run, "receipt.json")
    raw = source.read_bytes()
    record = json.loads(raw)
    if (record["schema"], record["work"], record["run"]) != (SCHEMA, work_id, run_id):
        raise ValueError("Sound receipt belongs to a different work or run")
    return source, hashlib.sha256(raw).hexdigest(), record


def receipt(work_id, run_id):
    return read_receipt(work_id, run_id)[2]


def pinned_track(work_id, run_id, frames, fps, expected_cues=None):
    source, checksum, record = read_receipt(work_id, run_id)
    if record["status"] != "OUTPUT_PRODUCED" or (record["frames"], record["fps"]) != (frames, fps):
        raise ValueError("Sound run is incomplete or has a different frame lock")
    if expected_cues is not None and record["cues"] != expected_cues:
        raise ValueError("Sound cues do not match the take's recorded audio intent")
    run = directory(work_id, run_id)
    path = work.external_path(run, "score.wav")
    from clapperboard.integrity import verify_file
    check = verify_file(path, record["output"]["sha256"])
    if check["reason"]:
        raise ValueError(f"Generated score changed after generation: {check['reason']}")
    return path, source, checksum, record


def list_runs(work_id):
    root = directory(work_id)
    if not root.is_dir():
        return []
    rows = []
    for item in sorted(root.iterdir(), reverse=True):
        if item.is_dir() and not item.is_symlink() and RUN_ID.fullmatch(item.name):
            try:
                record = receipt(work_id, item.name)
                if record["status"] in {"QUEUED", "RUNNING", "FAILED", "OUTPUT_PRODUCED"}:
                    rows.append(record)
            except (OSError, ValueError, TypeError, KeyError, ProduceError):
                continue
    return rows


def queued_gpu(seconds, **options):
    from clapperboard.visual import RUNTIME

    if not RUNTIME.is_dir():
        raise FileNotFoundError(f"Missing GPU runtime directory: {RUNTIME}")
    return gpu_process.guarded_process(engine="ace-step", timeout=seconds, **options)


def format_score(run, raw, frames, fps, *, start_frame=0, cue_frames=None, name="score.wav"):
    samples, remainder = divmod(frames * RATE, fps)
    cue_frames = frames if cue_frames is None else cue_frames
    offset, offset_remainder = divmod(start_frame * RATE, fps)
    cue_samples, cue_remainder = divmod(cue_frames * RATE, fps)
    if remainder or offset_remainder or cue_remainder:
        raise ValueError("The timeline does not fall on a 48 kHz audio sample")
    if not 0 <= start_frame < start_frame + cue_frames <= frames:
        raise ValueError("The audio cue must fit the locked timeline")
    probe = audio_check.tools([FFPROBE, "-v", "error", "-select_streams", "a:0",
                               "-show_entries", "stream=duration", "-of", "csv=p=0", raw])
    if float(probe.stdout.strip()) + 0.1 < cue_samples / RATE:
        raise ValueError("Generated audio is shorter than the requested duration")
    path = run / name
    filters = f"aresample={RATE},apad,atrim=end_sample={cue_samples}"
    if offset or cue_samples != samples:
        filters += f",adelay={offset}S:all=1,apad,atrim=end_sample={samples}"
    produce_cmd = [FFMPEG, "-v", "error", "-nostdin", "-xerror", "-n", "-i", raw,
                   "-map", "0:a:0", "-ac", "2", "-ar", str(RATE),
                   "-af", filters, "-c:a", "pcm_s24le", path]
    audio_check.tools(produce_cmd)
    return {"path": path.name, "sha256": sha256(path), "samples": samples, "sample_rate": RATE,
            "channels": 2, "duration_seconds": frames / fps, "loudness": audio_check.measure(path)}


def run_score(work_id, run_id, seed, wait_seconds):
    spec = work.manifest(work_id)
    frames, fps = (spec["locked"][key] for key in ("frames", "fps"))
    if not 0 < frames / fps <= MAX_SECONDS or frames * RATE % fps:
        raise ValueError(f"Sound generation requires sample-aligned timing of up to {MAX_SECONDS} seconds")
    if not 0 <= seed < 2**31 or not 0 <= wait_seconds <= 86400:
        raise ValueError("Invalid seed or GPU queue timeout")
    source = work.external_path(work.manifest_path(work_id).parent, spec["production"]["scene_plan"])
    data = source.read_bytes()
    document = json.loads(data)
    if document["total_frames"] != frames or document["fps"] != fps:
        raise ValueError("Scene plan timing differs from the locked work")
    cues = document.get("audio_cues", [])
    prompt = score_prompt(cues, frames, fps)

    from clapperboard import ace_step

    version = plugins.builtin_identity(Path(ace_step.__file__), PROVIDER, "clapperboard.ace_step:plan")
    version["group"] = plugins.AUDIO_GROUP
    run = directory(work_id, run_id)
    run.mkdir(parents=True, exist_ok=True)
    record_path = work.external_path(run, "receipt.json")
    with work.external_path(run, ".guard").open("a+b") as guard:
        _lock_guard(guard)
        request = {"schema": SCHEMA, "work": work_id, "run": run_id, "frames": frames, "fps": fps,
                   "source": {"path": str(source), "sha256": hashlib.sha256(data).hexdigest()}, "cues": cues,
                   "prompt": prompt, "seed": seed, "plugin": version}
        if record_path.exists():
            previous = receipt(work_id, run_id)
            if previous["status"] != "QUEUED" or any(previous[key] != val for key, val in request.items()):
                raise ValueError("Sound run already exists; use status or choose a fresh run ID")
        record = request | {"status": "QUEUED", "director_review": "PENDING", "user_acceptance": "PENDING"}
        write_json(record_path, record)
        resources = record["resources"] = {}
        def queued(reason):
            record.update(reason=reason["detail"], resources=resources | reason)
            write_json(record_path, record)

        lease = None
        try:
            with queued_gpu(wait_seconds, metrics=resources, on_wait=queued) as lease:
                record.pop("reason", None)
                record["resources"] = lease.metrics
                render_score(run, spec, record, record_path, ace_step, lease=lease)
        except (OSError, ValueError, ProduceError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            if not isinstance(exc, GPUQueueTimeout) or exc.reason == "probe":
                record["status"] = "FAILED"
            record["reason"] = str(exc) or type(exc).__name__
            raise
        finally:
            record["resources"] = resources
            if lease is not None and "metrics" in record:
                record["metrics"]["peak_gpu_used_mib"] = lease.metrics.get("peak_vram_mib")
            write_json(record_path, record)
    return record


def render_score(run, spec, record, record_path, backend, *, lease):
    record["status"] = "RUNNING"
    write_json(record_path, record)
    record["models"] = backend.verify()
    plan = plugins.plan(backend.plan, spec, run, "generate",
                        {"prompt": record["prompt"], "seed": record["seed"],
                         "duration": max(10, math.ceil(record["frames"] / record["fps"])),
                         "checkpoint_root": record["models"].get("checkpoint_root")})
    start = time.monotonic()
    try:
        with (run / "generate.log").open("wb") as log:
            command = headless.command(plan.cmd)
            child = lease.popen(command, cwd=plan.cwd, env=plan.env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, **headless.options())
            status = child.wait(timeout=1800)
            if status:
                raise subprocess.CalledProcessError(status, command)
    finally:
        record["metrics"] = {"elapsed_seconds": round(time.monotonic() - start, 2)}
    wavs = list((run / "output").glob("*.wav"))
    if len(wavs) != 1:
        raise ValueError("ACE-Step did not produce exactly one WAV; see generate.log")
    record["output"] = format_score(run, wavs[0], record["frames"], record["fps"])
    record["status"] = "OUTPUT_PRODUCED"


def sfx_resources():
    from clapperboard import dependencies

    return dependencies.resolve("audio_sfx", preferred="stable-audio-3-sfx")


def sfx_workflow(models, prompt, seconds, seed):
    """The checked Stable Audio Small SFX graph used for the vending-machine ambience."""
    from clapperboard.visual import add_node

    graph = {}
    checkpoint = add_node(graph, "CheckpointLoaderSimple", ckpt_name=Path(models["checkpoint"]).name)
    clip = add_node(graph, "CLIPLoader", clip_name=Path(models["clip"]).name, type="stable_audio", device="default")
    positive = add_node(graph, "CLIPTextEncode", clip=clip, text=prompt)
    negative = add_node(graph, "CLIPTextEncode", clip=clip, text="")
    conditioning = add_node(graph, "ConditioningStableAudio", positive=positive, negative=negative,
                            seconds_start=0.0, seconds_total=seconds)
    latent = add_node(graph, "EmptyLatentAudio", seconds=seconds, batch_size=1)
    sampled = add_node(graph, "KSampler", model=checkpoint, positive=conditioning, negative=[conditioning[0], 1],
                       latent_image=latent, seed=seed, steps=8, cfg=1.0, sampler_name="lcm",
                       scheduler="simple", denoise=1.0)
    audio = add_node(graph, "VAEDecodeAudio", vae=[checkpoint[0], 2], samples=sampled)
    save = add_node(graph, "SaveAudioAdvanced", audio=audio, filename_prefix="sfx", format="flac")
    return graph, save[0]



FOLEY_NODE_NAME = "ComfyUI-HunyuanVideo-Foley"
FOLEY_NODE_COMMIT = "afd2960b8ad9036a9f55a15daf514112ff68e010"
FOLEY_NODE_ARCHIVE_SHA256 = "6101ee7aedc3ecd6f4a9366623db9efcc7b74850829d4093b6441fde2e06eab9"
FOLEY_NODE_TREE_SHA256 = "dfa6f82e69c2a7d5a6457687628e039b14c7120a8bf742b00265612e96912730"


def checked_foley_node(runtime):
    node = Path(runtime) / "custom_nodes" / FOLEY_NODE_NAME
    if not node.is_dir():
        raise ValueError(f"The pinned Foley node is missing: {node}")
    digest = hashlib.sha256()
    paths = sorted(node.rglob("*"), key=lambda path: tuple(part.casefold() for part in path.relative_to(node).parts))
    for path in paths:
        if "__pycache__" in path.relative_to(node).parts:
            continue
        attributes = getattr(path.lstat(), "st_file_attributes", 0)
        if path.is_symlink() or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"The Foley node contains a linked path: {path}")
        if path.is_file():
            entry = f"{path.relative_to(node).as_posix()}\0{sha256(path)}\n"
            digest.update(entry.encode("utf-8"))
    if digest.hexdigest() != FOLEY_NODE_TREE_SHA256:
        raise ValueError(f"The Foley node tree does not match commit {FOLEY_NODE_COMMIT}: {node}")
    return node


def foley_environment(models):
    # The upstream node uses the two repository names rather than filesystem paths.
    from clapperboard import visual

    cache = Path(models["siglip"]).parents[3]
    for model in ("siglip", "clap"):
        path = Path(models[model])
        repo = path.parents[2]
        if repo.parent != cache:
            raise ValueError("Both Foley encoders must use the same pinned local Hub cache")
        ref = repo / "refs/main"
        revision = path.parent.name
        if ref.exists() and ref.read_text(encoding="utf-8").strip() != revision:
            raise ValueError(f"Unexpected Foley encoder revision: {ref}")
        if not ref.exists():
            ref.parent.mkdir(parents=True, exist_ok=True)
            visual.write(ref, (revision + "\n").encode("ascii"))
    return {"HF_HUB_CACHE": str(cache), "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}


def foley_video_source(source, frames, fps, timeout):
    from clapperboard.upscale import _video_probe

    if source.suffix.lower() != ".mp4" or not source.is_file():
        raise ValueError("Video Foley requires an existing work-relative MP4")
    if not fps <= frames <= 10 * fps:
        raise ValueError("Video Foley requires a locked cue of one to ten seconds")
    try:
        stream = _video_probe(source, timeout)
        rate = Fraction(stream["avg_frame_rate"])
        duration = int(stream["duration_ts"]) * Fraction(stream["time_base"])
        matching = int(stream["nb_read_frames"]) == frames and rate == fps and duration * fps == frames
    except (KeyError, StopIteration, ValueError, ZeroDivisionError, subprocess.SubprocessError) as exc:
        raise ValueError("Could not verify the video Foley input timeline") from exc
    if not matching:
        raise ValueError("Video Foley requires an MP4 cut to the exact locked cue length and FPS")


def video_foley_workflow(models, video, prompt, frames, fps, seed):
    from clapperboard.upscale import _video_pixels
    from clapperboard.visual import add_node

    graph = {}
    pixels = _video_pixels(graph, video)
    model = add_node(graph, "HunyuanModelLoader", model_name=Path(models["checkpoint"]).name,
                     precision="bf16", quantization="fp8_e4m3fn")
    deps = add_node(graph, "HunyuanDependenciesLoader", vae_name=Path(models["vae"]).name,
                    synchformer_name=Path(models["sync"]).name)
    swap = add_node(graph, "HunyuanBlockSwap", blocks_to_swap=27,
                    use_non_blocking=False, prefetch_blocks=1, block_swap_debug=False)
    audio = add_node(graph, "HunyuanFoleySampler", image=pixels, hunyuan_model=model, hunyuan_deps=deps,
                     frame_rate=float(fps), duration=frames / fps, prompt=prompt,
                     negative_prompt="music, narration, clipping", cfg_scale=4.5, steps=25,
                     sampler="euler", batch_size=1, seed=seed, force_offload=True, block_swap_args=swap)
    out = add_node(graph, "SaveAudioAdvanced", audio=audio, filename_prefix="foley", format="flac")
    return graph, out[0]


def mix_delivery(video, wav, output_dir, *, gain_db=0.0, timeout=120):
    from clapperboard.upscale import _video_probe

    video, wav = Path(video).resolve(strict=True), Path(wav).resolve(strict=True)
    if wav.suffix.lower() != ".wav" or video.suffix.lower() != ".mp4" or not math.isfinite(gain_db):
        raise ValueError("Mix delivery requires an MP4, a WAV, and finite gain")
    run = Path(output_dir).resolve()
    run.mkdir(parents=True)
    expected = _video_probe(video, timeout)
    duration = (int(expected["duration_ts"]) * Fraction(expected["time_base"])
                if "duration_ts" in expected else Fraction(expected["duration"]))
    samples = round(duration * RATE)
    if samples < 1:
        raise ValueError("Mix delivery requires a video with positive duration")
    source_hashes = {
        "video": {"path": str(video), "sha256": sha256(video)},
        "audio": {"path": str(wav), "sha256": sha256(wav)},
    }
    filters = f"[1:a:0]volume={gain_db:g}dB"
    if audio_check.has_audio(video):
        filters += "[added];[0:a:0][added]amix=inputs=2:duration=longest:normalize=0"
    trim = f"apad=whole_len={samples},atrim=end_sample={samples}"
    filters += f",aresample={RATE},{trim}[mix]"
    low, high, peak = audio_check.TARGET
    # Leave headroom for AAC reconstruction peaks and use the center of the LUFS band.
    target = f"loudnorm=I={(low + high) / 2:g}:TP={peak - 1:g}:LRA=11"
    ffmpeg = [str(FFMPEG), "-hide_banner", "-nostdin", "-xerror"]
    output = run / "video.mp4"
    with TemporaryDirectory(dir=run) as tmp:
        pcm = Path(tmp) / "mix.wav"
        subprocess.run(
            [*ffmpeg, "-v", "error", "-i", str(video), "-i", str(wav), "-filter_complex", filters,
             "-map", "[mix]", "-c:a", "pcm_f32le", str(pcm)],
            check=True, capture_output=True, timeout=timeout,
        )
        first = subprocess.run(
            [*ffmpeg, "-i", str(pcm), "-af", f"{target}:print_format=json", "-f", "null", "-"],
            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        stats = audio_check.loudnorm_stats(first.stderr)
        before = {"integrated_lufs": audio_check.finite(stats["input_i"]),
                  "true_peak_dbtp": audio_check.finite(stats["input_tp"])}
        measured = {"I": "input_i", "TP": "input_tp", "LRA": "input_lra", "thresh": "input_thresh"}
        parameters = [f"measured_{key}={stats[field]}" for key, field in measured.items()]
        parameters.append(f"offset={stats['target_offset']}")
        normalizable = all(audio_check.finite(stats[field]) is not None for field in (*measured.values(), "target_offset"))
        audio_filters = f"aresample={RATE},{trim}"
        if normalizable:
            audio_filters = f"{target}:{':'.join(parameters)}:linear=true,{audio_filters}"
        mixed = Path(tmp) / "video.mp4"
        subprocess.run(
            [*ffmpeg, "-v", "error", "-i", str(video), "-i", str(pcm), "-map", "0:v:0", "-map", "1:a:0",
             "-af", audio_filters, "-c:v", "copy", "-c:a", "aac", "-movflags", "+faststart", str(mixed)],
            check=True,
            capture_output=True,
            timeout=timeout,
        )
        observed = _video_probe(mixed, timeout)
        if any(expected[k] != observed[k] for k in ("width", "height", "codec_name", "nb_read_frames")):
            raise ValueError("Mixed delivery changed the video stream or its frame count")
        subprocess.run(
            [
                str(FFMPEG),
                "-nostdin",
                "-v",
                "error",
                "-xerror",
                "-i",
                str(mixed),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0",
                "-f",
                "null",
                "-",
            ],
            check=True,
            capture_output=True,
            timeout=timeout,
        )
        if any(sha256(Path(item["path"])) != item["sha256"] for item in source_hashes.values()):
            raise ValueError("Mix inputs changed during execution")
        loudness = audio_check.measure(mixed)
        mixed.replace(output)
    receipt = {
        "schema": "clapperboard-delivery-mix/1",
        "inputs": source_hashes,
        "gain_db": gain_db,
        "full_decode": "PASS",
        "frames": int(observed["nb_read_frames"]),
        "normalization": "two_pass_loudnorm" if normalizable else "unmeasurable_audio",
        "loudness_before": before,
        "loudness": loudness,
        "output": {"path": str(output), "sha256": sha256(output)},
    }
    write_json(run / "receipt.json", receipt)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(prog="clapperboard sound")
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("generate", "status"):
        command = actions.add_parser(name)
        command.add_argument("work")
        command.add_argument("run_id")
        if name == "generate":
            command.add_argument("--seed", type=int, default=1701)
            command.add_argument("--wait-gpu", type=float, default=PATIENT, metavar="SECONDS")
    actions.add_parser("sfx-status")
    mix = actions.add_parser("mix-delivery")
    mix.add_argument("video", type=Path)
    mix.add_argument("wav", type=Path)
    mix.add_argument("output", type=Path)
    mix.add_argument("--gain-db", type=float, default=0.0)
    args = parser.parse_args(argv)
    try:
        if args.action == "mix-delivery":
            result = mix_delivery(args.video, args.wav, args.output, gain_db=args.gain_db)
        elif args.action == "sfx-status":
            result = sfx_resources()
        elif args.action == "generate":
            result = run_score(args.work, args.run_id, args.seed, args.wait_gpu)
        else:
            result = receipt(args.work, args.run_id)
    except (OSError, ValueError, KeyError, ProduceError, subprocess.SubprocessError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
