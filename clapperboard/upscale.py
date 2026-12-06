"""Opt-in spatial and temporal upscaling for delivery."""
from contextlib import contextmanager
from fractions import Fraction
import json
import re
from pathlib import Path
import shutil
import subprocess
import time
from tempfile import TemporaryDirectory

from clapperboard import visual
from clapperboard.produce import FFMPEG, FFPROBE, ProduceError, _lock_guard, digest, sha256


REALESRGAN = "realesrgan-x2"
WEIGHT = "RealESRGAN_x2plus.pth"
WEIGHT_SHA256 = "49fafd45f8fd7aa8d31ab2a22d14d91b536c34494a5cfe31eb5d89c2fa266abb"
SEEDVR2 = "seedvr2-3b-int8"
RELAYVSR = "relayvsr-2x"
METHODS = ("lanczos", REALESRGAN, SEEDVR2, RELAYVSR, "auto")
SOURCE = "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth"


def setting(spec):
    name = spec["production"].get("delivery_upscale", "lanczos")
    if name not in METHODS:
        raise ValueError(f"Unsupported production.delivery_upscale: {name}")
    return name


def checked_weight(path=None):
    from clapperboard import dependencies

    if path is None:
        path = next((root / "upscale_models" / WEIGHT for root in
                     dependencies.model_search_roots(runtime=visual.RUNTIME)
                     if (root / "upscale_models" / WEIGHT).is_file()),
                    visual.RUNTIME / "models" / "upscale_models" / WEIGHT)
    path = dependencies.safe_model_path(path)
    if not path.is_file() or sha256(path) != WEIGHT_SHA256:
        raise ValueError(f"RealESRGAN requires the verified v0.2.1 model at {path}")
    return path


def enlarges(sample_size, output_size):
    return any(target > source for target, source in zip(output_size, sample_size))


def output_pixels(graph, pixels, sample_size, output_size, method, *, seed=1701):
    from clapperboard.visual import add_node

    if output_size is None or output_size == sample_size:
        return pixels
    if method in (SEEDVR2, RELAYVSR) and enlarges(sample_size, output_size):
        from clapperboard import dependencies

        candidate = next(item for item in dependencies.CAPABILITIES["video_upscale"] if item["id"] == method)
        models = {slot: options[0]["path"] for slot, options in dependencies.candidate_slots(candidate).items()}
        transform = _seedvr2_pixels if method == SEEDVR2 else _relayvsr_pixels
        return transform(graph, pixels, models, *output_size, seed)
    if method == REALESRGAN and enlarges(sample_size, output_size):
        model = add_node(graph, "UpscaleModelLoader", model_name=WEIGHT)
        pixels = add_node(graph, "ImageUpscaleWithModel", upscale_model=model, image=pixels)
    return add_node(
        graph,
        "ImageScale",
        image=pixels,
        upscale_method="lanczos",
        width=output_size[0],
        height=output_size[1],
        crop="center",
    )


def _scale(graph, image, width, height):
    return visual.add_node(
        graph, "ImageScale", image=image, width=width, height=height, upscale_method="lanczos", crop="disabled"
    )


def _video_pixels(graph, video):
    load = visual.add_node(graph, "LoadVideo", file=video)
    return visual.add_node(graph, "GetVideoComponents", video=load)


def _upscale_models(graph, models):
    return (
        visual.add_node(graph, "UNETLoader", unet_name=Path(models["unet"]).name, weight_dtype="default"),
        visual.add_node(graph, "VAELoader", vae_name=Path(models["vae"]).name),
    )


def _sample(graph, model, positive, negative, latent, seed):
    return visual.add_node(
        graph,
        "KSampler",
        model=model,
        positive=positive,
        negative=negative,
        latent_image=latent,
        seed=seed,
        steps=1,
        cfg=1.0,
        sampler_name="euler",
        scheduler="simple",
        denoise=1.0,
    )


def _seedvr2_pixels(graph, source, models, width, height, seed):
    add = visual.add_node
    model, vae = _upscale_models(graph, models)
    resized = _scale(graph, source, width, height)
    prepared = add(graph, "SeedVR2Preprocess", resized_images=resized)
    latent = add(graph, "VAEEncode", pixels=prepared, vae=vae)
    chunks = add(graph, "SeedVR2TemporalChunk", latent=latent, temporal_overlap=0, chunking_mode="auto")
    positive = add(graph, "SeedVR2Conditioning", model=model, vae_conditioning=chunks)
    sampled = _sample(graph, model, positive, [positive[0], 1], chunks, seed)
    merged = add(graph, "SeedVR2TemporalMerge", latents=sampled, temporal_overlap=[chunks[0], 1])
    decoded = add(graph, "VAEDecode", samples=merged, vae=vae)
    finished = add(
        graph, "SeedVR2PostProcessing", images=decoded, original_resized_images=resized, color_correction_method="none"
    )
    return _scale(graph, finished, width, height)


