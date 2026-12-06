"""Native offline ComfyUI workflows for shot images and motion."""
from __future__ import annotations

import argparse
import json
from argparse import Namespace
from pathlib import Path
import secrets
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time

from clapperboard import (
    art_direction, cloud_visual, dependencies, external_budget, motion_controls, object_continuity, scene_builder,
    scene_state, upscale, visual, work,
)
from clapperboard.produce import FFMPEG, ProduceError, _lock_guard, sha256
from clapperboard.tool_paths import models_root
from clapperboard.visual import add_node, loaders


KLEIN = {
    "unet": "diffusion_models/flux-2-klein-4b-fp8.safetensors",
    "clip": "text_encoders/qwen_3_4b.safetensors",
    "vae": "vae/flux2-vae.safetensors",
}


def klein_workflow(images, prompt, width, height, seed, *, crops=None):
    # Comfy-Org/workflow_templates: image_flux2_klein_image_edit_4b_distilled.json
    graph = {}
    model, clip, vae = loaders(graph, KLEIN, "flux2")
    positive = add_node(graph, "CLIPTextEncode", clip=clip, text=prompt)
    negative = add_node(graph, "ConditioningZeroOut", conditioning=positive)
    for index, image in enumerate(images):
        pixels = add_node(graph, "LoadImage", image=image)
        if crops and crops[index]:
            pixels = add_node(graph, "ImageCropV2", image=pixels, crop_region=crops[index])
        pixels = add_node(graph, "ImageScaleToTotalPixels", image=pixels, upscale_method="lanczos",
                          megapixels=max(0.01, min(1.0, width * height / 1_048_576)), resolution_steps=16)
        latent = add_node(graph, "VAEEncode", pixels=pixels, vae=vae)
        positive = add_node(graph, "ReferenceLatent", conditioning=positive, latent=latent)
    latent = add_node(graph, "EmptyFlux2LatentImage", width=width, height=height, batch_size=1)
    sigmas = add_node(graph, "Flux2Scheduler", width=width, height=height, steps=4)
    sampler = add_node(graph, "KSamplerSelect", sampler_name="euler")
    noise = add_node(graph, "RandomNoise", noise_seed=seed)
    guider = add_node(graph, "CFGGuider", model=model, positive=positive, negative=negative, cfg=1.0)
    sample = add_node(graph, "SamplerCustomAdvanced", noise=noise, guider=guider, sampler=sampler,
                      sigmas=sigmas, latent_image=latent)
    image = add_node(graph, "VAEDecode", samples=sample, vae=vae)
    output = add_node(graph, "SaveImage", images=image, filename_prefix="shot")
    return graph, output[0]


def _sample(graph, model, positive, negative, latent, seed, *, steps=8, cfg=1.0):
    return add_node(
        graph,
        "KSampler",
        model=model,
        positive=positive,
        negative=negative,
        latent_image=latent,
        seed=seed,
        steps=steps,
        cfg=cfg,
        sampler_name="euler",
        scheduler="simple",
        denoise=1.0,
    )


def _image_references(graph, images, key, *, crops=None):
    refs = {}
    for index, path in enumerate(images):
        pixels = add_node(graph, "LoadImage", image=path)
        if crops and crops[index]:
            pixels = add_node(graph, "ImageCropV2", image=pixels, crop_region=crops[index])
        refs[key(index)] = pixels
    return refs


def _save_image(graph, latent, vae, prefix):
    pixels = add_node(graph, "VAEDecode", samples=latent, vae=vae)
    output = add_node(graph, "SaveImage", images=pixels, filename_prefix=prefix)
    return graph, output[0]


def flux3_klein_workflow(images, prompt, width, height, seed, *, models, crops=None):
    graph = {}
    model, clip, vae = loaders(graph, models, "flux3")
    pos = add_node(graph, "CLIPTextEncode", clip=clip, text=prompt)
    neg = add_node(graph, "ConditioningZeroOut", conditioning=pos)
    if images:
        refs = _image_references(graph, images, lambda n: f"images.image{n}", crops=crops)
        pos = add_node(
            graph, "ReferenceMultiLatent", positive=pos, negative=neg, vae=vae, resolution="keep resolution", **refs
        )
        neg = [pos[0], 1]
    latent = add_node(graph, "EmptyFlux2LatentImage", width=width, height=height, batch_size=1)
    return _save_image(graph, _sample(graph, model, pos, neg, latent, seed), vae, "flux3-shot")


def qwen_image_21_workflow(images, prompt, width, height, seed, *, models, crops=None, negative_prompt=""):
    if len(images) > 16:
        raise ValueError("Qwen Image 2.1 accepts at most 16 reference images")
    graph = {}
    model, clip, vae = loaders(graph, models, "qwen_image")
    refs = _image_references(graph, images, lambda n: f"images.image_{n + 1}", crops=crops)
    pos = add_node(
        graph,
        "TextEncodeQwenImage21",
        clip=clip,
        prompt=prompt,
        negative_prompt=negative_prompt,
        vae=vae,
        resolution=1024,
        **refs,
    )
    latent = add_node(graph, "EmptySD3LatentImage", width=width, height=height, batch_size=1)
    return _save_image(graph, _sample(graph, model, pos, [pos[0], 1], latent, seed), vae, "qwen-shot")


def wan_vace_patch_workflow(video, masks, prompt, width, height, frames, seed, *, models, steps=20, reference=None):
    graph = {}
    model, clip, vae = loaders(graph, models, "wan")
    pixels = upscale._video_pixels(graph, video)
    mask_pixels = upscale._video_pixels(graph, masks)
    mask = add_node(graph, "ImageToMask", image=mask_pixels, channel="red")
    pos = add_node(graph, "CLIPTextEncode", clip=clip, text=prompt)
    neg = add_node(graph, "ConditioningZeroOut", conditioning=pos)
    identity = {"reference_image": add_node(graph, "LoadImage", image=reference)} if reference else {}
    condition = add_node(
        graph,
        "WanVaceToVideo",
        positive=pos,
        negative=neg,
        vae=vae,
        width=width,
        height=height,
        length=aligned_frames(frames),
        batch_size=1,
        strength=1.0,
        control_video=pixels,
        control_masks=mask,
        **identity,
    )
    out = _sample(graph, model, condition, [condition[0], 1], [condition[0], 2], seed, steps=steps)
    trimmed = add_node(graph, "TrimVideoLatent", samples=out, trim_amount=[condition[0], 3])
    image = add_node(graph, "VAEDecode", samples=trimmed, vae=vae)
    capped = add_node(graph, "ImageFromBatch", image=image, batch_index=0, length=frames)
    node = add_node(graph, "SaveImage", images=capped, filename_prefix="vace-patch")
    return graph, node[0]


def ltx25_flf_av_workflow(images, prompt, width, height, frames, fps, seed, *, models, vae_mode):
    if len(images) != 2 or frames < 9 or (frames - 1) % 8 or vae_mode not in ("conv", "tiled_diffusion"):
        raise ValueError("LTX FLF needs two anchors, 8n+1 frames and an explicit VAE mode")
    graph = {}
    model, clip, vae = loaders(graph, {**models, "vae": models["video_vae"]}, "ltxv")
    audio_vae = add_node(graph, "VAELoader", vae_name=Path(models["audio_vae"]).name)
    pos = add_node(graph, "CLIPTextEncode", clip=clip, text=prompt)
    neg = add_node(graph, "ConditioningZeroOut", conditioning=pos)
    latent = add_node(graph, "EmptyLTXVLatentVideo", width=width, height=height, length=frames, batch_size=1)
    for frame, path in zip((0, -1), images):
        image = add_node(graph, "LoadImage", image=path)
        image = add_node(graph, "LTXVPreprocess", image=image, img_compression=35)
        pos = add_node(
            graph,
            "LTXVAddGuide",
            positive=pos,
            negative=neg,
            vae=vae,
            latent=latent,
            image=image,
            frame_idx=frame,
            strength=0.7,
        )
        neg, latent = [pos[0], 1], [pos[0], 2]
    audio = add_node(
        graph, "LTXVEmptyLatentAudio", frames_number=frames, frame_rate=float(fps), batch_size=1, audio_vae=audio_vae
    )
    combined = add_node(graph, "LTXVConcatAVLatent", video_latent=latent, audio_latent=audio)
    cond = add_node(graph, "LTXVConditioning", positive=pos, negative=neg, frame_rate=float(fps))
    noise = add_node(graph, "RandomNoise", noise_seed=seed)
    sigmas = add_node(
        graph, "ManualSigmas", sigmas="1.0, 0.99375, 0.9875, 0.98125, 0.975, 0.909375, 0.725, 0.421875, 0.0"
    )
    sampler = add_node(graph, "SamplerEulerAncestral", eta=1.0, s_noise=1.0)
    guide = add_node(
        graph, "LTXVDualCFGGuider", model=model, positive=cond, negative=[cond[0], 1], video_cfg=3.0, audio_cfg=7.0
    )
    sampled = add_node(
        graph, "SamplerCustomAdvanced", noise=noise, guider=guide, sampler=sampler, sigmas=sigmas, latent_image=combined
    )
    separate = add_node(graph, "LTXVSeparateAVLatent", av_latent=sampled)
    crop = add_node(graph, "LTXVCropGuides", positive=cond, negative=[cond[0], 1], latent=separate)
    tiled = (
        dict(tile_size=512, overlap=64, temporal_size=64, temporal_overlap=16) if vae_mode == "tiled_diffusion" else {}
    )
    pixels = add_node(graph, "VAEDecodeTiled" if tiled else "VAEDecode", samples=[crop[0], 2], vae=vae, **tiled)
    audio = add_node(graph, "LTXVAudioVAEDecode", samples=[separate[0], 1], audio_vae=audio_vae)
    video = add_node(graph, "CreateVideo", images=pixels, audio=audio, fps=float(fps))
    output = add_node(
        graph, "SaveVideo", video=video, filename_prefix="ltx-flf", format="mp4", **{"format.codec": "h264"}
    )
    return graph, output[0]


