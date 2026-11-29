"""Bind and validate the native LTX-2.5 image-guided paths."""
import json
from math import isfinite
from pathlib import Path


PROMPT_LIBRARY = Path(__file__).resolve().parent / "production" / "ltx25_prompts.json"
MOTION_SIGMAS = ("0.421875, 0.25, 0.10, 0.0", "0.24, 0.15, 0.06, 0.0")
MOTION_ENCODE = {"tile_size": 512, "overlap": 64, "temporal_size": 32, "temporal_overlap": 8}


def read_ltx_prompt(profile, source_sha256, shot_number):
    library = json.loads(PROMPT_LIBRARY.read_text(encoding="utf-8"))
    if library["source_sha256"] != source_sha256:
        raise ValueError("LTX prompt profile does not match this episode source")
    return library["profiles"][profile][str(shot_number)]


class VideoSpecMismatch(ValueError):
    """The native graph and approved delivery settings disagree."""


def add_motion_guides(graph, guide_images):
    """Attach the same timed images before each sampling stage."""
    def add(kind, **inputs):
        key = str(max(map(int, graph)) + 1)
        graph[key] = {"class_type": kind, "inputs": inputs}
        return key

    if len(guide_images) not in (1, 2):
        raise ValueError("Expected one or two timed motion keyframes")
    preprocess, = (node["inputs"] for node in graph.values() if node["class_type"] == "LTXVPreprocess")
    targets = [node["inputs"] for node in graph.values()
               if node["class_type"] in {"LTXVLatentUpsampler", "VAEDecodeTiled"}]
    timed = []
    for frame, filename in guide_images:
        loader = add("LoadImage", image=filename)
        image = add("LTXVPreprocess", image=[loader, 0], img_compression=preprocess["img_compression"])
        timed.append((frame, image))
    original_guiders = set()
    for target in targets:
        separated = graph[target["samples"][0]]["inputs"]
        sampler = graph[separated["av_latent"][0]]["inputs"]
        guider_id = sampler["guider"][0]
        original_guiders.add(guider_id)
        guider = graph[guider_id]["inputs"]
        join = graph[sampler["latent_image"][0]]["inputs"]
        positive, negative, latent = guider["positive"], guider["negative"], join["video_latent"]
        for frame, image in timed:
            guide = add("LTXVAddGuide", positive=positive, negative=negative, latent=latent,
                        vae=target["vae"], image=[image, 0], frame_idx=frame, strength=1.0)
            positive, negative, latent = [guide, 0], [guide, 1], [guide, 2]
        guided = add("LTXVDualCFGGuider", **{**guider, "positive": positive, "negative": negative})
        sampler["guider"] = [guided, 0]
        join["video_latent"] = latent
        crop = add("LTXVCropGuides", positive=positive, negative=negative, latent=target["samples"])
        target["samples"] = [crop, 2]
    for node in original_guiders:
        del graph[node]


def add_dialogue_guide(graph, filename):
    audio, = (node for node in graph.values() if node["class_type"] == "LTXVEmptyLatentAudio")
    loader = str(max(map(int, graph)) + 1)
    encoded, mask = str(int(loader) + 1), str(int(loader) + 2)
    graph[loader] = {"class_type": "LoadAudio", "inputs": {"audio": filename}}
    graph[encoded] = {"class_type": "LTXVAudioVAEEncode",
                      "inputs": {"audio": [loader, 0], "audio_vae": audio["inputs"]["audio_vae"]}}
    graph[mask] = {"class_type": "SolidMask", "inputs": {"value": 0.0, "width": 1, "height": 1}}
    audio.update(class_type="SetLatentNoiseMask", inputs={"samples": [encoded, 0], "mask": [mask, 0]})


def add_motion_video(graph, filename):
    key, = (key for key, node in graph.items() if node["class_type"] == "EmptyLTXVLatentVideo")
    base = graph[key]["inputs"]
    if (base.get("width"), base.get("height")) != (288, 512):
        raise ValueError("Expected the 288×512 P01 motion layout")
    video = str(max(map(int, graph)) + 1)
    frames = str(int(video) + 1)
    image_to_video, = (node["inputs"] for node in graph.values()
                       if node["class_type"] == "LTXVImgToVideoInplace" and node["inputs"]["latent"] == [key, 0])
    graph[video] = {"class_type": "LoadVideo", "inputs": {"file": filename}}
    graph[frames] = {"class_type": "GetVideoComponents", "inputs": {"video": [video, 0]}}
    graph[key] = {"class_type": "VAEEncodeTiled",
                  "inputs": {"pixels": [frames, 0], "vae": image_to_video["vae"], **MOTION_ENCODE}}
    for sampler in [node["inputs"] for node in graph.values() if node["class_type"] == "SamplerCustomAdvanced"]:
        join = graph[sampler["latent_image"][0]]["inputs"]
        guided = graph[join["video_latent"][0]]["inputs"]
        rank = 0 if guided["latent"] == [key, 0] else 1
        graph[sampler["sigmas"][0]]["inputs"]["sigmas"] = MOTION_SIGMAS[rank]