def _relayvsr_pixels(graph, source, models, width, height, seed, *, detail=1.0):
    add = visual.add_node
    model, vae = _upscale_models(graph, models)
    positive = add(graph, "RelayVSRConditioning", model=model, images=source)
    negative = add(graph, "ConditioningZeroOut", conditioning=positive)
    sampled = _sample(graph, model, positive, negative, [positive[0], 1], seed)
    decoded = add(graph, "VSRDecode", vae=vae, samples=sampled, images=source, detail=detail)
    return _scale(graph, decoded, width, height)


def seedvr2_video_workflow(video, models, width, height, seed):
    graph = {}
    pixels = _seedvr2_pixels(graph, _video_pixels(graph, video), models, width, height, seed)
    out = visual.add_node(graph, "SaveImage", images=pixels, filename_prefix="upscale")
    return graph, out[0]


def relayvsr_video_workflow(video, models, width, height, seed, *, detail=1.0):
    graph = {}
    pixels = _relayvsr_pixels(graph, _video_pixels(graph, video), models, width, height, seed, detail=detail)
    out = visual.add_node(graph, "SaveImage", images=pixels, filename_prefix="upscale")
    return graph, out[0]


def _realesrgan_workflow(video, models, width, height, seed):
    graph = {}
    source = _video_pixels(graph, video)
    model = visual.add_node(graph, "UpscaleModelLoader", model_name=Path(models["upscale"]).name)
    pixels = visual.add_node(graph, "ImageUpscaleWithModel", image=source, upscale_model=model)
    output = visual.add_node(graph, "SaveImage", images=_scale(graph, pixels, width, height), filename_prefix="upscale")
    return graph, output[0]


def _ffmpeg(*args, timeout):
    return subprocess.run(
        [str(FFMPEG), "-nostdin", "-v", "error", "-xerror", *map(str, args)],
        capture_output=True,
        check=True,
        timeout=timeout,
    ).stdout


def _streams(path, timeout):
    result = subprocess.run(
        [str(FFPROBE), "-v", "error", "-count_frames", "-show_streams", "-of", "json", str(path)],
        capture_output=True, check=True, timeout=timeout,
    )
    return json.loads(result.stdout)["streams"]


def _video_probe(path, timeout):
    video = next((row for row in _streams(path, timeout) if row["codec_type"] == "video"), None)
    if video is None:
        raise ValueError("No video stream in upscale input or output")
    return video


def _audio_evidence(path, timeout):
    audio = [stream for stream in _streams(path, timeout) if stream["codec_type"] == "audio"]
    if not audio:
        return []
    hashes = _ffmpeg("-i", path, "-map", "0:a", "-c:a", "copy", "-f", "streamhash", "-", timeout=timeout)
    pins = hashes.decode("ascii").splitlines()
    if len(pins) != len(audio) or any(int(row.get("nb_read_frames", 0)) <= 0 for row in audio):
        raise ValueError("Audio track has no decodable samples")
    return [{"packet_hash": pin, "codec": row["codec_name"], "channels": row["channels"],
             "sample_rate": row["sample_rate"], "start": row["start_time"], "duration": row["duration"]}
            for row, pin in zip(audio, pins, strict=True)]


def _verify_audio(source, output, timeout):
    actual = _audio_evidence(output, timeout)
    if actual != source:
        raise ValueError("Upscale did not retain the source audio packets and timing")
    return actual


def _reject_black(path, count, fps, timeout, *, sequence=False):
    # Catch placeholder clips. Authored cuts may legitimately contain black frames.
    result = subprocess.run(
        [str(FFMPEG), "-nostdin", "-v", "info", "-xerror",
         *map(str, ["-framerate", fps] if sequence else []), "-i", str(path),
         "-map", "0:v:0", "-an", "-vf", f"blackdetect=d={(count - 1) / fps}:pix_th=0.10",
         "-f", "null", "-"], capture_output=True, check=True, timeout=timeout,
    )
    if any(abs(float(start)) < 1e-7 and float(end) + 1e-6 >= (count - 1) / fps
           for start, end in re.findall(rb"black_start:([-0-9.e+]+) black_end:([-0-9.e+]+)", result.stderr)):
        last = _ffmpeg(*(["-framerate", fps] if sequence else []), "-i", path,
                       "-vf", f"select=eq(n\\,{count - 1}),scale=32:18,format=gray",
                       "-an", "-f", "rawvideo", "-", timeout=timeout)
        if len(last) != 32 * 18 or sum(value <= 26 for value in last) >= 0.98 * len(last):
            raise ValueError("Upscale media is entirely black")


