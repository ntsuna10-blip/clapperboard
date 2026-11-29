"""Native H3 Flex graph and immutable story-route constraints."""
from hashlib import sha256
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


MODEL = "pika-h3-flex"
PORT = 18718
VERSION = "0.46.0"
SESSION = "LS4-pika-h3-flex-runtime-v1"
RESERVATION_MIB = 9000
TIMEOUT = 900
SEED = 20261119
MODES = {"fl2va": 2, "ref2va": 4}
MAX_REFERENCE_IMAGES = 6
PROMPT_NODE = "6"
OUTPUT_NODE = "15"
CLASSES = {"fl2va": "MiniMaxH3ImageToVideo", "ref2va": "MiniMaxH3ReferenceToVideo"}
IMAGE_NAME = re.compile(r"ls4-pika-([a-f0-9]{64})\.png")
REF_FIELDS = ("subject_definitions", "summary", "retention_analysis", "detailed_description",
              "overall_soundscape", "non_diegetic_music")
FL_FIELDS = ("integrated_multimodal_description", "overall_soundscape", "non_diegetic_music")
MODELS = {
    "video_vae": "minimax_h3_video_vae_int8_convrot.safetensors",
    "audio_vae": "minimax_h3_audio_vae_fp32.safetensors",
    "encoder": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
}
SIGMAS = "1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0"