def ltx_image_bindings(graph, active, output_node, *, prompt_node=None, video_spec=None):
    def require_kind(identifier, kind):
        if identifier not in active or graph[identifier]["class_type"] != kind:
            raise ValueError(f"Expected the native {kind} path")
        return graph[identifier]["inputs"]

    def follow(inputs, port, kind=None, socket=0):
        value = inputs.get(port)
        if (not isinstance(value, list) or len(value) != 2 or not isinstance(value[0], str)
                or value[0] not in active or type(value[1]) is not int or value[1] != socket):
            raise ValueError(f"Expected a native LTX link at {port}")
        if kind is not None:
            require_kind(value[0], kind)
        return value[0]

    save = require_kind(output_node, "SaveVideo")
    create = require_kind(follow(save, "video"), "CreateVideo")
    if create.get("audio") is not None:
        raise ValueError("The approved LTX visual path must omit generated audio")
    decode = require_kind(follow(create, "images"), "VAEDecodeTiled")
    video_vae = follow(decode, "vae", "VAELoader")
    def sampling_stage(consumer):
        motion = []
        link = consumer.get("samples")
        crop = None
        if (isinstance(link, list) and link and isinstance(link[0], str)
                and graph.get(link[0], {}).get("class_type") == "LTXVCropGuides"):
            crop = require_kind(follow(consumer, "samples", "LTXVCropGuides", socket=2), "LTXVCropGuides")
        separation = follow(crop, "latent") if crop is not None else follow(consumer, "samples")
        separated = require_kind(separation, "LTXVSeparateAVLatent")
        sampled_id = follow(separated, "av_latent", "SamplerCustomAdvanced")
        sampled = graph[sampled_id]["inputs"]
        guider = require_kind(follow(sampled, "guider"), "LTXVDualCFGGuider")
        conditioning = follow(guider, "positive")
        if follow(guider, "negative", socket=1) != conditioning:
            raise ValueError("LTX stages must use paired positive and negative conditioning")
        model = follow(guider, "model", "UNETLoader")
        joined = require_kind(follow(sampled, "latent_image"), "LTXVConcatAVLatent")
        video = joined
        port, socket = "video_latent", 0
        if graph[conditioning]["class_type"] == "LTXVAddGuide":
            if (crop is None or follow(crop, "positive") != conditioning
                    or follow(crop, "negative", socket=1) != conditioning
                    or follow(crop, "latent", "LTXVSeparateAVLatent") != separation):
                raise ValueError("The guided stage must crop its added frames before continuing")
            socket = 2
            while graph[conditioning]["class_type"] == "LTXVAddGuide":
                guide = require_kind(follow(video, port, "LTXVAddGuide", socket=2), "LTXVAddGuide")
                if video[port][0] != conditioning or set(guide) != {
                    "positive", "negative", "vae", "latent", "image", "frame_idx", "strength",
                }:
                    raise ValueError("LTX guide conditioning and latent must use the same chain")
                frame, strength = guide["frame_idx"], guide["strength"]
                if (type(frame) is not int or frame < 8 or frame % 8 or len(motion) >= 2
                        or type(strength) not in (int, float) or not 0 < strength <= 1
                        or follow(guide, "vae") != video_vae):
                    raise ValueError("Invalid motion keyframe position, VAE or strength")
                image = require_kind(follow(guide, "image", "LTXVPreprocess"), "LTXVPreprocess")
                motion.append((frame, follow(image, "image", "LoadImage")))
                conditioning = follow(guide, "positive")
                if follow(guide, "negative", socket=1) != conditioning:
                    raise ValueError("LTX guide must use paired positive and negative conditioning")
                video, port = guide, "latent"
            socket = 0
        positive = require_kind(conditioning, "LTXVConditioning")
        encoder = follow(positive, "positive", "CLIPTextEncode")
        if prompt_node is not None and encoder != prompt_node:
            raise ValueError("LTX sampling must use the approved positive prompt")
        guided = require_kind(follow(video, port, "LTXVImgToVideoInplace", socket=socket), "LTXVImgToVideoInplace")
        strength = guided.get("strength")
        if (guided.get("bypass") is not False or type(strength) not in (int, float)
                or not isfinite(strength) or not 0 < strength <= 1 or follow(guided, "vae") != video_vae):
            raise ValueError("LTX stages must apply the approved image using the video VAE")
        image = require_kind(follow(guided, "image"), "LTXVPreprocess")
        loader = follow(image, "image", "LoadImage")
        if bool(crop) != bool(motion):
            raise ValueError("LTX guide crop requires added motion frames")
        return sampled_id, joined, follow(guided, "latent"), (loader, model, conditioning), motion, separation

    final_id, final_join, base_id, binding, motion, _ = sampling_stage(decode)
    first_id, first_join = final_id, final_join
    stage_scale = 1
    if graph[base_id]["class_type"] == "LTXVLatentUpsampler":
        upscale = graph[base_id]["inputs"]
        follow(upscale, "upscale_model", "LatentUpscaleModelLoader")
        first_id, first_join, base_id, first_binding, first_motion, prior = sampling_stage(upscale)
        if follow(final_join, "audio_latent", "LTXVSeparateAVLatent", socket=1) != prior or follow(upscale, "vae") != video_vae:
            raise ValueError("LTX second pass must refine the first pass")
        if first_id == final_id or first_binding != binding or first_motion != motion:
            raise ValueError("LTX refinement must retain the approved images, model, and prompt")
        stage_scale = 2
    motion_video = None
    if graph[base_id]["class_type"] == "VAEEncodeTiled":
        base = require_kind(base_id, "VAEEncodeTiled")
        if motion or follow(base, "vae") != video_vae or any(base.get(key) != value for key, value in MOTION_ENCODE.items()):
            raise ValueError("Motion refinement must use the approved video VAE with one continuous input")
        components = require_kind(follow(base, "pixels", "GetVideoComponents"), "GetVideoComponents")
        video_loader = follow(components, "video", "LoadVideo")
        motion_video = graph[video_loader]["inputs"].get("file")
        if not isinstance(motion_video, str):
            raise ValueError("Expected a bound motion guide")
        for rank, sampler in enumerate(dict.fromkeys((first_id, final_id))):
            sigmas = require_kind(follow(graph[sampler]["inputs"], "sigmas", "ManualSigmas"), "ManualSigmas")
            if sigmas.get("sigmas") != MOTION_SIGMAS[rank]:
                raise ValueError("Motion refinement must use the approved low-noise schedules")
    else:
        base = require_kind(base_id, "EmptyLTXVLatentVideo")
        video_loader = None
    if {key for key in active if graph[key]["class_type"] == "LoadVideo"} != (
        {video_loader} if video_loader is not None else set()
    ):
        raise ValueError("An unbound motion video cannot reach generation")
    audio_id = follow(first_join, "audio_latent")
    voice_file = None
    if graph[audio_id]["class_type"] == "SetLatentNoiseMask":
        masked = require_kind(audio_id, "SetLatentNoiseMask")
        mask = require_kind(follow(masked, "mask", "SolidMask"), "SolidMask")
        if mask != {"value": 0.0, "width": 1, "height": 1}:
            raise ValueError("The source dialogue latent must be frozen")
        audio = require_kind(follow(masked, "samples", "LTXVAudioVAEEncode"), "LTXVAudioVAEEncode")
        audio_loader = follow(audio, "audio", "LoadAudio")
        if {key for key in active if graph[key]["class_type"] == "LoadAudio"} != {audio_loader}:
            raise ValueError("The approved path must use one frozen dialogue file")
        voice_file = graph[audio_loader]["inputs"].get("audio")
        if not isinstance(voice_file, str):
            raise ValueError("Expected a bound dialogue file")
    else:
        audio = require_kind(audio_id, "LTXVEmptyLatentAudio")
        if any(graph[key]["class_type"] == "LoadAudio" for key in active):
            raise ValueError("An unbound audio input cannot reach LTX generation")
    follow(audio, "audio_vae", "VAELoader")
    loader, _, conditioning = binding
    if motion and ((len(motion) == 2 and not motion[0][0] > motion[1][0])
                   or type(base.get("length")) is not int or motion[0][0] >= base["length"]):
        raise ValueError("Require ordered motion keyframes within the video interval")
    if ({key for key in active if graph[key]["class_type"] == "LoadImage"} != {loader, *(key for _, key in motion)}
            or {key for key in active if graph[key]["class_type"] == "SamplerCustomAdvanced"} != {first_id, final_id}):
        raise ValueError("LTX must use only its approved image bindings and connected sampling stages")

    if video_spec is not None:
        if motion_video is None:
            width, height = base.get("width"), base.get("height")
            integers = [width, height, base.get("length"), base.get("batch_size")]
        else:
            width, height = (288, 512)
            integers = [width, height, video_spec.frames, 1]
        rates = [graph[conditioning]["inputs"].get("frame_rate"), create.get("fps")]
        if voice_file is None:
            if (type(audio.get("frames_number")) is not int or type(audio.get("batch_size")) is not int
                    or (audio["frames_number"], audio["batch_size"]) != (video_spec.frames, 1)):
                raise VideoSpecMismatch("LTX empty audio differs from the approved video specification")
            rates.append(audio.get("frame_rate"))
        if (any(type(value) is not int for value in integers) or width < 64 or height < 64 or width % 32 or height % 32
                or (width * stage_scale, height * stage_scale, *integers[2:]) != (
                    video_spec.width, video_spec.height, video_spec.frames, 1)
                or (video_spec.frames - 1) % 8 or any(type(rate) not in (float, int) or rate != video_spec.fps for rate in rates)
                or (save.get("format"), save.get("format.codec")) != ("mp4", "h264")):
            raise VideoSpecMismatch("LTX graph differs from the approved video specification")
    images = [(frame, graph[key]["inputs"].get("image")) for frame, key in [(0, loader), *reversed(motion)]]
    return images, voice_file, motion_video