def aligned_frames(frames):
    return ((frames - 1 + 3) // 4) * 4 + 1


def execute(
    args,
    run,
    models,
    references,
    graph_builder,
    params,
    *,
    count=1,
    custom_node=None,
    spec=None,
    resources=None,
    kind="image",
    child_env=None,
    require_pins=False,
):
    python = args.python or visual.DEFAULT_PYTHON
    cloud = external_budget.visual_backend(spec or {}) == "comfy-cloud"
    if cloud and custom_node is not None:
        raise ValueError("This workflow requires local ComfyUI custom nodes")
    if not cloud and (not python.is_file() or not (visual.RUNTIME / "main.py").is_file()):
        raise ValueError("Local ComfyUI or its Python runtime is missing")
    if args.timeout < 1 or not 0 <= params["seed"] < 2**64:
        raise ValueError("A positive timeout and uint64 seed are required")
    if not cloud and resources is None:
        existing = (
            (KLEIN, "image_edit", "flux2-klein-4b"),
            (WAN, "video_i2v", "wan2.2-5b"),
            (WAN_FLF, "video_flf", "wan2.2-14b-flf"),
        )
        for defaults, capability, candidate in existing:
            if all(models.get(name) == value for name, value in defaults.items()):
                resources = dependencies.require(
                    capability,
                    preferred=candidate,
                    allow_large=getattr(args, "allow_large", False),
                    _roots=dependencies.execution_roots(args.model_root, runtime=visual.RUNTIME),
                )
                models = {**models, **resources["files"]}
                break
    roots = [] if cloud else dependencies.execution_roots(args.model_root, runtime=visual.RUNTIME)
    paths = {}
    model_hashes = {}
    model_artifacts = {}
    if not cloud:
        for key, value in models.items():
            raw = Path(value)
            path = (
                dependencies.safe_model_path(raw)
                if raw.is_absolute()
                else dependencies._model_file({"path": value}, roots, source_check=False)[0]
            )
            if path is None:
                raise ValueError(f"Missing local model: {value}")
            if key == "upscale":
                upscale.checked_weight(path)
            elif not require_pins or path.suffix.lower() == ".safetensors":
                visual.check_model_source(path)
            paths[key] = path
            model_hashes[key] = sha256(path)
            artifact = (resources or {}).get("model_artifacts", {}).get(key, {})
            if require_pins and artifact.get("expected_sha256") != model_hashes[key]:
                raise ValueError(f"Model SHA-256 does not match the pinned artifact: {path}")
            if artifact:
                model_artifacts[key] = {**artifact, "sha256": model_hashes[key]}
                if expected := artifact.get("expected_sha256"):
                    model_artifacts[key]["upstream_match"] = model_hashes[key] == expected
    ram_mib = None
    if not cloud:
        total = sum(path.stat().st_size for path in set(paths.values()))
        if total > dependencies.REGULAR_WEIGHTS:
            if not getattr(args, "allow_large", False):
                raise ValueError("Combined graph weights exceed 64 GB; use --allow-large")
            ram_mib = dependencies.LARGE_RAM_MIB
        if resources:
            ram_mib = ram_mib or resources["runtime_flags"]["ram_mib"]
    if cloud:
        cloud_visual.require_work_sources(spec, references)
    run.mkdir(parents=True, exist_ok=cloud)
    (run / "input").mkdir(exist_ok=cloud)
    inputs = []
    for index, reference in enumerate(references):
        source = Path(reference["path"])
        name = f"reference-{index:02d}{source.suffix.lower()}"
        target = run / "input" / name
        if not target.exists():
            shutil.copyfile(source, target)
        elif sha256(source) != reference["sha256"]:
            raise ValueError(f"Reference changed: {source}")
        if sha256(target) != reference["sha256"]:
            raise ValueError(f"Reference changed: {source}")
        inputs.append(name)
    graph, output = graph_builder(inputs)
    path = run / "workflow.json"
    if cloud:
        cloud_visual.save_workflow(path, graph)
        started = time.monotonic()
        result = cloud_visual.execute(
            spec,
            run,
            graph,
            output,
            count,
            inputs=cloud_visual.input_bindings(graph, run),
            models=models,
            timeout=args.timeout,
        )
        return {
            "schema": 1,
            "engine": "comfy-cloud",
            "purpose": visual.FORMAL_VISUAL,
            "models": result["cloud"]["models"],
            "model_sha256": {},
            "references": references,
            "params": params,
            "workflow_sha256": sha256(path),
            **result,
            "metrics": {
                "elapsed_seconds": round(time.monotonic() - started, 2),
                "peak_gpu_used_mib": None,
                "gpu_baseline_mib": None,
            },
            "decision": {"state": "PENDING", "locks": {}},
        }
    visual.save(path, graph)
    started = time.monotonic()
    metrics = {}
    try:
        with visual.comfy_server(
            python.resolve(),
            args.model_root.resolve(),
            run,
            model_files=paths,
            custom_node=custom_node,
            metrics=metrics,
            ram_mib=ram_mib,
            **({"child_env": child_env} if child_env else {}),
        ) as base:
            outputs = visual.run_workflow(base, graph, run, count, args.timeout, output=output, kind=kind)
    finally:
        metrics.update(
            elapsed_seconds=round(time.monotonic() - started, 2),
            peak_gpu_used_mib=metrics.get("peak_vram_mib"),
            gpu_baseline_mib=metrics.get("initial_vram_mib"),
        )
        visual.save(run / "metrics.json", metrics)
    return {
        "schema": 1,
        "engine": "comfyui",
        "purpose": visual.FORMAL_VISUAL,
        "models": {key: str(path) for key, path in paths.items()},
        "model_sha256": model_hashes,
        "model_artifacts": model_artifacts,
        "references": references,
        "params": params,
        "workflow_sha256": sha256(path),
        "metrics": metrics,
        "outputs": outputs,
        "decision": {"state": "PENDING", "locks": {}},
    } | ({"resources": resources} if resources else {})


def generation_options(parser):
    parser.add_argument("--python", type=Path)
    parser.add_argument("--model-root", type=Path, default=models_root())
    parser.add_argument("--seed", type=int)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--allow-large", action="store_true")


def add_image_command(commands):
    image = commands.add_parser(
        "shot-image", help="以已採納的錨點與構圖控制幀生成單鏡候選",
        epilog=(
            "可先用 visual character-review STILL_RUN 比對人物。用 visual decide STILL_RUN adopt 採納候選，"
            "再將 receipt.json 傳給 shot-video。製作首尾或中間影格時沿用同一組錨點與種子。"
        ),
    )
    image.add_argument("work", help="作品識別名稱")
    image.add_argument("--shot", required=True, help="鏡頭 ID")
    image.add_argument("--control", type=Path, required=True, help="構圖控制幀路徑")
    image.add_argument("--brief", type=Path, required=True, help="出圖 brief JSON")
    image.add_argument("--run", type=Path, required=True, help="候選圖與收據輸出目錄")
    image.add_argument("--test-anchor", type=Path, help="使用 TEST_ONLY 人物錨點，生成結果與正式採納隔離")
    image.add_argument("--provider", choices=("auto", "klein", "flux3", "qwen21", "krea2edit"),
                       help="覆寫 production.shot_image_provider（預設 Klein）。"
                            "Krea2Edit V2 僅限非商用 TEST_ONLY，須提供 --test-anchor")
    image.add_argument("--noncommercial", action="store_true",
                       help="Accept the Qwen Research License for noncommercial use")
    generation_options(image)


def generation_size(locked, multiple):
    width, height = locked["width"], locked["height"]
    if not 32 <= min(width, height) or max(width, height) > 2048:
        raise ValueError("Locked canvas must be within 32?2048 pixels per side")
    return tuple((value + multiple - 1) // multiple * multiple for value in (width, height))


def require_picture_spec(work_id, spec, *, preview=False):
    """D1 completeness and D2 theater clearance for diffusion that follows an adopted preview."""
    direction = art_direction.active(spec)
    if not art_direction.element_specs(direction):
        return
    art_direction.require_generation_spec(spec)
    if preview:
        return
    from clapperboard import plan_fit

    plan_fit.theater_clearance(work_id, spec)


def generate_shot_image(args):
    from clapperboard import theater_semantics

    spec = work.manifest(args.work)
    cloud = external_budget.visual_backend(spec) == "comfy-cloud"
    direction = art_direction.active(spec)
    require_picture_spec(args.work, spec, preview=getattr(args, "_theater_preview", False))
    test_anchor = getattr(args, "test_anchor", None)
    provider = getattr(args, "provider", None) or spec["production"].get("shot_image_provider", "klein")
    if provider not in ("auto", "klein", "flux3", "qwen21", "krea2edit"):
        raise ValueError(f"Unsupported shot image provider: {provider}")
    if provider == "krea2edit" and not test_anchor:
        raise ValueError("Krea2Edit Identity V2 is restricted to noncommercial TEST_ONLY use; provide --test-anchor")
    if provider == "krea2edit" and cloud:
        raise ValueError("Krea2Edit requires a local custom node; select local ComfyUI")
    if cloud and provider not in ("auto", "klein"):
        raise ValueError("The selected provider requires the local ComfyUI node catalog")
    if cloud and provider == "auto":
        provider = "klein"
    theater_semantics.generation_props(args.work, args.shot, spec=spec, unscoped=True)
    authority = object_continuity.current_plan(work.manifest_path(args.work).parent.resolve(), spec)
    shot = next((row for row in authority.get("shots", ()) if row["id"] == args.shot), {})
    if scene_state.persistent_ids(authority) or scene_state.requires_scoped_generation(shot):
        raise ValueError(f"{args.shot}: protected objects require the deterministic Blender shot")
    if test_anchor:
        anchors = [visual.adopted_reference(test_anchor, test_only=True) | {"kind": "character", "name": "character identity, wardrobe and hairstyle"}]
    else:
        anchors = art_direction.anchor_references(direction, work.manifest_path(args.work).parent)
    if not anchors:
        raise ValueError("The work needs at least one adopted formal anchor")
    control = args.control.resolve()
    references = [{"role": "composition and lighting", "path": str(control), "sha256": sha256(control),
                   "purpose": visual.CONTROL_VISUAL}]
    for anchor in anchors:
        for output in anchor["outputs"]:
            references.append(output | {"role": anchor.get("name", anchor["kind"]), "kind": anchor["kind"],
                                        "purpose": visual.FORMAL_VISUAL, "receipt": anchor["path"],
                                        "receipt_sha256": anchor["sha256"]} |
                              ({"crop": anchor["crop"]} if "crop" in anchor else {}))
    raw = args.brief.read_bytes()
    brief = json.loads(raw.decode("utf-8-sig"))
    shot = brief["shot"]
    if shot["id"] != args.shot:
        raise ValueError("Shot brief must match --shot")
    description = brief.get("positive") or shot["description"]
    prompt = "Use image 1 as the composition to edit. Keep its subject count, position, apparent size, "
    prompt += "camera geometry and lighting. Use the other references only for the named details. " + " ".join(
        f"Preserve the {ref['role']} from image {index}." for index, ref in enumerate(references[1:], 2)
    ) + f" Render as a cinematic photograph with realistic materials. {description}"
    profile = resolution_profile(spec["locked"])
    width, height = profile["still"]
    seed = args.seed if args.seed is not None else (cloud_visual.seed_for(args.run) if cloud else secrets.randbits(64))
    params = {"width": width, "height": height, "seed": seed, "locked_output": list(profile["output"])}
    if provider == "krea2edit":
        from clapperboard import krea_edit

        result = execute(args, args.run.resolve(), krea_edit.installed_models(args.model_root), references,
                         lambda images: krea_edit.identity_workflow(images, prompt, width, height, seed),
                         params | {"steps": 8}, custom_node=krea_edit.checked_node())
        result.update(model="krea2-identity-edit-v2", license=krea_edit.LICENSE)
    elif provider in ("auto", "flux3", "qwen21"):
        candidates = {"flux3": "flux3-klein-distilled", "qwen21": "qwen-image-2.1-turbo", "klein": "flux2-klein-4b"}
        resources = dependencies.require(
            "image_edit",
            preferred=candidates.get(provider),
            _compatible=tuple(candidates.values()),
            accept_license=getattr(args, "noncommercial", False),
            allow_large=getattr(args, "allow_large", False),
            _roots=dependencies.execution_roots(args.model_root, runtime=visual.RUNTIME),
        )
        models = resources["files"]
        builder = {"flux3-klein-distilled": flux3_klein_workflow, "qwen-image-2.1-turbo": qwen_image_21_workflow}.get(
            resources["id"])
        crops = [item.get("crop") for item in references]

        def graph(images):
            return (
                builder(images, prompt, width, height, seed, models=models, crops=crops)
                if builder
                else klein_workflow(images, prompt, width, height, seed, crops=crops)
            )

        result = execute(args, args.run.resolve(), models, references, graph, params, resources=resources)
        result["model"] = resources["id"]
        if resources["id"] == "qwen-image-2.1-turbo":
            result["license"] = resources["license"] | {"use": "noncommercial"}
    else:
        result = execute(args, args.run.resolve(), KLEIN, references,
                         lambda images: klein_workflow(images, prompt, width, height, seed,
                                                       crops=[item.get("crop") for item in references]),
                         params | {"steps": 4}, **({"spec": spec} if cloud else {}))
        result["model"] = "flux2-klein-4b"
    result.update(work=args.work, shot=args.shot, prompt=prompt,
                  brief_sha256=visual.digest(raw), art_direction_sha256=art_direction.version_hash(direction))
    if test_anchor:
        result["usage"] = "TEST_ONLY"
    if characters := [ref for ref in references if ref.get("kind") == "character"]:
        result["character_consistency"] = [{"status": "UNREVIEWED", "gate": False, "anchor": ref["role"],
                                            "anchor_sha256": ref["sha256"], "reason": "Local vision review has not run"}
                                           for ref in characters]
    visual.save(visual.receipt_path(args.run), result)
    return result


WAN = {
    "unet": "diffusion_models/wan2.2_ti2v_5B_fp16.safetensors",
    "clip": "text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
    "vae": "vae/wan2.2_vae.safetensors",
}
WAN_FLF = {
    "unet": "diffusion_models/wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors",
    "low": "diffusion_models/wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors",
    "clip": WAN["clip"],
    "vae": "vae/wan_2.1_vae.safetensors",
}
MOTION_RENDERER = "comfyui-image-first"
MAX_WAN_FRAMES = 121


def wan_workflow(image, prompt, width, height, frames, seed, *, steps=20, output_size=None,
                 output_scale="lanczos"):
    # Native Wan2.2 TI2V-5B I2V path with exact-length PNG output for the take.
    if not 1 <= frames <= MAX_WAN_FRAMES:
        raise ValueError(f"Wan single-shot limit is {MAX_WAN_FRAMES} frames; locked timing was not changed")
    aligned = ((frames + 2) // 4) * 4 + 1
    graph = {}
    model, clip, vae = loaders(graph, WAN, "wan")
    model = add_node(graph, "ModelSamplingSD3", model=model, shift=8.0)
    positive = add_node(graph, "CLIPTextEncode", clip=clip, text=prompt)
    negative = add_node(graph, "CLIPTextEncode", clip=clip,
                        text="flicker, warping, deformation, duplicate subjects, sudden framing changes")
    start = add_node(graph, "LoadImage", image=image)
    latent = add_node(graph, "Wan22ImageToVideoLatent", vae=vae, width=width, height=height,
                      length=aligned, batch_size=1, start_image=start)
    samples = add_node(graph, "KSampler", model=model, positive=positive, negative=negative,
                       latent_image=latent, seed=seed, steps=steps, cfg=5.0, sampler_name="uni_pc",
                       scheduler="simple", denoise=1.0)
    pixels = add_node(graph, "VAEDecode", samples=samples, vae=vae)
    if aligned != frames:
        pixels = add_node(graph, "ImageFromBatch", image=pixels, batch_index=0, length=frames)
    pixels = upscale.output_pixels(graph, pixels, (width, height), output_size, output_scale, seed=seed)
    output = add_node(graph, "SaveImage", images=pixels, filename_prefix="frame")
    return graph, output[0]


def wan_flf_workflow(images, prompt, width, height, frames, seed, *, steps=20, output_size=None,
                     movement=None, output_scale="lanczos"):
    # Comfy-Org video_wan2_2_14B_flf2v.json, standard branch without acceleration LoRAs.
    if len(images) != 2 or not 2 <= frames <= MAX_WAN_FRAMES or not 2 <= steps <= 64:
        raise ValueError("Wan FLF2V requires two images, 2-121 frames and 2-64 steps")
    aligned = ((frames + 2) // 4) * 4 + 1
    graph = {}
    high, clip, vae = loaders(graph, WAN_FLF, "wan")
    low = add_node(graph, "UNETLoader", unet_name=Path(WAN_FLF["low"]).name, weight_dtype="default")
    high = add_node(graph, "ModelSamplingSD3", model=high, shift=8.0)
    low = add_node(graph, "ModelSamplingSD3", model=low, shift=8.0)
    positive = add_node(graph, "CLIPTextEncode", clip=clip, text=prompt)
    unwanted = "cuts, warping, flicker, subject shape changes, abrupt vertical motion, unplanned zoom, subject cropped by frame"
    if movement == "static":
        unwanted += ", camera drift, camera shake"
    elif movement:
        unwanted += ", static camera, locked tripod"
    negative = add_node(graph, "CLIPTextEncode", clip=clip, text=unwanted)
    start, end = (add_node(graph, "LoadImage", image=image) for image in images)
    latent = add_node(graph, "WanFirstLastFrameToVideo", positive=positive, negative=negative,
                      vae=vae, width=width, height=height, length=aligned, batch_size=1,
                      start_image=start, end_image=end)
    shared = dict(positive=latent, negative=[latent[0], 1], steps=steps, cfg=4.0,
                  sampler_name="euler", scheduler="simple")
    sample = add_node(graph, "KSamplerAdvanced", model=high, add_noise="enable", noise_seed=seed,
                      latent_image=[latent[0], 2], start_at_step=0, end_at_step=steps // 2,
                      return_with_leftover_noise="enable", **shared)
    sample = add_node(graph, "KSamplerAdvanced", model=low, add_noise="disable", noise_seed=0,
                      latent_image=sample, start_at_step=steps // 2, end_at_step=steps,
                      return_with_leftover_noise="disable", **shared)
    pixels = add_node(graph, "VAEDecode", samples=sample, vae=vae)
    if aligned != frames:
        # Distribute omitted alignment frames while preserving both conditioned endpoints.
        pieces = [add_node(graph, "ImageFromBatch", image=pixels, batch_index=first, length=last - first + 1)
                  for first, last in retained_ranges(aligned, frames)]
        pixels = pieces[0]
        for piece in pieces[1:]:
            pixels = add_node(graph, "ImageBatch", image1=pixels, image2=piece)
    pixels = upscale.output_pixels(graph, pixels, (width, height), output_size, output_scale, seed=seed)
    return graph, add_node(graph, "SaveImage", images=pixels, filename_prefix="frame")[0]


def retained_ranges(aligned, frames):
    ranges = []
    for index in range(frames):
        frame = round(index * (aligned - 1) / (frames - 1))
        if ranges and frame == ranges[-1][1] + 1:
            ranges[-1] = ranges[-1][0], frame
        else:
            ranges.append((frame, frame))
    return ranges


def motion_segments(frames, midpoint, limit=MAX_WAN_FRAMES):
    if not 2 <= limit <= MAX_WAN_FRAMES:
        raise ValueError("Invalid Wan segment frame limit")
    if midpoint and frames < 3:
        raise ValueError("A middle keyframe requires at least three shot frames")
    if frames == 1:
        return [(0, 0)]
    marks = [0, (frames - 1) // 2, frames - 1] if midpoint else [0, frames - 1]
    return [(start, min(end, start + limit - 1)) for first, end in zip(marks, marks[1:])
            for start in range(first, end, limit - 1)]


def wan_sample_size(locked):
    width, height = generation_size(locked, 32)
    # On the validation GPU, a 320x192 latent produced severe color corruption after the first
    # frame. Use a larger sampling canvas while keeping export size and timeline unchanged.
    scale = min(2048 / max(width, height), max(1.0, 384 / min(width, height)))
    return tuple(round(value * scale / 32) * 32 for value in (width, height))


def resolution_profile(locked):
    output = locked["width"], locked["height"]
    if output in {(1280, 720), (1920, 1080)}:
        # These canvases use the 32-frame HD validation envelope. Longer shots use the
        # existing overlap/continuation path. Only the delivery canvas is enlarged.
        return {"output": output, "still": (1280, 720), "flf2v": (1280, 720),
                "i2v": (1280, 704), "segment_limit": 32, "scale": "lanczos"}
    if output[0] > 1280 or output[1] > 720:
        raise ValueError(f"No verified image-first path for locked {output[0]}x{output[1]}; "
                         "HD delivery profiles are 1280x720 and 1920x1080")
    sample = wan_sample_size(locked)
    return {"output": output, "still": generation_size(locked, 16), "flf2v": sample,
            "i2v": sample, "segment_limit": MAX_WAN_FRAMES, "scale": "lanczos"}


def add_video_command(commands):
    video = commands.add_parser(
        "shot-video", help="以已採納圖像生成符合鎖定時間線的單鏡 take",
        description="每鏡使用新 take。生成後用 shot-review 採納，再透過 assemble --shot-take SHOT=TAKE 組片。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "修訂單一段時，沿用原設定並搭配 --revise-from 和 --redo-segment。\n"
            "收據保留其他分段並記錄受影響的接縫。小尺寸會以較大畫布取樣後縮至交付尺寸。\n"
            "交付放大預設 Lanczos。作品 work.json 的 production.delivery_upscale 可選 realesrgan-x2。\n"
            "用 Blender 產出首尾或中間控制圖（輸出目錄須全新）\n"
            "  python -m clapperboard.motion_controls SCENE.blend PLAN.json SHOT CONTROL_DIR WIDTH HEIGHT endpoints\n"
            "輸出中間幀時把 endpoints 改為 mid。採納各幀後使用對應的 image receipt 選項，\n"
            "可加 --scene-plan 與 --control-receipt 查看運鏡與人物構圖證據。"
        ),
    )
    video.add_argument("work")
    video.add_argument("--shot", required=True)
    video.add_argument("--take", required=True)
    video.add_argument("--image-receipt", required=True, type=Path, help="已採納起始圖的 receipt.json")
    video.add_argument("--prompt", required=True, help="鏡頭動態提示詞")
    video.add_argument("--end-image-receipt", type=Path, help="已採納尾幀收據，啟用 Wan A14B 原生首尾幀條件")
    video.add_argument("--mid-image-receipt", type=Path,
                       help="在採納的中間關鍵幀切分。只給首圖時，5B 以中間圖重新定錨；加尾圖則用 FLF2V 約束端點")
    video.add_argument("--scene-plan", type=Path, help="Add explicit camera movement and subject motion to the prompt")
    video.add_argument("--control-receipt", type=Path, help="Blender control receipt with per-frame subject projection")
    video.add_argument("--motion-roi", action="append", type=motion_roi, default=[],
                       metavar="NAME=X,Y,W,H", help="記錄指定區域的移動證據，可重複使用，僅供審閱參考")
    video.add_argument("--reflection-start-y", type=float, metavar="0–1",
                       help="構圖量測排除該高度以下的倒影，須提供含主體投影的控制收據")
    video.add_argument("--run", required=True, type=Path, help="Fresh inference and receipt directory")
    video.add_argument("--control-take", help="Use the verified Blender take timeline for director-built works")
    video.add_argument("--steps", type=int, default=20)
    video.add_argument("--segment-frames", type=int, default=MAX_WAN_FRAMES,
                       help="Wan 分段上限（預設 %(default)s，720p／1080p 最多 32），維持鎖定時間軸與畫幅")
    video.add_argument("--revise-from", type=Path, help="Previous generation directory; reuse all other segments")
    video.add_argument("--redo-segment", type=int, help="1-based segment to regenerate into a fresh take")
    video.add_argument("--segment-seed", type=int, help="Optional new seed for the regenerated segment")
    video.add_argument("--segment-start-receipt", type=Path, help="以已採納鏡頭圖重新定錨，僅重算指定的 5B 分段")
    generation_options(video)


def motion_configuration(work_id, spec, control_take=None):
    manifest = work.manifest_path(work_id)
    if control_take:
        from clapperboard import shot_review

        source = shot_review.configuration(work.run_dir(work_id, control_take))
        identity = source["plugins"]["renderer"]
        if identity["name"] != work.plugins.STORYBOARD:
            raise ValueError("--control-take must be a verified Blender storyboard take")
        storyboard = identity["storyboard"]
        shots = identity["shots"]
    else:
        path = (manifest.parent / spec["production"].get("storyboard", "storyboard.json")).resolve()
        raw = path.read_bytes()
        storyboard = {"path": str(path), "sha256": visual.digest(raw)}
        shots = json.loads(raw.decode("utf-8-sig"))["shots"]
    locked = spec["locked"]
    offset = 0
    seen = set()
    for shot in shots:
        shot_id, start, end = (shot[key] for key in ("id", "start_frame", "end_frame"))
        if not isinstance(shot_id, str) or not shot_id or shot_id in seen:
            raise ValueError("Timeline needs unique shot IDs")
        seen.add(shot_id)
        if type(start) is not int or type(end) is not int or start < 0 or end < start:
            raise ValueError(f"Invalid locked timing for {shot_id}")
        offset += end - start + 1
    if offset != locked["frames"]:
        raise ValueError("Storyboard frame count differs from the locked timeline")
    authority = object_continuity.current_plan(manifest.parent.resolve(), spec)
    renderer = {"name": MOTION_RENDERER, "shots": [
        shot | ({"object_continuity": contract} if (contract := object_continuity.for_shot(authority, shot["id"])) else {})
        for shot in shots
    ], "storyboard": storyboard}
    if active := scene_state.persistent_ids(authority):
        renderer["protected_world_objects"] = active
    direction = art_direction.active(spec)
    if direction:
        renderer["art_direction_sha256"] = art_direction.version_hash(direction)
    if control_take and "audio_cues" in identity:
        renderer["audio_cues"] = identity["audio_cues"]
    return {"plugins": {"renderer": renderer},
            "settings": {key: locked[key] for key in ("fps", "width", "height", "cover")}}


def publish_motion_take(destination, spec, config, result, generation):
    return publish_motion_batch(destination, spec, config, [(result, generation)], generation / "receipt.json")


def motion_record(config, shot_id):
    motion = config.get("image_first")
    if motion is None:
        return None
    if "shots" in motion:
        return motion["shots"].get(shot_id)
    return motion if motion["shot"] == shot_id else None


def published_integrity(run, config, *, shot_id=None):
    """Verify published frames and receipt pins for a whole take or one selected shot."""
    from clapperboard import integrity

    entries = []
    receipt_hashes = set()
    offset = 0
    for shot in config["plugins"]["renderer"].get("shots", []):
        count = shot["end_frame"] - shot["start_frame"] + 1
        motion = motion_record(config, shot["id"]) if shot_id in (None, shot["id"]) else None
        if motion is not None:
            hashes = motion["frames"]
            if len(hashes) != count:
                raise ValueError(f"Motion frame count differs from the locked shot: {shot['id']}")
            receipt_hashes.add(motion["receipt_sha256"])
            entries.extend({"path": f"renderer-work/frames/{n:04d}.png", "sha256": expected}
                           for n, expected in enumerate(hashes, offset))
        offset += count
    checks = integrity.check_entries(run, entries)
    verified = sum(row["state"] == "COMPLETED" for row in checks)
    for expected in sorted(receipt_hashes):
        checks.append(integrity.verify_file(work.external_path(run, "image-first.receipt.json"), expected))
    return verified, integrity.output_status(checks, len(checks))


def publish_motion_batch(destination, spec, config, renders, receipt):
    if destination.exists():
        raise ValueError("Take already exists; choose a fresh take")
    renderer = config["plugins"]["renderer"]
    protected = renderer.get("protected_world_objects")
    indexed = {result["shot"]: (result, directory) for result, directory in renders}
    if protected and any(result.get("kind") != "scoped-motion" and
                         not (result.get("kind") == "h3-motion" and result.get("protected_run"))
                         for result, _ in indexed.values()):
        raise ValueError("Generated motion cannot publish over a world with protected props without scoped proof")
    checksum = sha256(receipt)
    installed = {}
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".motion-") as directory:
        stage = Path(directory) / "render"
        work.initialize_external(stage, spec, config)
        output = work.renderer_work_dir(stage)
        offset = 0
        for index, shot in enumerate(config["plugins"]["renderer"]["shots"]):
            shot_id = shot["id"]
            count = shot["end_frame"] - shot["start_frame"] + 1
            if shot_id in indexed:
                result, generation = indexed[shot_id]
                frames = result["outputs"]
                if result.get("kind") == "h3-motion" and result.get("protected_run"):
                    from clapperboard import workflow_commands

                    workflow_commands.verify_h3_motion(result["work"], shot_id, visual.load(receipt),
                                                       [frame["sha256"] for frame in frames])
                else:
                    object_continuity.require_generation(renderer, shot_id)
                    if protected or scene_state.requires_scoped_generation(shot):
                        from clapperboard import scoped_visual

                        scoped_visual.verify_motion(result["work"], shot_id, visual.load(receipt),
                                                    [frame["sha256"] for frame in frames])
                if len(frames) != count:
                    raise ValueError("Motion frame count differs from the locked shot")
                installed[shot_id] = {"shot": shot_id, "purpose": visual.FORMAL_VISUAL,
                                      "receipt_sha256": checksum, "frames": [frame["sha256"] for frame in frames]}
                for position, frame in enumerate(frames, offset):
                    target = output / "frames" / f"{position:04d}.png"
                    work.storyboard_renderer.materialize(generation / frame["path"], target, frame["sha256"])
                middle = (count - 1) // 2
                work.storyboard_renderer.materialize(output / "frames" / f"{offset + middle:04d}.png",
                    output / "pilot" / f"shot_{index:04d}.png", frames[middle]["sha256"])
            offset += count
        if installed.keys() != indexed.keys() or not installed:
            raise ValueError("Motion publication requires known shots")
        motion = next(iter(installed.values())) if len(installed) == 1 else {"shots": installed}
        visual.save(stage / "render_config.json", config | {"image_first": motion})
        shutil.copyfile(receipt, stage / "image-first.receipt.json")
        if sha256(stage / "image-first.receipt.json") != checksum:
            raise ValueError("Motion receipt changed before publishing")
        if destination.exists():
            raise ValueError("Take already exists; choose a fresh take")
        stage.rename(destination)
    return work.renderer_work_dir(destination) / "frames"


def motion_roi(value):
    from argparse import ArgumentTypeError

    try:
        name, raw = value.split("=", 1)
        x, y, w, h = map(float, raw.split(","))
        if not name or not (0 <= x < x + w <= 1 and 0 <= y < y + h <= 1):
            raise ValueError
    except ValueError as exc:
        raise ArgumentTypeError("Expected NAME=X,Y,W,H in normalized image coordinates") from exc
    return name, (x, y, w, h)


def scene_motion(path, shot_id, frames, fps):
    raw = path.read_bytes()
    plan = json.loads(raw.decode("utf-8-sig"))
    matches = [shot for shot in plan["shots"] if shot["id"] == shot_id]
    if len(matches) != 1 or matches[0]["end"] - matches[0]["start"] != frames or plan["fps"] != fps:
        raise ValueError("Scene plan shot timing must match the locked shot")
    shot = matches[0]
    movement = shot.get("movement", {})
    motion = next((obj.get("motion", {}) for obj in plan["objects"] if obj["id"] == shot.get("subject_id")), {})
    words = []
    if movement.get("type") == "arc":
        words.append("Make a continuous low-angle camera arc around the subject; nearby foreground moves laterally "
                     "across the frame faster than the subject and background, with visible depth parallax.")
    elif movement.get("type") == "static":
        words.append("The camera is locked on a tripod; maintain the same crop and camera distance.")
    elif movement:
        words.append(f"Follow the endpoint views with a gradual {movement['type']} camera move.")
    if motion.get("kind") == "bob_float":
        seconds = motion["period_frames"] / fps
        words.append(f"The floating subject bobs only {motion['amplitude']:g} m from rest with a {seconds:g} second "
                     "period. Keep its full silhouette within the planned framing throughout.")
    if any(obj["id"] == "water" or obj.get("material_id") == "water" for obj in plan["objects"]):
        words.append("Water ripples travel visibly across the surface and the reflection follows the subject.")
    if plan.get("fog") or plan.get("lighting", {}).get("fog"):
        words.append("Mist drifts visibly across the scene.")
    return " ".join(words), {"path": str(path.resolve()), "sha256": visual.digest(raw),
                             "movement": movement, "subject_motion": motion, "framing": shot.get("framing", {})}


def motion_reference(path, work_id, shot_id, direction_hash):
    reference = visual.adopted_reference(path)
    still = visual.load(path)
    binding = still
    if keyframe := still.get("keyframe"):
        from clapperboard import workflow_commands

        if keyframe != workflow_commands._keyframe_binding(work_id, shot_id):
            raise ValueError("Workflow keyframe does not match the current authored shot")
        binding = keyframe
    if (binding.get("work"), binding.get("shot"), binding.get("art_direction_sha256")) != (
        work_id, shot_id, direction_hash
    ) or sha256(path) != reference["sha256"] or len(reference["outputs"]) != 1:
        raise ValueError("Expected one adopted formal shot image for the current work, shot and art direction")
    return reference["outputs"][0] | {"purpose": visual.FORMAL_VISUAL, "receipt": reference["path"],
                                       "receipt_sha256": reference["sha256"]} | (
        {"character_consistency": still["character_consistency"]} if still.get("character_consistency") else {})


def generate_shot_video(args, *, publish=True):
    from clapperboard import theater_semantics

    spec = work.manifest(args.work)
    theater_semantics.generation_props(args.work, args.shot, spec=spec, unscoped=True)
    # Video already requires an adopted keyframe, which is the shot's T2 preview;
    # only the D1 spec contract needs rechecking here.
    art_direction.require_generation_spec(spec)
    backend = external_budget.visual_backend(spec)
    config = motion_configuration(args.work, spec, args.control_take)
    if config["plugins"]["renderer"].get("protected_world_objects"):
        raise ValueError(f"{args.shot}: unscoped motion cannot replace a world with protected props")
    object_continuity.require_generation(config["plugins"]["renderer"], args.shot)
    from clapperboard import shot_review

    _, shot = shot_review._shot(config, args.shot)
    if scene_state.requires_scoped_generation(shot):
        raise ValueError(f"{args.shot}: unscoped generated motion is outside the director's strategy")
    frames = shot["end_frame"] - shot["start_frame"] + 1
    if not 1 <= args.steps <= 64:
        raise ValueError("Wan sampling steps must be within 1?64")
    target = work.run_dir(args.work, args.take)
    if publish and target.exists():
        raise ValueError("Take already exists; choose a fresh take")
    end_path = getattr(args, "end_image_receipt", None)
    mid_path = getattr(args, "mid_image_receipt", None)
    locked = spec["locked"]
    profile = resolution_profile(locked)
    direction_hash = config["plugins"]["renderer"].get("art_direction_sha256")
    refs = [motion_reference(path, args.work, args.shot, direction_hash)
            for path in (args.image_receipt, mid_path, end_path) if path]
    if end_path:
        if len({ref["sha256"] for ref in refs}) != len(refs) or frames < 2 or args.steps < 2:
            raise ValueError("FLF2V requires distinct endpoint images, at least two frames and two steps")
    plan_path = getattr(args, "scene_plan", None)
    guide, plan = scene_motion(plan_path, args.shot, frames, locked["fps"]) if plan_path else ("", None)
    control_path = getattr(args, "control_receipt", None)
    control_raw = control_path.read_bytes() if control_path else None
    control = json.loads(control_raw) if control_raw is not None else None
    projected = control.get("subject_bounds", []) if control else []
    reflection_start = getattr(args, "reflection_start_y", None)
    if reflection_start is not None and (
            len(projected) != frames or not max(box[3] for box in projected) < reflection_start < 1):
        raise ValueError("Reflection boundary requires a complete projection and must be below the planned subject")
    if control is not None:
        if (not plan or control.get("shot") != args.shot
                or control.get("scene_plan", {}).get("sha256") != plan["sha256"]):
            raise ValueError("Control receipt must match the supplied shot and scene plan")
        production = spec.get("production", {})
        if production.get("scene_plan"):
            root = work.manifest_path(args.work).parent.resolve()
            adopted_plan = work.storyboard_renderer.source_file(root, production["scene_plan"], ".json")
            adopted_scene = work.storyboard_renderer.source_file(root, production["scene"], ".blend")
            if (sha256(adopted_plan) != plan["sha256"]
                    or sha256(adopted_scene) != control.get("scene", {}).get("sha256")):
                raise ValueError("Control projection does not match the adopted Blender bundle")
    prompt = " ".join(filter(None, (guide, args.prompt)))
    width, height = profile["flf2v" if end_path else "i2v"]
    prior = getattr(args, "revise_from", None)
    seed = args.seed if args.seed is not None else (
        visual.load(prior / "receipt.json")["params"]["seed"] if prior else
        cloud_visual.seed_for(args.run) if backend == "comfy-cloud" else secrets.randbits(64))
    run = args.run.resolve()
    params = {"width": locked["width"], "height": locked["height"], "sample_width": width, "sample_height": height,
              "frames": frames, "fps": locked["fps"], "seed": seed, "steps": args.steps}
    size = locked["width"], locked["height"]
    scale = upscale.setting(spec)
    if scale != profile["scale"]:
        params["delivery_upscale"] = scale
    if backend != "local":
        params["visual_backend"] = backend
    movement = plan["movement"].get("type") if plan else None

    def render_segment(destination, references, count, segment_seed):
        flf = len(references) == 2
        sample_width, sample_height = profile["flf2v" if flf else "i2v"]
        sample_size = sample_width, sample_height
        method = scale if upscale.enlarges(sample_size, size) else profile["scale"]
        models = WAN_FLF if flf else WAN
        if method in ("auto",upscale.SEEDVR2,upscale.RELAYVSR):
            if backend=="comfy-cloud":
                raise ValueError("Temporal upscale uses the verified local ComfyUI catalog")
            scaling = dependencies.require("video_upscale",preferred=None if method=="auto" else method,
                allow_large=getattr(args,"allow_large",False),
                _roots=dependencies.execution_roots(getattr(args,"model_root",None),runtime=visual.RUNTIME))
            method=scaling["id"]
            models=models | {f"upscale_{k}":v for k,v in scaling["files"].items() if k!="upscale"}
        if method == upscale.REALESRGAN:
            weight = (upscale.WEIGHT if backend == "comfy-cloud" else str(upscale.checked_weight()))
            models = models | {"upscale": weight}

        def graph(images):
            if flf:
                return wan_flf_workflow(images, prompt, sample_width, sample_height, count, segment_seed, steps=args.steps,
                                        output_size=size, movement=movement, output_scale=method)
            return wan_workflow(images[0], prompt, sample_width, sample_height, count, segment_seed,
                                steps=args.steps, output_size=size, output_scale=method)

        return execute(args, destination, models, references, graph,
                       params | {"frames": count, "seed": segment_seed,
                                 "sample_width": sample_width, "sample_height": sample_height,
                                 "output_scale": method if size != sample_size else None},
                       count=count, **({"spec": spec} if backend == "comfy-cloud" else {}))

    requested_limit = getattr(args, "segment_frames", MAX_WAN_FRAMES)
    if not 2 <= requested_limit <= MAX_WAN_FRAMES:
        raise ValueError("Invalid Wan segment frame limit")
    segments = motion_segments(frames, mid_path, min(requested_limit, profile["segment_limit"]))
    timeline_hash = visual.digest(visual.stable_json(config).encode("utf-8"))
    redo = getattr(args, "redo_segment", None)
    segment_seed = getattr(args, "segment_seed", None)
    segment_start_path = getattr(args, "segment_start_receipt", None)
    if bool(prior) != (redo is not None) or (segment_seed is not None and not prior):
        raise ValueError("Use --revise-from and --redo-segment together")
    if segment_start_path and (not prior or end_path):
        raise ValueError("A replacement segment start requires a 5B segment revision")
    segment_start = motion_reference(segment_start_path, args.work, args.shot, direction_hash) if segment_start_path else None
    if len(segments) > 1:
        from clapperboard.wan_segments import generate

        keys = {0: refs[0]}
        if mid_path:
            keys[(frames - 1) // 2] = refs[1]
        if end_path:
            keys[frames - 1] = refs[-1]
        identity = {"params": params, "references": refs, "prompt": prompt, "timeline_sha256": timeline_hash,
                    "work": args.work, "shot": args.shot}
        result = generate(run, segments, keys, identity, render_segment, prior=prior, redo=redo,
                          segment_seed=segment_seed, subject_roi=dict(getattr(args, "motion_roi", [])).get("subject"),
                          projected=projected,
                          start_only=not end_path, segment_start=segment_start)
    else:
        if prior:
            raise ValueError("Segment revision requires a segmented shot")
        result = render_segment(run, refs, frames, seed)
    result.update(model="wan2.2-i2v-a14b-flf2v" if end_path else "wan2.2-ti2v-5b",
                  work=args.work, shot=args.shot, take=args.take, prompt=prompt,
                  timeline_sha256=timeline_hash, resolution_profile=profile)
    if reviews := [report | {"reference": index} for index, ref in enumerate(refs, 1)
                   for report in ref.get("character_consistency", [])]:
        result["character_consistency"] = reviews
    if plan:
        result["scene_plan"] = plan
    if control is not None:
        from clapperboard.motion_measure import measure_framing

        result["motion_framing"] = measure_framing(
            [run / row["path"] for row in result["outputs"]], Path(refs[0]["path"]),
            *size, projected, reflection_start=reflection_start)
        result["motion_framing"]["control"] = {"path": str(control_path.resolve()), "sha256": visual.digest(control_raw)}
    if rois := getattr(args, "motion_roi", []):
        from clapperboard.motion_measure import measure

        result["motion_evidence"] = measure([run / row["path"] for row in result["outputs"]],
                                            locked["width"], locked["height"], dict(rois))
    visual.save(run / "receipt.json", result)
    if not publish:
        return result
    manifest = work.manifest_path(args.work)
    with manifest.with_name(".director.guard").open("a+b") as guard:
        _lock_guard(guard)
        current = work.manifest(args.work)
        if (current["locked"] != locked or upscale.setting(current) != scale
                or external_budget.visual_backend(current) != backend
                or motion_configuration(args.work, current, args.control_take) != config):
            raise ValueError("Locked work or storyboard changed during generation")
        if control_path and current.get("production") != spec.get("production"):
            raise ValueError("Adopted production changed during generation")
        adopted_inputs = [*refs, segment_start] if segment_start else refs
        if any(sha256(Path(ref["receipt"])) != ref["receipt_sha256"] for ref in adopted_inputs):
            raise ValueError("Adopted shot image receipt changed during generation")
        if plan and sha256(plan_path) != plan["sha256"]:
            raise ValueError("Scene plan changed during generation")
        if control_path and sha256(control_path) != result["motion_framing"]["control"]["sha256"]:
            raise ValueError("Control receipt changed during generation")
        result["frames_dir"] = str(publish_motion_take(target, spec, config, result, run))
    return result


def batch_directory(work_id, take):
    return work.run_dir(work_id, take).parent / "image-first"


def batch_inputs(work_id):
    spec = work.manifest(work_id)
    manifest = work.manifest_path(work_id)
    config = motion_configuration(work_id, spec)
    resolution_profile(spec["locked"])
    production = spec["production"]
    if production.get("shot_image_provider", "klein") != "klein":
        raise ValueError("Image-first production requires a formal shot image provider; Krea2Edit V2 is TEST_ONLY")
    root = manifest.parent.resolve()
    if work.renderer_name(spec) != work.plugins.STORYBOARD or "scene_plan" not in production:
        raise ProduceError("Image-first pilot requires a directed Blender scene plan")
    plan = work.storyboard_renderer.source_file(root, production["scene_plan"], ".json")
    scene = work.storyboard_renderer.source_file(root, production["scene"], ".blend")
    build = visual.load(plan.with_name(scene_builder.BUILD))
    if any(sha256(path) != build["files"][path.name] for path in (
            plan, scene, Path(config["plugins"]["renderer"]["storyboard"]["path"]))):
        raise ValueError("Directed Blender bundle changed")
    direction = art_direction.active(spec)
    anchors = art_direction.anchor_references(direction, root)
    if not anchors:
        raise ValueError("Image-first pilot requires an adopted formal anchor")
    if any(shot["end_frame"] - shot["start_frame"] + 1 < 2
           for shot in config["plugins"]["renderer"]["shots"]):
        raise ValueError("Image-first FLF2V requires at least two frames per shot")
    scale = upscale.setting(spec)
    inputs = {"config": config, "scene": str(scene), "scene_sha256": sha256(scene),
              "plan": str(plan), "plan_sha256": sha256(plan), "anchors": anchors}
    if scale != "lanczos":
        inputs["delivery_upscale"] = scale
    backend = external_budget.visual_backend(spec)
    if backend != "local":
        inputs["visual_backend"] = backend
    return inputs


def fresh_attempt(root, name):
    attempt = root / name
    number = 1
    while attempt.exists():
        number += 1
        attempt = root / f"{name}-{number:02}"
    return attempt


def _production_inputs(work_id, spec):
    root = work.manifest_path(work_id).parent.resolve()
    plan = work.storyboard_renderer.source_file(root, spec["production"]["scene_plan"], ".json")
    return {"route": "generated-keyframes", "config": motion_configuration(work_id, spec),
            "plan": str(plan), "plan_sha256": sha256(plan),
            "visual_backend": external_budget.visual_backend(spec), "delivery_upscale": upscale.setting(spec),
            "anchors": art_direction.anchor_references(art_direction.active(spec), root)}


def _has_production_assets(root, spec, authority):
    objects = [obj for obj in authority["objects"] if "asset" in obj]
    if not objects:
        return False
    plan = work.storyboard_renderer.source_file(root, spec["production"]["scene_plan"], ".json")
    build = visual.load(plan.with_name(scene_builder.BUILD))
    if build["files"][plan.name] != sha256(plan):
        raise ProduceError("Directed scene plan does not match its build receipt")
    for obj in objects:
        asset = obj["asset"]
        snapshot = scene_builder.asset_snapshot(plan.parent, obj["id"], asset)
        pin = build.get("assets", {}).get(obj["id"], {}).get("sha256")
        if not pin or not snapshot.is_file() or sha256(snapshot) != pin or asset.get("sha256", pin) != pin:
            raise ProduceError(f"{obj['id']}: the directed asset snapshot is missing or has changed")
    return True


def _production_review(work_id, spec, shot, path, checksum, kind, description, expected, plan_sha256=None):
    from clapperboard import failure_codes, review_cascade

    subject = "keyframe" if kind == "image" else "complete shot"
    instruction = (f"Review the {subject} for shot {shot['id']}. Require visible subjects, story action, "
                   "composition, lighting and continuity described below. Do not accept geometric proxies or "
                   f"missing story details. {description}")[:4000]
    result = review_cascade.review(work_id, spec, [
        {"id": shot["id"], "path": str(path), "sha256": checksum, "kind": kind,
         "shot": shot["id"], "edit_frame": shot.get("start_frame") if kind == "image" else None,
         "mode": "keyframe" if kind == "image" else "video",
         "scene_pins": {"plan_file_sha256": plan_sha256} if plan_sha256 else {},
         "expected": expected, "critical": True},
    ], instruction, top_k=1)
    decision = next((row for row in result.get("decisions", []) if row["id"] == shot["id"]), {})
    if decision.get("decision") != "ADOPT":
        detail = "; ".join((decision.get("note") or result.get("reason") or result["status"],
                            *failure_codes.summary(decision.get("failures") or [])))
        raise ProduceError(f"{shot['id']} {subject}: {detail} (review {result['key']})")
    return {"state": "ADOPT", "note": decision["note"], "locks": {},
            **({"elements": decision["elements"]} if "elements" in decision else {}),
            "provenance": result["T2"]["provider"]["name"], "director_receipt": result["T2"]["key"]}


def _production_still(work_id, spec, shot, root, inputs, description, references):
    marker = root / "keyframe.json"
    run = work.external_path(root, visual.load(marker)["run"]) if marker.is_file() else root / "keyframe"
    path = visual.receipt_path(run)
    if not path.is_file():
        run = fresh_attempt(root, run.name)
        path = visual.receipt_path(run)
        visual.save(marker, {"run": run.name})
        width, height = resolution_profile(spec["locked"])["still"]
        args = Namespace(work=work_id, shot=shot["id"], python=None, model_root=models_root(),
                         seed=None, steps=20, timeout=900, count=1)
        if references:
            if inputs["visual_backend"] != "local":
                raise ProduceError("A cloud reference-backed candidate needs an explicit authorized workflow")
            preferred = {"klein": "flux2-klein-4b", "flux3": "flux3-klein-distilled"}.get(
                spec["production"].get("shot_image_provider"))
            models = dependencies.require(
                "image_edit", preferred=preferred,
                _compatible=("flux2-klein-4b", "flux3-klein-distilled"),
                _roots=dependencies.execution_roots(args.model_root, runtime=visual.RUNTIME))
            seed = secrets.randbits(64)
            prompt = description + " Preserve the identity and appearance of the named references: " + ", ".join(
                ref["role"] for ref in references) + ". Use the framing of the current shot description."
            crops = [ref.get("crop") for ref in references]
            files = models["files"]
            def graph(images):
                if models["id"] == "flux3-klein-distilled":
                    return flux3_klein_workflow(images, prompt, width, height, seed, models=files, crops=crops)
                return klein_workflow(images, prompt, width, height, seed, crops=crops)
            result = execute(args, run, files, references, graph,
                             {"width": width, "height": height, "seed": seed}, resources=models)
            result["model"] = models["id"]
        else:
            brief = root / "brief.json"
            visual.save(brief, {"model": "krea2", "positive": description, "negative": "",
                                "locks": {}, "knowledge": {}, "rewrite": {}})
            args.brief, args.run, args.width, args.height = brief, run, width, height
            result = visual.generate(args)
    else:
        result = visual.load(path)
    if "work" not in result:
        result.update(work=work_id, shot=shot["id"],
                      art_direction_sha256=inputs["config"]["plugins"]["renderer"]["art_direction_sha256"])
        visual.save(path, result)
    return path


def prepare_production(work_id, take):
    """Prepare the existing image-first batch when the directed scene lacks production assets."""
    from clapperboard import director, theater_semantics

    batch = batch_directory(work_id, take)
    request = batch / "request.json"
    spec = work.manifest(work_id)
    if theater_semantics.generation_props(work_id, spec=spec):
        if request.is_file():
            raise ProduceError("The image-first batch cannot replace authoritative props; start a scoped take")
        return False
    root = work.manifest_path(work_id).parent.resolve()
    direction = art_direction.active(spec)
    if not request.is_file():
        authority = object_continuity.current_plan(root, spec)
        if not authority:
            return False
        if scene_state.persistent_ids(authority):
            return False
        if (direction and not direction["source"].get("proposed_by", "").startswith("production:")
                and _has_production_assets(root, spec, authority)):
            return False
        if work.run_dir(work_id, take).exists():
            raise ProduceError("Preserve the existing proxy take and resume with a fresh image-first take")
    batch.mkdir(parents=True, exist_ok=True)
    with visual.exclusive(batch / ".batch.lock"):
        spec = work.manifest(work_id)
        if request.is_file():
            inputs = visual.load(request)
            if inputs.get("route") != "generated-keyframes":
                return True
            if inputs != _production_inputs(work_id, spec):
                raise ProduceError("Production inputs changed; use a new take")
        else:
            if not art_direction.active(spec):
                proposal = art_direction.advise(work_id, "propose", production=True)
                art_direction.adopt(work_id, proposal["result"], f"production:{proposal['key']}", "director",
                                    only_if_missing=True)
            director.authorize_generated_production(work_id)
            spec = work.manifest(work_id)
            inputs = _production_inputs(work_id, spec)
            for shot in inputs["config"]["plugins"]["renderer"]["shots"]:
                object_continuity.require_generation(inputs["config"]["plugins"]["renderer"], shot["id"])
            visual.save(request, inputs)
        if (batch / "pilot.json").is_file():
            return True
        direction = art_direction.active(spec)
        art_direction.require_generation_spec(spec)
        references = []
        for anchor in inputs["anchors"]:
            references.extend(row | {"role": anchor.get("name", anchor["kind"])} |
                              ({"crop": anchor["crop"]} if "crop" in anchor else {}) for row in anchor["outputs"])
        entries = []
        for shot in inputs["config"]["plugins"]["renderer"]["shots"]:
            shot_id = shot["id"]
            shot_root = work.external_path(batch, shot_id)
            shot_root.mkdir(exist_ok=True)
            description = " ".join((shot["description"], direction["visual_language"], direction["camera_style"],
                                    direction["lighting_motivation"], direction["theme"]))
            path = _production_still(work_id, spec, shot, shot_root, inputs, description, references)
            with visual.exclusive(path.with_name(".decision.lock")):
                candidate = visual.load(path)
                if candidate["decision"]["state"] in ("REJECT", "REVISE"):
                    raise ProduceError(f"{shot_id}: the current keyframe was rejected; retain it and revise the shot")
                if candidate["decision"]["state"] != "ADOPT":
                    row, = candidate["outputs"]
                    image = work.external_path(path.parent, row["path"])
                    width, height = resolution_profile(spec["locked"])["still"]
                    candidate["decision"] = _production_review(work_id, spec, shot, image, row["sha256"],
                                                               "image", description, {"width": width, "height": height},
                                                               inputs.get("plan_sha256"))
                    visual.save(path, candidate)
                reference = motion_reference(path, work_id, shot_id, art_direction.version_hash(direction))
            entries.append({"shot": shot_id, "endpoints": {"start": str(path)}})
            if not inputs["anchors"]:
                # Reuse the latest accepted depiction as a reference, without reusing its composition.
                references = [reference | {"role": "recurring subjects, wardrobe and location when present"}]
        if inputs != _production_inputs(work_id, work.manifest(work_id)):
            raise ProduceError("Production inputs changed during preparation; use a new take")
        visual.save(batch / "pilot.json", {"work": work_id, "take": take, "shots": entries})
        return True


def pilot_batch(work_id, take):
    from clapperboard import theater_semantics

    theater_semantics.generation_props(work_id, unscoped=True)
    art_direction.require_generation_spec(work.manifest(work_id))
    started = time.monotonic()
    run = work.run_dir(work_id, take)
    if run.exists():
        raise ValueError("Use a new take for an image-first pilot")
    batch = batch_directory(work_id, take)
    batch.mkdir(parents=True, exist_ok=True)
    with visual.exclusive(batch / ".batch.lock"):
        inputs = batch_inputs(work_id)
        config = inputs["config"]
        request = batch / "request.json"
        if request.is_file() and visual.load(request) != inputs:
            raise ValueError("Directed plan or anchors changed; use a new take")
        visual.save(request, inputs)
        width, height = config["settings"]["width"], config["settings"]["height"]
        blender = work.configured_tools(["blender"])["blender"]
        entries = []
        for shot in config["plugins"]["renderer"]["shots"]:
            shot_id = shot["id"]
            if (config["plugins"]["renderer"].get("protected_world_objects") or shot.get("object_continuity")
                    or scene_state.requires_scoped_generation(shot)):
                entries.append({"shot": shot_id, "status": "DETERMINISTIC_RENDER_REQUIRED"})
                continue
            root = work.external_path(batch, shot_id)
            root.mkdir(exist_ok=True)
            control = root / "control.json"
            if not control.is_file():
                attempt = fresh_attempt(root, "control")
                with (root / (attempt.name + ".log")).open("wb") as logfile:
                    motion_controls.launch(blender, inputs["scene"], inputs["plan"], shot_id, attempt,
                                           width, height, log=logfile)
                visual.save(control, {"directory": str(attempt), "sha256": sha256(attempt / "receipt.json")})
            source = visual.load(control)
            directory = Path(source["directory"])
            if sha256(directory / "receipt.json") != source["sha256"]:
                raise ValueError("Control receipt changed")
            record = visual.load(directory / "receipt.json")
            if record["scene"]["sha256"] != inputs["scene_sha256"] or record["scene_plan"]["sha256"] != inputs["plan_sha256"]:
                raise ValueError("Control inputs do not match directed bundle")
            brief_file = root / "brief.json"
            brief = visual.shot_brief(Path(config["plugins"]["renderer"]["storyboard"]["path"]), shot_id, [], 2)
            brief["positive"] = (brief["shot"]["description"] +
                " Replace the existing subject's procedural surface with the anchor's appearance. "
                "Keep the control frame's subject count, camera distance, placement and occlusion. " +
                art_direction.active(work.manifest(work_id))["visual_language"])
            visual.save(brief_file, brief)
            receipts = {}
            for label, row in record["outputs"].items():
                control_image = directory / row["path"]
                if sha256(control_image) != row["sha256"]:
                    raise ValueError("Blender control frame changed")
                pointer = root / f"{label}.json"
                if not pointer.is_file():
                    attempt = (root / f"klein-{label}" if inputs.get("visual_backend") == "comfy-cloud"
                               else fresh_attempt(root, f"klein-{label}"))
                    generate_shot_image(Namespace(work=work_id, shot=shot_id, control=control_image, brief=brief_file,
                        python=None, model_root=models_root(), seed=1701, timeout=900, run=attempt,
                        _theater_preview=True))
                    visual.save(pointer, {"receipt": str(attempt / "receipt.json")})
                receipts[label] = visual.load(pointer)["receipt"]
            entries.append({"shot": shot_id, "control": str(directory / "receipt.json"), "endpoints": receipts})
        if batch_inputs(work_id) != inputs:
            raise ValueError("Directed plan or anchors changed during the pilot")
        result = {"work": work_id, "take": take, "shots": entries, "elapsed_seconds": round(time.monotonic()-started, 2)}
        visual.save(batch / "pilot.json", result)
        return result


def _control_visibility(work_id, take, batch, inputs, spec, control_take, cached_only):
    from clapperboard import pilot_visibility
    from clapperboard.produce import digest

    pin = batch / "visibility-control.json"
    previous = visual.load(pin) if pin.is_file() else None
    if previous and control_take and previous["take"] != control_take:
        raise ProduceError("This image-first pilot already pins a different control take")
    selected = control_take or (previous and previous["take"])
    if cached_only and not previous:
        raise ProduceError("Run pilot-visibility on the image-first take before render")
    work_root = work.run_dir(work_id, take).parent.parent
    candidates = [selected] if selected else sorted(
        (p.parent.parent.name for p in work_root.glob("*/render/pilot-reel.job.json")), reverse=True)
    for name in candidates:
        try:
            run = work.run_dir(work_id, name)
            if not (run / "pilot-reel.job.json").is_file():
                raise ProduceError("Control take has no completed Blender pilot")
            cfg = work.renderer_config(run, spec)
            identity = cfg["plugins"]["renderer"]
            if (identity["name"] != work.plugins.STORYBOARD or identity["scene_plan"]["sha256"] != inputs["plan_sha256"]
                    or identity["scene"]["sha256"] != inputs["scene_sha256"]):
                raise ProduceError("Control pilot and image-first scene or plan differ")
            work.verify_storyboard(cfg)
            if "retained" in identity:
                from clapperboard import retained_shots
                if any(origin["scene_plan"]["sha256"] != inputs["plan_sha256"]
                       or origin["scene"]["sha256"] != inputs["scene_sha256"]
                       for origin in retained_shots.shot_sources(identity).values()):
                    raise ProduceError("Retained control shots came from another scene")
            proofs = pilot_visibility.require(work_id, name, run, cfg, spec, identity["blender"]["path"])
            if not proofs or set(proofs) != {s["id"] for s in inputs["config"]["plugins"]["renderer"]["shots"]}:
                raise ProduceError("Control visibility evidence omits shots")
            proof = {"take": name, "config_sha256": digest(cfg), "receipts": proofs}
            if previous and proof != previous:
                raise ProduceError("Control pilot visibility evidence changed")
            if not previous:
                visual.save(pin, proof)
            return proof
        except (ValueError, ProduceError, KeyError, OSError, subprocess.SubprocessError):
            if selected:
                raise
    raise ProduceError("Run pilot-visibility on a Blender take of the same directed scene and plan first")


def _endpoint_vision(work_id, spec, shot, image, inputs, cached_only):
    from clapperboard import director_providers, director_receipts, pilot_visibility, scene_plan
    from clapperboard.produce import digest

    task = "image_first_endpoint_visibility"
    prompt = (pilot_visibility.INSTRUCTION + " For ADOPT, locate each required subject in this image with its "
              "tight [left,top,right,bottom] box in normalized 0..1 RGB coordinates, origin top left. "
              "If any required subject cannot be identified with confidence return REVISE.")
    box = scene_plan._array(scene_plan._number(0, 1), 4, 4)
    boxes = scene_plan._object({r["id"]: box for r in inputs["targets"]})
    schema = {"anyOf": [
        scene_plan._object({"decision": scene_plan._choice(["ADOPT"]), "reason": scene_plan._string(500), "boxes": boxes}),
        scene_plan._object({"decision": scene_plan._choice(["REVISE"]), "reason": scene_plan._string(500)})]}
    inputs = inputs | {"prompt": prompt, "schema": schema, "description": shot["description"],
                       "director": director_providers.public_selection(director_providers.selection(spec))}
    key = director_receipts.key(work_id, task, inputs)
    receipt = director_receipts.load(work_id, key)
    if receipt is None:
        if cached_only:
            raise ProduceError(f"{shot['id']}: run pilot-visibility on the image-first take")
        session = director_providers.Session(spec, timeout=180, progress_dir=director_receipts.attempt_directory(work_id, key))
        request = {"messages": [{"role": "system", "content": prompt},
                                {"role": "user", "content": json.dumps({"description": shot["description"],
                                 "targets": inputs["targets"], "endpoint": inputs["endpoint"]}, ensure_ascii=False)}],
                   "review_images": {"pilot": image}, "schema_name": task, "gpu_wait_seconds": 180,
                   "no_thinking": True, "max_tokens": 650}
        result = session.perform("vision", request, schema, stage="shot_review")
        provenance = session.last_provider
        if provenance.get("sent_images", {}).get("pilot", {}).get("source_sha256") != image["sha256"]:
            raise ProduceError("The director did not receive the adopted endpoint")
        scene_plan._validate_shape(result, schema, "endpoint verdict")
        for left, top, right, bottom in result.get("boxes", {}).values():
            if not left < right or not top < bottom:
                raise ProduceError("Endpoint subject box has no area")
        receipt = director_receipts.save(work_id, key, task, result,
                    {"input_sha256": digest(inputs), "provenance": provenance,
                     "stage_providers": session.stage_routes}, create_only=True)
    result = receipt["plan"]
    scene_plan._validate_shape(result, schema, "endpoint verdict")
    provenance = receipt["report"]["provenance"]
    if (receipt["task"] != task or receipt["report"]["input_sha256"] != digest(inputs)
            or provenance.get("sent_images", {}).get("pilot", {}).get("source_sha256") != image["sha256"]):
        raise ProduceError("Endpoint vision evidence does not match these pixels")
    return key, result


def _endpoint_observed(folder, row, boxes, cached_only):
    from clapperboard import observed, observed_compare, observed_worker, pilot_observed
    from contextlib import redirect_stdout
    import io
    import numpy as np
    from PIL import Image

    path = Path(row["path"])
    if sha256(path) != row["sha256"]:
        raise ProduceError("Endpoint changed before observation")
    with Image.open(path) as image:
        w, h = image.size
        rgb = np.asarray(image.convert("RGB"), dtype=np.float32) / 255
    seeds = {name: [a * w, b * h, c * w, d * h] for name, (a, b, c, d) in boxes.items()}
    data = folder / "observed"
    frames = folder / "frames.json"
    if not data.is_dir():
        if cached_only:
            raise ProduceError("Run pilot-visibility to measure the adopted endpoint")
        folder.mkdir(parents=True, exist_ok=True)
        visual.save(frames, [row])
        seed_path = folder / "seeds.json"
        visual.save(seed_path, seeds)
        with TemporaryDirectory(dir=folder) as tmp:
            stage = Path(tmp) / "observed"
            # CPU SAM2 leaves the shared GPU available after the vision request.
            with redirect_stdout(io.StringIO()):
                observed.main([str(frames), str(stage), "--track-seeds", str(seed_path), "--device", "cpu"])
            stage.rename(data)
    request = visual.load(data / "request.json")
    if (Path(request["frames"]) != frames or visual.load(frames) != [row] or request["track_seeds"] != seeds
            or request["provider"]["name"] != observed.BUILTIN
            or request["provider"]["worker_sha256"] != sha256(Path(observed_worker.__file__))):
        raise ProduceError("Endpoint masks refer to different inputs or observer")
    observed.verify(data, request)
    observations = visual.load(data / "detections.json")
    if observations["model_sha256_manifest"] != observed_worker.PINS["sam2.1-hiera-tiny"]:
        raise ProduceError("Endpoint masks require the pinned SAM2 model")
    tracks = observations["frames"][0]["tracks"]
    luma = rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    return {r["seed_id"]: pilot_observed._metrics(observed_compare.pixels(data, r, (w, h)) > 0, luma)
            for r in tracks}, sha256(data / "detections.json")


def _batch_visibility(work_id, take, batch, inputs, spec, pilot, *, shots=None, control_take=None,
                      cached_only=False, observed_only=False):
    from clapperboard import director_receipts, pilot_visibility
    from clapperboard.produce import digest

    plan = pilot_visibility.pinned_plan({"scene_plan": {"path": inputs["plan"], "sha256": inputs["plan_sha256"]}})
    if not pilot_visibility.required(plan):
        return {}
    control = _control_visibility(work_id, take, batch, inputs, spec, control_take, cached_only)
    by_id = {s["id"]: s for s in plan["shots"]}
    rows = {s["shot"]: s for s in pilot["shots"]}
    if (pilot["work"] != work_id or pilot["take"] != take or len(rows) != len(pilot["shots"])
            or set(rows) != set(by_id)):
        raise ProduceError("Image-first pilot does not cover the directed shots")
    selected = list(by_id) if shots is None else shots
    if not selected or set(selected) - by_id.keys() or len(set(selected)) != len(selected):
        raise ProduceError("Choose distinct image-first shot IDs from this pilot")
    objects = {o["id"] for o in plan["objects"]}
    direction = inputs["config"]["plugins"]["renderer"].get("art_direction_sha256")
    output = {}
    for name in selected:
        targets = pilot_visibility.subjects(by_id[name], objects)
        row = rows[name]
        guide_path = Path(row["control"])
        guide = visual.load(guide_path)
        pointer = visual.load(work.external_path(batch, f"{name}/control.json"))
        if (sha256(guide_path) != pointer["sha256"] or guide["shot"] != name
                or guide["scene"]["sha256"] != inputs["scene_sha256"]
                or guide["scene_plan"]["sha256"] != inputs["plan_sha256"]):
            raise ProduceError(f"{name}: endpoint control receipt changed")
        endpoints = {}
        for label, expected_frame in (("start", by_id[name]["start"]), ("end", by_id[name]["end"] - 1)):
            source = Path(row["endpoints"][label])
            ref = motion_reference(source, work_id, name, direction)
            image = {key: ref[key] for key in ("path", "sha256")}
            guided = guide["outputs"][label]
            composition = visual.load(source)["references"][0]
            if (guided["frame"] != expected_frame or composition["purpose"] != visual.CONTROL_VISUAL
                    or composition["sha256"] != guided["sha256"]):
                raise ProduceError(f"{name}: adopted {label} does not derive from the shot's control frame")
            facts = {"work": work_id, "take": take, "shot": name, "endpoint": label,
                     "plan_sha256": inputs["plan_sha256"], "control": control["receipts"][name],
                     "control_config": control["config_sha256"], "control_receipt_sha256": pointer["sha256"],
                     "rgb_sha256": image["sha256"], "image_receipt_sha256": ref["receipt_sha256"], "targets": targets}
            key, verdict = _endpoint_vision(work_id, spec, by_id[name], image, facts, cached_only or observed_only)
            result = {"vision_receipt": key, "vision": verdict, "rgb_sha256": image["sha256"],
                      "image_receipt_sha256": ref["receipt_sha256"], "observed_pass": False}
            if verdict["decision"] == "ADOPT":
                frame = image | {"shot": name, "frame": expected_frame}
                folder = work.external_path(batch, f"{name}/visibility/{key[:20]}")
                metrics, evidence = _endpoint_observed(folder, frame, verdict["boxes"], cached_only)
                accepted = pilot_visibility.passed(metrics, targets)
                # Endpoint receipts predate integer boxes. The verified mask
                # supplies the raw edges again on every cached-only replay.
                subjects = {name: {k: v for k, v in row.items() if k != "pixel_bounds"}
                            for name, row in metrics.items()}
                result.update(subjects=subjects, observation_sha256=evidence, observed_pass=accepted)
            # Cache-only rendering remeasures the masks and compares the outcome to the first review.
            task = "image_first_endpoint_measurement"
            gate_key = director_receipts.key(work_id, task, {"vision_receipt": key, "thresholds": targets})
            saved = director_receipts.load(work_id, gate_key)
            if saved is None:
                if cached_only:
                    raise ProduceError(f"{name}: run pilot-visibility to record the endpoint measurement")
                saved = director_receipts.save(work_id, gate_key, task, result,
                                               {"input_sha256": digest(facts)}, create_only=True)
            if saved["task"] != task or saved["plan"] != result or saved["report"]["input_sha256"] != digest(facts):
                raise ProduceError(f"{name}: recomputed endpoint visibility differs from the recorded decision")
            endpoints[label] = result | {"receipt": gate_key}
        passed = all(item["observed_pass"] and item["vision"]["decision"] == "ADOPT" for item in endpoints.values())
        proof = {"take": control["take"], "config_sha256": control["config_sha256"], "receipt": control["receipts"][name]}
        output[name] = {"control": proof, "endpoints": endpoints, "accepted": passed, "observed_pass": passed}
    return output


def review_visibility(work_id, take, shots=None, observed_only=False, control_take=None):
    batch = batch_directory(work_id, take)
    with visual.exclusive(batch / ".batch.lock"):
        inputs = visual.load(batch / "request.json")
        if batch_inputs(work_id) != inputs:
            raise ProduceError("Image-first directed inputs changed since pilot")
        return _batch_visibility(work_id, take, batch, inputs, work.manifest(work_id), visual.load(batch / "pilot.json"),
                                 shots=shots, control_take=control_take, observed_only=observed_only)


def _require_endpoint_visibility(work_id, take, batch, inputs, pilot):
    rows = _batch_visibility(work_id, take, batch, inputs, work.manifest(work_id), pilot, cached_only=True)
    failed = [name for name, row in rows.items() if not row["accepted"]]
    if failed:
        raise ProduceError("Image-first endpoint visibility requires revision: " + ", ".join(failed))
    return rows


def render_batch(work_id, take):
    from clapperboard import theater_semantics

    started = time.monotonic()
    target = work.run_dir(work_id, take)
    if not (target / "image-first.receipt.json").is_file():
        theater_semantics.generation_props(work_id, unscoped=True)
    batch = batch_directory(work_id, take)
    with visual.exclusive(batch / ".batch.lock"):
        inputs = visual.load(batch / "request.json")
        pilot = visual.load(batch / "pilot.json")
        generated = inputs.get("route") == "generated-keyframes"
        visibility = None if generated else _require_endpoint_visibility(work_id, take, batch, inputs, pilot)

        def current_inputs():
            return _production_inputs(work_id, work.manifest(work_id)) if generated else batch_inputs(work_id)

        if generated and current_inputs() != inputs:
            raise ProduceError("Production inputs changed; use a new take")
        if (target / "image-first.receipt.json").is_file():
            from clapperboard import shot_review

            config = shot_review.configuration(target)
            _, status = published_integrity(target, config)
            if status["first_error"]:
                raise ValueError(status["first_error"])
            for shot in config["plugins"]["renderer"]["shots"]:
                shot_review.evidence(target, config, shot["id"])
            published = visual.load(target / "image-first.receipt.json")
            if visibility and visibility != published.get("pilot_visibility"):
                raise ProduceError("Published image-first visibility proof differs")
            return published | {"reused": True}
        if not generated and current_inputs() != inputs:
            raise ValueError("Directed plan or anchors changed; use a new take")
        config = inputs["config"]
        # Preflight every adopted endpoint before starting any GPU job.
        paths, refs, controls = {}, {}, {}
        direction = config["plugins"]["renderer"].get("art_direction_sha256")
        for shot in pilot["shots"]:
            key = shot["shot"]
            if shot.get("status") == "DETERMINISTIC_RENDER_REQUIRED":
                continue
            controls[key] = Path(shot["control"]) if not generated else None
            paths[key] = [Path(shot["endpoints"][end]) for end in (("start",) if generated else ("start", "end"))]
            refs[key] = [motion_reference(path, work_id, key, direction) for path in paths[key]]
            if not generated and refs[key][0]["sha256"] == refs[key][1]["sha256"]:
                raise ValueError(f"{key}: endpoints must be distinct")
            if visibility and any(ref["receipt_sha256"] != visibility[key]["endpoints"][label]["image_receipt_sha256"]
                                  for label, ref in zip(("start", "end"), refs[key], strict=True)):
                raise ProduceError(f"{key}: adopted endpoint changed since visibility review")
        if not paths:
            raise ValueError("This take has only protected shots; use the deterministic Blender pilot and render")
        renders, results = [], {}
        for key, endpoints in paths.items():
            start, *tail = endpoints
            end = tail[0] if tail else None
            root = work.external_path(batch, key)
            marker = root / "wan.json"
            if marker.is_file():
                pointer = visual.load(marker)
                source = Path(pointer["path"])
                if sha256(source) != pointer["sha256"]:
                    raise ValueError("Rendered shot receipt changed")
                result = visual.load(source)
                if result["references"] != refs[key]:
                    raise ValueError("Endpoint receipts changed since rendering; use a new take")
                attempt = source.parent
            else:
                attempt = root / "wan" if inputs.get("visual_backend") == "comfy-cloud" else fresh_attempt(root, "wan")
                if generated:
                    shot = next(row for row in config["plugins"]["renderer"]["shots"] if row["id"] == key)
                    description = shot["description"] + " One continuous take; preserve the adopted frame's identity."
                else:
                    brief = visual.load(root / "brief.json")
                    description = (brief["shot"]["description"] + " One continuous take; preserve both endpoint "
                                   "compositions and the subject identity.")
                result = generate_shot_video(Namespace(
                    work=work_id, shot=key, take=take, image_receipt=start, end_image_receipt=end,
                    scene_plan=Path(inputs["plan"]), control_take=None,
                    control_receipt=controls[key],
                    prompt=description,
                    steps=20, python=None, model_root=models_root(), seed=1701, timeout=1800, run=attempt,
                ), publish=False)
                source = attempt / "receipt.json"
                visual.save(marker, {"path": str(source), "sha256": sha256(source)})
            renders.append((result, attempt))
            results[key] = {"receipt": str(source), "sha256": sha256(source), "metrics": result["metrics"]}
            for field in ("motion_framing", "seam_evidence"):
                if field in result:
                    results[key][field] = {"warnings": result[field]["warnings"]}
            if "character_consistency" in result:
                results[key]["character_consistency"] = result["character_consistency"]
        manifest = work.manifest_path(work_id)
        with manifest.with_name(".director.guard").open("a+b") as guard:
            _lock_guard(guard)
            if current_inputs() != inputs or any(
                sha256(Path(ref["receipt"])) != ref["receipt_sha256"] for pair in refs.values() for ref in pair
            ):
                raise ValueError("Plan, anchors or endpoint decisions changed during render")
            if visibility and _require_endpoint_visibility(work_id, take, batch, inputs, pilot) != visibility:
                raise ProduceError("Endpoint visibility evidence changed during generation")
            record = {"work": work_id, "take": take, "purpose": visual.FORMAL_VISUAL, "shots": results,
                      **({"pilot_visibility": visibility} if visibility else {}),
                      "elapsed_seconds": round(time.monotonic() - started, 2),
                      "frames_dir": str(work.renderer_work_dir(target) / "frames")}
            receipt = batch / "receipt.json"
            visual.save(receipt, record)
            publish_motion_batch(target, work.manifest(work_id), config, renders, receipt)
        return record


def review_production(work_id, take):
    """Review the actual image-first frames and record director shot decisions before assembly."""
    from clapperboard import shot_review

    batch = batch_directory(work_id, take)
    request = batch / "request.json"
    if not request.is_file() or visual.load(request).get("route") != "generated-keyframes":
        return None
    run = work.run_dir(work_id, take)
    spec = work.manifest(work_id)
    inputs = _production_inputs(work_id, spec)
    if inputs != visual.load(request):
        raise ProduceError("Production inputs changed before motion review")
    config = shot_review.configuration(run)
    with visual.exclusive(batch / ".batch.lock"):
        _, integrity = published_integrity(run, config)
        if integrity["first_error"]:
            raise ProduceError(integrity["first_error"])
        settings = config["settings"]
        fps = settings["fps"]
        reviews = {}
        offset = 0
        for shot in config["plugins"]["renderer"]["shots"]:
            shot_id = shot["id"]
            count = shot["end_frame"] - shot["start_frame"] + 1
            root = work.external_path(batch, shot_id)
            media = root / "motion-review.mp4"
            proof = root / "motion-review.json"
            source = motion_record(config, shot_id)["frames"]
            if proof.is_file():
                evidence = visual.load(proof)
                if evidence["frames"] != source or sha256(media) != evidence["sha256"]:
                    raise ProduceError(f"{shot_id}: motion review evidence changed")
            else:
                frames = work.renderer_work_dir(run) / "frames"
                subprocess.run([str(FFMPEG), "-nostdin", "-v", "error", "-xerror", "-y", "-framerate", str(fps),
                                "-start_number", str(offset), "-i", str(frames / "%04d.png"), "-frames:v", str(count),
                                "-c:v", "libx264", "-pix_fmt", "yuv420p", str(media)],
                               check=True, timeout=180, capture_output=True)
                evidence = {"frames": source, "sha256": sha256(media)}
                visual.save(proof, evidence)
            decision = _production_review(work_id, spec, shot, media, evidence["sha256"], "video",
                                          shot["description"], {"frames": count, "fps": fps,
                                          "width": settings["width"], "height": settings["height"]}, inputs.get("plan_sha256"))
            reviews[shot_id] = decision["director_receipt"]
            if not shot_review.accepted(run, config, work_id, take, shot_id):
                shot_review.review(work_id, take, shot_id, decision["provenance"], "adopt",
                                   f"{decision['note']} (director receipt {decision['director_receipt']})",
                                   respect_lock=True)
            offset += count
        return reviews


def add_native_video_commands(commands):
    for name, labels in (("wan-vace", ("control-video", "control-masks")), ("ltx25", ("first", "last"))):
        parser = commands.add_parser(name, help="Run a local ComfyUI graph with explicit source assets")
        for label in labels:
            parser.add_argument(f"--{label}", type=Path, required=True)
        parser.add_argument("--prompt", required=True)
        parser.add_argument("--width", type=int, required=True)
        parser.add_argument("--height", type=int, required=True)
        parser.add_argument("--frames", type=int, required=True)
        parser.add_argument("--fps", type=int, default=24)
        parser.add_argument("--run", type=Path, required=True)
        if name == "wan-vace":
            parser.add_argument("--reference-receipt", type=Path,
                                help="Use one adopted appearance reference for a masked performance")
            parser.add_argument("--reference-sha256", help="Expected SHA-256 of the adopted reference receipt")
        generation_options(parser)


def run_native_video(args):
    vace = args.command == "wan-vace"
    reference_path = getattr(args, "reference_receipt", None) if vace else None
    receipt_pin = getattr(args, "reference_sha256", None)
    if receipt_pin and not reference_path:
        raise ValueError("--reference-sha256 requires --reference-receipt")
    capability, provider = ("video_inpaint", "wan-vace-1.3b") if vace else ("video_flf", "ltx-2.5-22b-distilled")
    if (
        not 1 <= args.frames <= 257
        or not 1 <= args.fps <= 120
        or any(not 32 <= x <= 2048 or x % (16 if vace else 32) for x in (args.width, args.height))
    ):
        raise ValueError("Invalid native video dimensions, frame count or fps")
    sources = (args.control_video, args.control_masks) if vace else (args.first, args.last)
    references = [{"path": str(path.resolve(strict=True)), "sha256": sha256(path)} for path in sources]
    appearance = None
    if reference_path:
        capability = "character_performance"
        appearance = visual.adopted_reference(reference_path, receipt_pin)
        if len(appearance["outputs"]) != 1:
            raise ValueError("Performance requires exactly one adopted appearance image")
        from fractions import Fraction

        for source in sources:
            probe = upscale._video_probe(source, args.timeout)
            if (int(probe["nb_read_frames"]) != args.frames
                    or Fraction(probe["avg_frame_rate"]) != args.fps
                    or (probe["width"], probe["height"]) != (args.width, args.height)):
                raise ValueError("Motion guide and mask must match the requested size, fps and exact frame count")
        references.append(appearance["outputs"][0] | {"receipt_sha256": appearance["sha256"]})
    result = dependencies.require(
        capability,
        preferred=provider,
        allow_large=args.allow_large,
        _roots=dependencies.execution_roots(args.model_root, runtime=visual.RUNTIME),
    )
    seed = args.seed if args.seed is not None else secrets.randbits(64)
    params = dict(width=args.width, height=args.height, frames=args.frames, fps=args.fps, seed=seed)

    def graph(inputs):
        dims = args.width, args.height, args.frames
        if vace:
            return wan_vace_patch_workflow(*inputs[:2], args.prompt, *dims, seed, models=result["files"],
                                           reference=inputs[2] if appearance else None)
        return ltx25_flf_av_workflow(
            inputs,
            args.prompt,
            *dims,
            args.fps,
            seed,
            models=result["files"],
            vae_mode=result["runtime_flags"]["vae_mode"],
        )

    output = execute(
        args,
        args.run.resolve(),
        result["files"],
        references,
        graph,
        params,
        resources=result,
        count=args.frames if vace else 1,
        kind="image" if vace else "video",
    )
    if not vace:
        from clapperboard import audio_check

        video = args.run / output["outputs"][0]["path"]
        probe = upscale._video_probe(video, args.timeout)
        expected = (args.width, args.height, args.frames)
        actual = (probe["width"], probe["height"], int(probe["nb_read_frames"]))
        if actual != expected or not audio_check.has_audio(video):
            raise ValueError("LTX output dimensions, frame count or audio stream did not match")
        upscale._ffmpeg("-i", video, "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-", timeout=args.timeout)
        output["decoded_av"] = True
    if appearance:
        if sha256(reference_path) != appearance["sha256"]:
            raise ValueError("Adopted reference receipt changed during generation")
        output["performance_reference"] = {"path": appearance["path"], "sha256": appearance["sha256"]}
        output["requires_scoped_compositing"] = True
    else:
        output["usage"] = "TEST_ONLY"
    output["resource_resolution"] = result
    visual.save(args.run / "receipt.json", output)
    return output