def _model_pins(result):
    pins = {}
    for slot, filename in result.get("files", {}).items():
        actual = sha256(Path(filename))
        record = result.get("model_artifacts", {}).get(slot, {})
        if record.get("expected_sha256") and record["expected_sha256"] != actual:
            raise ValueError(f"Upscale weight SHA-256 mismatch: {slot}")
        pins[slot] = {"sha256": actual, "revision": record.get("upstream_revision")}
    return pins


def _flicker(path, timeout, *, fps=None):
    frames = _ffmpeg(
        *(["-framerate", fps] if fps else []),
        "-i",
        path,
        "-vf",
        "scale=32:18,format=gray",
        "-an",
        "-f",
        "rawvideo",
        "-",
        timeout=timeout,
    )
    stride = 32 * 18
    if not frames or len(frames) % stride:
        raise ValueError("Incomplete video decode during flicker measurement")
    count = len(frames) // stride
    delta = sum(abs(a - b) for a, b in zip(frames[stride:], frames[:-stride]))
    return count, round(delta / (max(1, count - 1) * stride * 255), 6)


def upscale_clip(
    source_dir_or_mp4, output_dir, *, method="auto", width, height, fps=24, seed=1701, timeout=1800, allow_large=False,
    require_audio=False,
):
    from clapperboard import dependencies

    if method not in METHODS:
        raise ValueError(f"Unsupported upscale method: {method}")
    if (
        width < 2
        or height < 2
        or width % 2
        or height % 2
        or not 1 <= fps <= 120
        or timeout < 1
        or not 0 <= seed < 2**64
    ):
        raise ValueError("Upscale requires even dimensions, fps 1-120, a positive timeout and a uint64 seed")
    source = Path(source_dir_or_mp4).resolve(strict=True)
    if not source.is_dir() and source.suffix.lower() != ".mp4":
        raise ValueError("Upscale input must be an MP4 or a frame directory")
    result = dependencies.require(
        "video_upscale", preferred=None if method == "auto" else method, allow_large=allow_large
    )
    method = result["id"]
    run = Path(output_dir).resolve()
    if run == source or run in source.parents:
        raise ValueError("Upscale output must be separate from its source")
    run.mkdir(parents=True, exist_ok=True)
    with _locked_run(run):
        return _upscale_locked(source, run, result, width, height, fps, seed, timeout, require_audio)


@contextmanager
def _locked_run(run):
    with (run / ".lock.guard").open("a+b") as guard:
        try:
            _lock_guard(guard)
        except OSError as exc:
            raise ProduceError(f"Upscale run is locked: {run}") from exc
        yield