class StoryVideoRoute(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: Literal["pika-h3-flex"]
    mode: Literal["fl2va", "ref2va"]
    prompt: str = Field(min_length=1, max_length=8000)
    resolution: Literal["576x1024"] | None = None
    reference_assets: list[Annotated[str, Field(pattern=r"^[CLP]\d{2}$")]] | None = Field(
        default=None, min_length=1, max_length=5, exclude_if=lambda value: value is None)
    prompt_format_id: Literal["h3-flex-fl2va-v1", "h3-flex-ref2va-v1"] | None = None
    prompt_preview_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None

    @model_validator(mode="after")
    def check_preview_binding(self):
        if self.reference_assets is not None and (
                self.mode != "ref2va" or self.reference_assets != sorted(set(self.reference_assets))):
            raise ValueError("H3 Ref2VA 素材槽須依序排列，且各自唯一。")
        if (self.prompt_format_id is None) != (self.prompt_preview_sha256 is None):
            raise ValueError("提示詞格式與預覽雜湊須一併提供。")
        if self.prompt_format_id and self.prompt_format_id != f"h3-flex-{self.mode}-v1":
            raise ValueError("提示詞格式與 H3 模式不符。")
        return self


MIN_NATIVE_INPUT = 96  # H3 renders at least 4 s; shorter shots keep the opening frames (video_conform).


def native_length(frames):
    if not 2 <= frames <= 360:
        raise ValueError("H3 分鏡需為 15 秒內、24 fps 的單鏡。")
    return 5 + (max(frames, MIN_NATIVE_INPUT) + 11) // 17 * 17


def reference_slots(mode, shot_number, reference_assets=None):
    start = f"shot-{shot_number:02}-start"
    if mode == "ref2va":
        return (*(reference_assets or ("C01", "L01", "P01")), start)
    return start, f"shot-{shot_number:02}-end"


def validate_prompt(mode, prompt, frames):
    sections = tuple(re.findall(r"^([a-z_]+):$", prompt, re.MULTILINE))
    if sections != (REF_FIELDS if mode == "ref2va" else FL_FIELDS):
        raise ValueError("提示詞段落與 H3 模式不符。")
    if mode == "fl2va":
        timing = re.findall(r"the (\d+\.\d{2})-second mark", prompt.splitlines()[0])
        if timing != ["0.00", f"{(frames - 1) / 24:.2f}"]:
            raise ValueError("提示詞首尾時間與 H3 原生格數不符。")


def reservation_for(route):
    if route.get("resolution") != "576x1024":
        return RESERVATION_MIB
    # The 124-frame LS5 trial used a sampled maximum of 9,338 MiB above idle.
    return 9_800 if route["native_frames"] <= 124 else 10_000


def freeze_video_route(trial, choice):
    if (trial["fps"], trial["aspect_ratio"]) != (24, "9:16"):
        raise ValueError("目前的 H3 工作流需使用 24 fps 的直式分鏡。")
    shot = trial["shot"]
    delivery = shot["end_frame"] - shot["start_frame"]
    native = native_length(delivery)
    validate_prompt(choice.mode, choice.prompt, native)
    slots = list(reference_slots(choice.mode, trial["number"], choice.reference_assets))
    if any(trial["assets"].get(slot, {}).get("asset", {}).get("media_type") != "image/png" for slot in slots):
        raise ValueError("請在對應的鏡頭欄位選用已採用的 PNG 參考圖。")
    width, height = (576, 1024) if choice.resolution else (288, 512)
    return {**choice.model_dump(exclude_none=True), "prompt_sha256": sha256(choice.prompt.encode()).hexdigest(), "slots": slots,
            "native_frames": native, "delivery_frames": delivery, "width": width, "height": height, "fps": 24, "seed": SEED}


def image_filename(digest):
    return f"ls4-pika-{digest}.png"


def story_graph(route, assets, operation, *, dialogue_sha256=None):
    images = [image_filename(assets[slot]["asset"]["sha256"]) for slot in route["slots"]]
    return api_graph(route["mode"], images, operation, route["prompt"], route["native_frames"],
                     fps=float(route["fps"]), width=route["width"], height=route["height"],
                     filename_prefix=f"ls4-story-h3-{route['mode']}-{operation}", dialogue_sha256=dialogue_sha256)


def image_bindings(graph, output_node):
    if output_node != OUTPUT_NODE:
        raise ValueError("H3 output must use the approved SaveVideo node")
    cond = graph[PROMPT_NODE]
    values = cond["inputs"]
    if cond["class_type"] == CLASSES["fl2va"]:
        positions = [(0, "first_frame"), (values["length"] - 1, "last_frame")]
    elif cond["class_type"] == CLASSES["ref2va"]:
        ports = {name for name in values if name.startswith("ref_images.")}
        positions = [(index, f"ref_images.ref_image_{index}") for index in range(len(ports))]
        if not 2 <= len(ports) <= MAX_REFERENCE_IMAGES or ports != {port for _, port in positions}:
            raise ValueError("Invalid native H3 image ports")
    else:
        raise ValueError("Unsupported native H3 mode")
    result = []
    for position, slot in positions:
        node, port = values[slot]
        loader = graph[node]
        filename = loader["inputs"]["image"]
        match = IMAGE_NAME.fullmatch(filename)
        if type(port) is not int or port != 0 or loader["class_type"] != "LoadImage" or not match:
            raise ValueError("H3 image does not bind an approved SHA-256 filename")
        result.append((position, filename, match[1]))
    return result


def expand_reference_schema(schema):
    optional = dict(schema["optional"])
    kind, config = optional.pop("ref_images")
    template = config["template"]
    if kind != "COMFY_AUTOGROW_V3" or template["prefix"] != "ref_image_" or template["max"] < MODES["ref2va"]:
        raise ValueError("The installed H3 reference input schema changed")
    field = template["input"]["required"]["ref_image"]
    for index in range(min(MAX_REFERENCE_IMAGES, template["max"])):
        optional[f"ref_images.ref_image_{index}"] = field
    if "ref_audios" in optional:
        kind, config = optional.pop("ref_audios")
        audio = config["template"]
        if kind != "COMFY_AUTOGROW_V3" or audio["prefix"] != "ref_audio_" or audio["max"] < 1:
            raise ValueError("The installed H3 audio reference input schema changed")
        optional["ref_audios.ref_audio_0"] = audio["input"]["required"]["ref_audio"]
    return {**schema, "optional": optional}


def api_graph(mode, images, operation, prompt, frames, *, fps=24, width=288, height=512,
              filename_prefix=None, dialogue_sha256=None):
    if not ((mode == "fl2va" and len(images) == MODES["fl2va"])
            or (mode == "ref2va" and 2 <= len(images) <= MAX_REFERENCE_IMAGES)):
        raise ValueError("Incorrect H3 reference count")
    if dialogue_sha256 is not None and (mode != "ref2va" or not re.fullmatch(r"[a-f0-9]{64}", dialogue_sha256)):
        raise ValueError("H3 dialogue requires Ref2VA and a frozen audio digest")
    graph = {}

    def node(identifier, kind, **inputs):
        graph[str(identifier)] = {"class_type": kind, "inputs": inputs}
        return [str(identifier), 0]

    vae = node(1, "VAELoader", vae_name=MODELS["video_vae"])
    audio = node(2, "VAELoader", vae_name=MODELS["audio_vae"])
    unet = node(3, "UNETLoader", unet_name=f"minimax_h3_{mode}_pruned_int8_convrot.safetensors",
                weight_dtype="default")
    clip = node(4, "CLIPLoader", clip_name=MODELS["encoder"], type="minimax", device="default")
    model = node(5, "LoraLoaderModelOnly", model=unet, lora_name=f"pika_h3_flex_{mode}_v1_bf16.safetensors",
                 strength_model=1.0)
    refs = [node(index, "LoadImage", image=name) for index, name in enumerate(images, 20)]
    common = dict(clip=clip, vae=vae, prompt=prompt, width=width, height=height, length=frames)
    if mode == "ref2va":
        references = {f"ref_images.ref_image_{index}": ref for index, ref in enumerate(refs)}
        if dialogue_sha256 is not None:
            references["ref_audios.ref_audio_0"] = node(30, "LoadAudio", audio=f"ls4-a2v-{dialogue_sha256}.wav")
        cond = node(6, "MiniMaxH3ReferenceToVideo", **common, audio_vae=audio, ref_image_size="match", **references)
    else:
        cond = node(6, "MiniMaxH3ImageToVideo", **common, first_frame=refs[0], last_frame=refs[1])
    guide = node(7, "BasicGuider", model=model, conditioning=cond)
    noise = node(8, "RandomNoise", noise_seed=SEED)
    sampler = node(9, "KSamplerSelect", sampler_name="lcm")
    sigmas = node(10, "ManualSigmas", sigmas=SIGMAS)
    latent = node(11, "SamplerCustomAdvanced", noise=noise, guider=guide, sampler=sampler, sigmas=sigmas,
                  latent_image=["6", 1])
    picture = node(12, "VAEDecode", samples=latent, vae=vae)
    sound = node(13, "VAEDecodeAudio", samples=latent, vae=audio)
    video = node(14, "CreateVideo", images=picture, audio=sound, fps=fps, color_space="sRGB", codec="none")
    node(15, "SaveVideo", video=video, filename_prefix=filename_prefix or f"ls4-pika-{mode}-{operation}", format="mp4",
         **{"format.codec": "h264"})
    return graph


def fasth3_ref2va_graph(images, operation, prompt, frames, *, fps=24, width=576, height=1024,
                        filename_prefix=None, dialogue_sha256=None, steps=8):
    """Native ComfyUI 0.46.0 FastH3 OmniRef 8-step graph (zero custom nodes, A/B verified on RTX 5070 12GB)."""
    graph = api_graph(
        "ref2va", images, operation, prompt, frames,
        fps=fps, width=width, height=height,
        filename_prefix=filename_prefix or f"ls5-fasth3-ref2va-{operation}",
        dialogue_sha256=dialogue_sha256,
    )
    graph["3"]["inputs"]["unet_name"] = "fasth3_omniref_8step_pruned_int8_convrot.safetensors"
    graph.pop("5", None)
    graph["7"]["inputs"]["model"] = ["3", 0]
    graph["9"]["inputs"]["sampler_name"] = "euler"
    graph["10"] = {
        "class_type": "BasicScheduler",
        "inputs": {"model": ["3", 0], "scheduler": "simple", "steps": int(steps), "denoise": 1.0},
    }
    return graph
