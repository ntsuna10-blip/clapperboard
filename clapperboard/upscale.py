"""Opt-in, frame-independent upscaling for image-first delivery."""
import json
from pathlib import Path
import shutil
import subprocess
import time

from clapperboard import visual
from clapperboard.produce import FFMPEG, FFPROBE, sha256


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


def _video_probe(path, timeout):
    result = subprocess.run(
        [str(FFPROBE), "-v", "error", "-count_frames", "-show_streams", "-of", "json", str(path)],
        capture_output=True,
        check=True,
        timeout=timeout,
    )
    return next(row for row in json.loads(result.stdout)["streams"] if row["codec_type"] == "video")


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
    source_dir_or_mp4, output_dir, *, method="auto", width, height, fps=24, seed=1701, timeout=1800, allow_large=False
):
    from clapperboard import dependencies

    started = time.monotonic()
    metrics = {}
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
    run.mkdir(parents=True)
    inputs = run / "input"
    inputs.mkdir()
    if source.is_dir():
        frames = sorted(
            path for path in source.iterdir() if path.is_file() and path.suffix.lower() in (".png", ".jpg", ".jpeg")
        )
        if not frames or len({p.suffix.lower() for p in frames}) != 1:
            raise ValueError("Use a non-empty frame directory with one image extension")
        suffix = frames[0].suffix.lower()
        for i, path in enumerate(frames):
            shutil.copyfile(path, inputs / f"frame-{i:08}{suffix}")
        count = len(frames)
        original = inputs / f"frame-%08d{suffix}"
        capture = ["-framerate", fps, "-i", original]
        source_hashes = {path.name: sha256(path) for path in frames}
    else:
        count = int(_video_probe(source, timeout)["nb_read_frames"])
        capture = ["-i", source]
        source_hashes = {source.name: sha256(source)}
    if count < 1:
        raise ValueError("No complete input frames")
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
        else (["-i", source, "-map", "0:v:0", "-map", "1:a?"] if source.is_file() else [])
    )
    output = run / "video.mp4"
    _ffmpeg(
        *encode_input,
        *encode_audio,
        *(["-map", "0:v:0"] if method == "lanczos" and source.is_file() else []),
        "-vf",
        f"scale={width}:{height}:flags=lanczos,setpts=N/({fps}*TB)",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-r",
        fps,
        "-frames:v",
        count,
        "-t",
        f"{count/fps:.9f}",
        "-c:a",
        "aac",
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
    _, baseline = _flicker(original if source.is_dir() else source, timeout, fps=fps if source.is_dir() else None)
    receipt = {
        "schema": "clapperboard-upscale/1",
        "method": method,
        "frames": count,
        "fps": fps,
        "width": width,
        "height": height,
        "decoded": True,
        "mean_adjacent_luma_delta": flicker,
        "source_mean_adjacent_luma_delta": baseline,
        "source_sha256": source_hashes,
        "output": {"path": str(output), "sha256": sha256(output)},
        "resources": result,
        "metrics": {**metrics, "wall_seconds": round(time.monotonic() - started, 3)},
    }
    visual.save(run / "receipt.json", receipt)
    return receipt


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