def _upscale_locked(source, run, result, width, height, fps, seed, timeout, require_audio):
    started = time.monotonic()
    metrics = {}
    method = result["id"]
    audio = []
    if source.is_dir():
        frames = sorted(path for path in source.iterdir()
                        if path.is_file() and path.suffix.lower() in (".png", ".jpg", ".jpeg"))
        if not frames or len({p.suffix.lower() for p in frames}) != 1:
            raise ValueError("Use a non-empty frame directory with one image extension")
        source_hashes = {path.name: sha256(path) for path in frames}
        count = len(frames)
    else:
        source_hashes = {source.name: sha256(source)}
        probe = _video_probe(source, timeout)
        count = int(probe["nb_read_frames"])
        if Fraction(probe["avg_frame_rate"]) != fps or Fraction(probe["start_time"]) != 0:
            raise ValueError("MP4 upscale requires a zero-start source at the requested fps")
        audio = _audio_evidence(source, timeout)
    if count < 1:
        raise ValueError("No complete input frames")
    if require_audio and not audio:
        raise ValueError("Upscale source is missing required audio")
    models = _model_pins(result)
    identity = {"source": source_hashes, "method": method, "dimensions": [width, height],
                "fps": fps, "seed": seed, "weights": models, "implementation": sha256(Path(__file__)),
                "ffmpeg": sha256(FFMPEG), "ffprobe": sha256(FFPROBE)}
    if method != "lanczos":
        from clapperboard import gpu

        runtime = visual.RUNTIME
        sources = [*runtime.glob("*.py"), *(p for folder in ("comfy", "comfy_extras", "comfy_execution", "comfy_api")
                    for p in (runtime / folder).rglob("*.py"))]
        python = visual.DEFAULT_PYTHON
        engine = subprocess.run(
            [str(python), "-I", "-B", "-c",
             "from importlib.metadata import distributions; import json, sys;"
             "print(json.dumps([sys.version, sorted((d.name, d.version) for d in distributions())]))"],
            capture_output=True, check=True, timeout=min(timeout, 20),
        )
        identity["runtime"] = {
            "python": sha256(python), "packages": json.loads(engine.stdout),
            "comfy": digest({p.relative_to(runtime).as_posix(): sha256(p) for p in sources}),
        }
        identity["device"] = json.loads(json.dumps(gpu.device_fingerprint()))
    binding = digest(identity)
    intent = run / "binding.json"
    receipt = run / "receipt.json"
    output = run / "video.mp4"
    if receipt.is_file():
        prior = visual.load(receipt)
        if (prior.get("schema") != "clapperboard-upscale/1" or prior.get("input_sha256") != binding
                or method != "lanczos" and not identity.get("device")
                or prior.get("output", {}).get("path") != str(output)
                or not output.is_file() or sha256(output) != prior["output"].get("sha256")):
            raise ValueError("Upscale receipt or artifact differs from the requested inputs; use a new output directory")
        return prior | {"reused": True}
    if intent.is_file():
        if visual.load(intent) != identity:
            raise ValueError("Upscale run is already bound to different inputs")
    else:
        if output.exists():
            raise ValueError("Upscale output already exists without a binding")
        visual.save(intent, identity)
    with TemporaryDirectory(prefix=".upscale-", dir=run) as scratch:
        staged = Path(scratch)
        receipt = _produce_upscale(source, staged, result, width, height, fps, count, seed, timeout,
                                   source_hashes, audio, started, metrics)
        receipt["input_sha256"] = binding
        receipt["identity"] = identity
        receipt["output"]["path"] = str(output)
        (staged / "video.mp4").replace(output)
        visual.save(run / "receipt.json", receipt)
        return receipt


def _produce_upscale(source, run, result, width, height, fps, count, seed, timeout, source_hashes,
                     audio, started, metrics):
    from clapperboard import dependencies

    method = result["id"]
    inputs = run / "input"
    inputs.mkdir()
    if source.is_dir():
        suffix = Path(next(iter(source_hashes))).suffix.lower()
        for i, (name, checksum) in enumerate(source_hashes.items()):
            target = inputs / f"frame-{i:08}{suffix}"
            shutil.copyfile(source / name, target)
            if sha256(target) != checksum:
                raise ValueError("Upscale source frame changed during staging")
        original = inputs / f"frame-%08d{suffix}"
        capture = ["-framerate", fps, "-i", original]
    else:
        original = inputs / "original.mp4"
        shutil.copyfile(source, original)
        if sha256(original) != source_hashes[source.name]:
            raise ValueError("Upscale source video changed during staging")
        capture = ["-i", original]
    _reject_black(original, count, fps, timeout, sequence=source.is_dir())
    if method == "lanczos":
        encode_input = capture
    else:
        models = result["files"]
        if method == REALESRGAN:
            checked_weight(models["upscale"])
        normalized = inputs / "source.mp4"
        _ffmpeg(
            *capture,
            "-map",
            "0:v:0",
            "-an",
            "-c:v",
            "libx264",
            "-crf",
            "0",
            "-pix_fmt",
            "yuv444p",
            normalized,
            timeout=timeout,
        )
        builder = {
            SEEDVR2: seedvr2_video_workflow,
            RELAYVSR: relayvsr_video_workflow,
            REALESRGAN: _realesrgan_workflow,
        }[method]
        graph, node = builder(normalized.name, models, width, height, seed)
        visual.save(run / "workflow.json", graph)
        with visual.comfy_server(
            visual.DEFAULT_PYTHON,
            dependencies.model_search_roots()[0],
            run,
            model_files=models,
            metrics=metrics,
            ram_mib=result["runtime_flags"]["ram_mib"],
        ) as base:
            frames = visual.run_workflow(base, graph, run, count, timeout, output=node)
        numbered = run / "frames"
        numbered.mkdir()
        for i, record in enumerate(frames):
            shutil.copyfile(run / record["path"], numbered / f"{i:08}.png")
        encode_input = ["-framerate", fps, "-i", numbered / "%08d.png"]
    encode_audio = (
        ["-map", "0:a?"]
        if method == "lanczos" and source.is_file()
        else (["-i", original, "-map", "0:v:0", "-map", "1:a?"] if source.is_file() else [])
    )
    output = run / "video.mp4"
    _ffmpeg(
        *encode_input,
        *encode_audio,
        *(["-map", "0:v:0"] if method == "lanczos" and source.is_file() else []),
        "-vf",
        f"trim=end_frame={count},scale={width}:{height}:flags=lanczos,setpts=N/({fps}*TB)",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-r",
        fps,
        "-c:a",
        "copy",
        "-movflags",
        "+faststart",
        output,
        timeout=timeout,
    )
    probe = _video_probe(output, timeout)
    decoded, flicker = _flicker(output, timeout)
    if decoded != count or (probe["width"], probe["height"], probe["codec_name"], probe["pix_fmt"]) != (
        width,
        height,
        "h264",
        "yuv420p",
    ):
        raise ValueError("Upscale output failed frame count, dimensions or pixel format verification")
    _reject_black(output, count, fps, timeout)
    audio = _verify_audio(audio, output, timeout)
    _, baseline = _flicker(original, timeout, fps=fps if source.is_dir() else None)
    receipt = {
        "schema": "clapperboard-upscale/1",
        "method": method,
        "frames": count,
        "fps": fps,
        "width": width,
        "height": height,
        "decoded": True,
        "audio": audio,
        "mean_adjacent_luma_delta": flicker,
        "source_mean_adjacent_luma_delta": baseline,
        "source_sha256": source_hashes,
        "output": {"path": str(output), "sha256": sha256(output)},
        "resources": result,
        "metrics": {**metrics, "wall_seconds": round(time.monotonic() - started, 3)},
    }
    return receipt


def upscale_batch(source_dir, output_dir, *, merge=False, **options):
    """Resume a sorted batch through individual verified clip receipts."""
    source = Path(source_dir).resolve(strict=True)
    run = Path(output_dir).resolve()
    if not source.is_dir() or source == run or source in run.parents or run in source.parents:
        raise ValueError("Batch requires separate input and output directories")
    clips = sorted(path for path in source.iterdir() if path.is_file() and path.suffix.lower() == ".mp4")
    if not clips:
        raise ValueError("Batch has no MP4 clips")
    run.mkdir(parents=True, exist_ok=True)
    with _locked_run(run):
        manifest = {"clips": [p.name for p in clips], "options": options, "merge": merge}
        binding = run / "binding.json"
        if binding.is_file():
            if visual.load(binding) != manifest:
                raise ValueError("Batch membership or settings changed; use a new output directory")
        else:
            if (run / "video.mp4").exists() or (run / "receipt.json").exists():
                raise ValueError("Batch output already exists without a binding")
            visual.save(binding, manifest)
        rows = [upscale_clip(clip, run / f"clip-{i:04}", **options)
                for i, clip in enumerate(clips, 1)]
        record = {"schema": "clapperboard-upscale/1", "kind": "batch", "binding": manifest,
                  "clips": [{"source": source.name, "input_sha256": row["input_sha256"],
                             "output": row["output"], "frames": row["frames"]}
                            for source, row in zip(clips, rows, strict=True)]}
        receipt = run / "receipt.json"
        if receipt.is_file():
            prior = visual.load(receipt)
            if {k: v for k, v in prior.items() if k != "output"} != record:
                raise ValueError("Batch receipt differs from verified clips")
            if merge:
                output = run / "video.mp4"
                if (prior.get("output", {}).get("path") != str(output)
                        or not output.is_file() or sha256(output) != prior["output"].get("sha256")):
                    raise ValueError("Merged batch artifact changed")
            return prior | {"reused": True}
        if merge:
            record["output"] = _merge_batch(run, rows, options["fps"], options["timeout"])
        visual.save(receipt, record)
        return record


def _merge_batch(run, rows, fps, timeout):
    signatures = []
    for row in rows:
        streams = _streams(row["output"]["path"], timeout)
        signatures.append([{k: track.get(k) for k in ("codec_name", "codec_type", "profile",
                           "width", "height", "pix_fmt", "time_base", "sample_rate", "channels",
                           "channel_layout")} for track in streams])
        if any(abs(float(audio["duration"]) - row["frames"] / fps) > 1 / fps
               or float(audio["start"]) != 0 for audio in row["audio"]):
            raise ValueError("Batch merge requires clip-aligned audio; use edit to reconcile timing")
    if any(signature != signatures[0] for signature in signatures[1:]):
        raise ValueError("Batch merge requires matching stream layouts; use edit for mixed media")
    listing = run / "clips.ffconcat"
    visual.write(listing, ("ffconcat version 1.0\n" + "".join(
        f"file clip-{i:04}/video.mp4\nduration {row['frames'] / fps:.9f}\n"
        for i, row in enumerate(rows, 1))).encode("utf-8"))
    temporary = run / "video.part.mp4"
    output = run / "video.mp4"
    args = ("-f", "concat", "-safe", "1", "-i", listing)
    try:
        # AAC priming packets overlap at concat boundaries. Copy the video and
        # concatenate decoded, duration-trimmed tracks before a single AAC encode.
        audio_args, maps = [], []
        for track in range(len(rows[0]["audio"])):
            trims = [f"[{i}:a:{track}]atrim=duration={row['frames'] / fps:.9f},asetpts=PTS-STARTPTS[a{i}_{track}]"
                     for i, row in enumerate(rows, 1)]
            inputs = "".join(f"[a{i}_{track}]" for i in range(1, len(rows) + 1))
            audio_args.extend([*trims, f"{inputs}concat=n={len(rows)}:v=0:a=1[m{track}]"])
            maps.extend(("-map", f"[m{track}]"))
        if audio_args:
            audio_inputs = [arg for row in rows for arg in ("-i", row["output"]["path"])]
            audio = [*audio_inputs, "-filter_complex", ";".join(audio_args), *maps, "-c:a", "aac", "-b:a", "256k"]
        else:
            audio = []
        _ffmpeg("-copyts", *args, *audio, "-map", "0:v:0", "-c:v", "copy", "-movflags", "+faststart",
                "-y", temporary, timeout=timeout)
        expected_video = _ffmpeg("-copyts", *args, "-map", "0:v:0", "-c:v", "copy", "-bsf:v", "h264_mp4toannexb", "-f", "streamhash",
                                 "-", timeout=timeout)
        actual_video = _ffmpeg("-i", temporary, "-map", "0:v:0", "-c:v", "copy", "-bsf:v", "h264_mp4toannexb", "-f", "streamhash",
                               "-", timeout=timeout)
        if actual_video != expected_video:
            raise ValueError("Merged batch video packets differ from verified clips")
        video = _video_probe(temporary, timeout)
        count = sum(row["frames"] for row in rows)
        if (int(video["nb_read_frames"]) != count or Fraction(video["start_time"]) != 0
                or abs(float(video["duration"]) - count / fps) > 1 / fps):
            raise ValueError("Merged batch frame count differs from verified clips")
        _ffmpeg("-i", temporary, "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-", timeout=timeout)
        actual_audio = _audio_evidence(temporary, timeout)
        if (len(actual_audio) != len(rows[0]["audio"])
                or any(abs(float(row["duration"]) - count / fps) > 1 / fps
                       or float(row["start"]) != 0 for row in actual_audio)):
            raise ValueError("Merged batch audio tracks or duration differ from verified clips")
        if any(sha256(Path(row["output"]["path"])) != row["output"]["sha256"] for row in rows):
            raise ValueError("A batch clip changed during merge")
        temporary.replace(output)
        return {"path": str(output), "sha256": sha256(output), "audio": actual_audio,
                "video_mode": "stream-copy", "audio_mode": "aac-concat" if actual_audio else "none"}
    finally:
        temporary.unlink(missing_ok=True)


def add_command(commands):
    parser = commands.add_parser("upscale", help="Upscale a clip or frame sequence and verify the resulting MP4")
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--method", choices=METHODS, default="auto")
    parser.add_argument("--width", type=int, required=True)
    parser.add_argument("--height", type=int, required=True)
    parser.add_argument("--fps", type=int, default=24)
    parser.add_argument("--seed", type=int, default=1701)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--allow-large", action="store_true")
    parser.add_argument("--require-audio", action="store_true", help="Reject inputs without a decodable audio track")
    parser.add_argument("--batch", action="store_true", help="Process an MP4 directory in filename order")
    parser.add_argument("--merge", action="store_true", help="Merge a verified batch into one MP4, copying the video")
