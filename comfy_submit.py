"""Dispatch one explicitly approved LS4 video node to a local ComfyUI service."""
import argparse
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
from math import isfinite
import os
from pathlib import Path
import re
from sqlite3 import OperationalError
from stat import S_ISDIR, S_ISREG
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, UUID4, field_validator

import comfy_h3
from comfy_identity import WEIGHTS, verify_identity
from comfy_ltx import (
    VideoSpecMismatch, add_dialogue_guide, add_motion_guides, add_motion_video, ltx_image_bindings, read_ltx_prompt,
)
from comfy_reconcile import ComfyReadback, MAX_RESPONSE, canonical_id, json_sha256
from dispatch import DispatchWorker, Observation
from episode_assets import ImageGeneration, has_image_generation
from episode_audio import complete_track
from episode_image_nodes import generated_image_output, image_pin_matches
from episode_library import plain_entry
from gpu_guard import GPUResourceGuard, quiet_hours
from host_admission import prompt_headers
from job_queue import COMFY_IMAGE_NAMESPACE, EPISODE_SOURCE, LOCAL_PLAN_NAMESPACE, JobQueue
from receipts import DEFAULT_DATA_DIR
from reference_image import MAX_BYTES, STORY_KEYFRAME_MAX_BYTES
from styles import video_prompt_suffix


Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
POSITIVE_PORTS = {"KSampler": "positive", "KSamplerAdvanced": "positive", "SamplerCustom": "positive",
                  "CFGGuider": "positive", "BasicGuider": "conditioning"}
NUMERIC_SAMPLING_INPUTS = ("seed", "noise_seed", "steps", "cfg", "denoise", "start_at_step", "end_at_step")
UNBOUND_START_IMAGE = "__BIND_APPROVED_LS4_COMFY_KEYFRAME__"
START_IMAGE_NAME = re.compile(r"ls4-i2v-([a-f0-9]{64})\.png")
DIALOGUE_GUIDE_NAME = re.compile(r"ls4-a2v-([a-f0-9]{64})\.wav")
MOTION_GUIDE_NAME = re.compile(r"ls4-v2v-([a-f0-9]{64})\.mp4")
MAX_START_IMAGE_BYTES = STORY_KEYFRAME_MAX_BYTES
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000


class VideoSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    width: int = Field(ge=16, le=1920)
    height: int = Field(ge=16, le=1920)
    fps: int = Field(ge=1, le=60)
    frames: int = Field(ge=1, le=2400)


class ReuseContext(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    rights_scope: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    story_revision_sha256: Digest
    model_manifest_sha256: Digest
    runtime_manifest_sha256: Digest
    seed_node_id: str = Field(min_length=1, max_length=128)
    seed_input: Literal["seed", "noise_seed"]
    seed: int = Field(ge=0, le=2**64 - 1)


class StartImageGeneration(ImageGeneration):
    sha256: Digest


class MotionKeyframe(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    frame: int = Field(ge=8, le=2399, multiple_of=8)
    generation: StartImageGeneration


class DialogueGuide(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    track_operation_id: UUID4
    sha256: Digest


class MotionVideoGuide(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    role: Literal["AUXILIARY_COMFY_GUIDANCE_ONLY"]
    shot: Literal[11, 15]
    width: Literal[288]
    height: Literal[512]
    fps: Literal[24]
    frames: Literal[73, 121]
    source_p01_sha256: Digest
    source_blend_sha256: Digest
    sequence_sha256: Digest | None = Field(default=None, exclude_if=lambda value: value is None)
    sha256: Digest


class LocalApproval(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation_id: UUID4
    node_id: UUID4
    plan_sha256: Digest
    graph_sha256: Digest
    input_sha256s: Annotated[dict[Literal["shots", "camera", "image"], Digest], Field(min_length=1)]
    shot_number: int = Field(ge=1, le=10000)
    prompt_node_id: str = Field(min_length=1, max_length=128)
    output_node_id: str = Field(min_length=1, max_length=128)
    video_spec: VideoSpec
    port: int = Field(ge=1, le=65535)
    comfyui_version: str = Field(pattern=r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")
    requested_mib: int = Field(ge=1)
    timeout_seconds: int = Field(ge=1, le=86400)
    approval_ref: str = Field(min_length=1, max_length=200)
    reuse_context: ReuseContext | None = None
    start_image_generation: StartImageGeneration | None = Field(default=None, exclude_if=lambda value: value is None)
    motion_keyframes: list[MotionKeyframe] = Field(default_factory=list, max_length=2, exclude_if=lambda value: not value)
    dialogue_guide: DialogueGuide | None = Field(default=None, exclude_if=lambda value: value is None)
    motion_video: MotionVideoGuide | None = Field(default=None, exclude_if=lambda value: value is None)
    prompt_profile: Literal["ltx25-i2v-probe-v1", "ltx25-i2v-episode-v1", "ltx25-i2v-episode-v2"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )

    @field_validator("input_sha256s")
    @classmethod
    def require_shots(cls, value):
        if "shots" not in value:
            raise ValueError("Video approval requires a storyboard digest")
        return value


class BrowserDispatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0, le=2**53 - 1)
    attempt: int = Field(ge=1, le=2**53 - 1)


def read_local(path, maximum):
    with path.open("rb") as stream:
        content = stream.read(maximum + 1)
    if len(content) > maximum:
        raise ValueError("Approval or graph exceeds its size limit")
    return content


def graph_dependencies(graph, output_node_id):
    pending = [output_node_id]
    visited = set()
    while pending:
        identifier = pending.pop()
        if identifier in visited:
            continue
        visited.add(identifier)
        for value in graph[identifier]["inputs"].values():
            if (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
                    and type(value[1]) is int and value[0] in graph):
                pending.append(value[0])
    return visited


def graph_weights(graph, output_node_id):
    weights = set()
    for node_id in graph_dependencies(graph, output_node_id):
        node = graph[node_id]
        if node["class_type"].startswith(("Load", "DiffusersLoader")):
            raise ValueError("External file and directory loaders are outside this reusable text-video contract")
        for value in node["inputs"].values():
            if isinstance(value, str):
                if "embedding:" in value.lower():
                    raise ValueError("Text embeddings are outside this reusable text-video contract")
                if Path(value).suffix.lower() in WEIGHTS:
                    weights.add(value)
    return weights


def approved_prompt(approval, shot_list, *, prompt_suffix=""):
    if not isinstance(shot_list, bytes) or sha256(shot_list).hexdigest() != approval.input_sha256s["shots"]:
        return None
    try:
        slate = json.loads(shot_list)
        matching = [shot for shot in slate["shots"]
                    if type(shot["number"]) is int and shot["number"] == approval.shot_number]
        if len(matching) == 1 and isinstance(matching[0]["prompt"], str) and matching[0]["prompt"].strip():
            shot = matching[0]
            prompt = shot["prompt"]
            if approval.prompt_profile == "ltx25-i2v-probe-v1" and approval.video_spec.frames != 17:
                return None
            if approval.prompt_profile in {"ltx25-i2v-episode-v1", "ltx25-i2v-episode-v2"}:
                length = shot["end_frame"] - shot["start_frame"]
                if not length <= approval.video_spec.frames < length + 8:
                    return None
            if approval.prompt_profile is not None:
                prompt = read_ltx_prompt(approval.prompt_profile, slate["source_sha256"], approval.shot_number)
            return prompt + ("\n\n" + prompt_suffix if prompt_suffix else "")
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        pass
    return None


def uses_approved_shot(graph, approval, shot_list, *, prompt_suffix=""):
    prompt = approved_prompt(approval, shot_list, prompt_suffix=prompt_suffix)
    if prompt is None:
        return False
    try:
        encoder = graph[approval.prompt_node_id]
        if (encoder["class_type"] != "CLIPTextEncode"
                or encoder["inputs"].get("text") != prompt or graph[approval.output_node_id]["class_type"] != "SaveVideo"):
            return False
        visited = graph_dependencies(graph, approval.output_node_id)
        if approval.reuse_context is not None:
            spec = approval.reuse_context
            seed = graph[spec.seed_node_id]["inputs"][spec.seed_input]
            if spec.seed_node_id not in visited or type(seed) is not int or seed != spec.seed:
                return False
        return approval.prompt_node_id in visited and approval.output_node_id != approval.prompt_node_id
    except (KeyError, TypeError, ValueError, RecursionError):
        return False


def wan_start_image(graph, output_node, *, prompt_node=None, video_spec=None):
    active = graph_dependencies(graph, output_node)
    loaders = [key for key in active if graph[key]["class_type"] == "LoadImage"]
    conditioned = [key for key in active if graph[key]["class_type"] in {"Wan22ImageToVideoLatent", "WanImageToVideo"}
                   and "start_image" in graph[key]["inputs"]]
    if not loaders and not conditioned:
        return None
    if len(loaders) != 1 or len(conditioned) != 1:
        raise ValueError("Expected one approved Wan start image")

    conditioned_id = conditioned[0]
    conditioned_kind = graph[conditioned_id]["class_type"]
    separate_conditioning = conditioned_kind == "WanImageToVideo"

    def follow(identifier, kind, port):
        node = graph[identifier]
        link = node["inputs"].get(port)
        if (node["class_type"] != kind or not isinstance(link, list) or len(link) != 2
                or not isinstance(link[0], str) or link[0] not in active or type(link[1]) is not int):
            raise ValueError("Expected a direct Wan image-to-video path")
        expected_port = 2 if separate_conditioning and port == "latent_image" and link[0] == conditioned_id else 0
        if link[1] != expected_port:
            raise ValueError("Wan output socket does not match the approved path")
        return link[0]

    video = follow(output_node, "SaveVideo", "video")
    decoder = follow(video, "CreateVideo", "images")
    sampler = follow(decoder, "VAEDecode", "samples")
    stages = []
    if graph[sampler]["class_type"] == "KSampler":
        latent = follow(sampler, "KSampler", "latent_image")
    else:
        latent = sampler
        while graph[latent]["class_type"] == "KSamplerAdvanced":
            if len(stages) == 3:
                raise ValueError("Expected at most three sequential Wan sampling stages")
            stages.append(graph[latent]["inputs"])
            latent = follow(latent, "KSamplerAdvanced", "latent_image")
        validate_wan_sampling_stages(stages[::-1])
    if separate_conditioning:
        if len(stages) < 2 or any(stages[0][name] != [conditioned_id, port]
                                  or type(stages[0][name][1]) is not int
                                  for name, port in (("positive", 0), ("negative", 1))):
            raise ValueError("Every Wan stage must use image-conditioned inputs")
        positive = graph[conditioned_id]["inputs"].get("positive")
    else:
        positive = stages[0]["positive"] if stages else None
    if stages and prompt_node is not None and (positive != [prompt_node, 0] or type(positive[1]) is not int):
        raise ValueError("Wan sampling stages must use the approved positive prompt")
    loader = follow(latent, conditioned_kind, "start_image")
    if loader != loaders[0] or latent != conditioned_id:
        raise ValueError("Start image is outside the approved Wan path")
    filename = graph[loader]["inputs"].get("image")
    match = START_IMAGE_NAME.fullmatch(filename) if isinstance(filename, str) else None
    if match is None:
        raise ValueError("Start image filename must bind its complete SHA-256")
    if video_spec is not None:
        inputs = graph[conditioned_id]["inputs"]
        actual = tuple(inputs.get(name) for name in ("width", "height", "length", "batch_size"))
        expected = (video_spec.width, video_spec.height, video_spec.frames, 1)
        fps = graph[video]["inputs"].get("fps")
        save = graph[output_node]["inputs"]
        stride = 16 if separate_conditioning else 32
        if (actual != expected or any(type(value) is not int for value in actual)
                or type(fps) not in (int, float) or fps != video_spec.fps
                or video_spec.width % stride or video_spec.height % stride or (video_spec.frames - 1) % 4
                or (save.get("format"), save.get("format.codec")) != ("mp4", "h264")):
            raise VideoSpecMismatch("Wan graph differs from the approved video specification")
    return filename, match[1]


def video_input_bindings(graph, output_node, *, prompt_node=None, video_spec=None, allow_unbound=False):
    active = graph_dependencies(graph, output_node)
    if any(graph[node]["class_type"] in comfy_h3.CLASSES.values() for node in active):
        cond = graph[comfy_h3.PROMPT_NODE]["inputs"]
        audio = cond.get("ref_audios.ref_audio_0")
        voice = None
        if audio is not None:
            key, port = audio
            node = graph[key]
            name = node["inputs"]["audio"]
            match = DIALOGUE_GUIDE_NAME.fullmatch(name)
            if key not in active or node["class_type"] != "LoadAudio" or type(port) is not int or port != 0 or match is None:
                raise ValueError("H3 reference audio does not bind a verified local WAV")
            voice = name, match[1]
        return comfy_h3.image_bindings(graph, output_node), voice, None
    if any(graph[node]["class_type"] == "LTXVImgToVideoInplace" for node in active):
        images = []
        bindings, voice, motion = ltx_image_bindings(graph, active, output_node, prompt_node=prompt_node, video_spec=video_spec)
        for frame, filename in bindings:
            if frame == 0 and allow_unbound and filename == UNBOUND_START_IMAGE:
                images.append((frame, filename, None))
                continue
            match = START_IMAGE_NAME.fullmatch(filename) if isinstance(filename, str) else None
            if match is None:
                raise ValueError("Every LTX input image filename must bind its complete SHA-256")
            images.append((frame, filename, match[1]))
        def file_binding(name, pattern):
            if name is None:
                return None
            match = pattern.fullmatch(name)
            if match is None:
                raise ValueError("The media guide filename must bind its complete SHA-256")
            return name, match[1]

        return images, file_binding(voice, DIALOGUE_GUIDE_NAME), file_binding(motion, MOTION_GUIDE_NAME)
    image = wan_start_image(graph, output_node, prompt_node=prompt_node, video_spec=video_spec)
    return ([(0, *image)] if image else []), None, None


def video_images(graph, output_node, **options):
    return video_input_bindings(graph, output_node, **options)[0]


def video_media_files(graph, output_node):
    images, voice, motion = video_input_bindings(graph, output_node)
    files = [(filename, digest, "image/png") for _, filename, digest in images]
    if voice is not None:
        files.append((*voice, "audio/wav"))
    if motion is not None:
        files.append((*motion, "video/mp4"))
    return files


def valid_media_header(body, media_type):
    if media_type == "audio/wav":
        return body.startswith(b"RIFF") and body[8:12] == b"WAVE"
    if media_type == "video/mp4":
        return body[4:8] == b"ftyp"
    return body.startswith({"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}[media_type])


def video_start_image(graph, output_node, **options):
    images = video_images(graph, output_node, **options)
    return images[0][1:] if images else None


def validate_wan_sampling_stages(stages):
    if not stages:
        raise ValueError("Expected a native Wan sampler")
    first = stages[0]
    steps = first.get("steps")
    seed = first.get("noise_seed")
    shared = ("steps", "noise_seed", "scheduler", "positive", "negative")
    if (type(steps) is not int or not 1 <= steps <= 10000
            or type(seed) is not int or not 0 <= seed < 2**64
            or any(first.get(name) is None for name in shared)):
        raise ValueError("Missing schedule or conditioning for staged Wan sampling")
    next_step = 0
    for index, stage in enumerate(stages):
        start, end = stage.get("start_at_step"), stage.get("end_at_step")
        expected_noise = "enable" if index == 0 else "disable"
        expected_leftover = "disable" if index == len(stages) - 1 else "enable"
        if (type(start) is not int or type(end) is not int or not (start == next_step < end <= steps)
                or stage.get("add_noise") != expected_noise
                or stage.get("return_with_leftover_noise") != expected_leftover
                or any(stage.get(name) != first[name] for name in shared)):
            raise ValueError("Wan sampling stages must share conditioning and cover one continuous schedule")
        next_step = end
    if next_step != steps:
        raise ValueError("The last Wan sampling stage must complete the schedule")


def check_node_inputs(graph, inputs, schema):
    known = set()

    def check(branch, prefix="", depth=0):
        if depth > 8:
            return "NODE_INPUT_MISMATCH"
        required = branch.get("required", {})
        optional = branch.get("optional", {})
        for key, param in {**optional, **required}.items():
            field = prefix + key
            if isinstance(param, (list, tuple)) and param and param[0] == "COMFY_AUTOGROW_V3":
                template = param[1].get("template") if len(param) > 1 and isinstance(param[1], dict) else None
                if not isinstance(template, dict) or not isinstance(template.get("prefix"), str):
                    return "NODE_INPUT_MISMATCH"
                spec = template
                expanded = [name for name in inputs if name.startswith(field + ".")]
                if not expanded and key not in required:
                    continue
                maximum = spec.get("max", 0)
                minimum = spec.get("min", 1)
                if type(maximum) is not int or type(minimum) is not int or not minimum <= len(expanded) <= maximum:
                    return "NODE_INPUT_MISMATCH"
                if set(expanded) != {f'{field}.{spec["prefix"]}{i}' for i in range(len(expanded))}:
                    return "NODE_INPUT_MISMATCH"
                for name in expanded:
                    value = inputs[name]
                    if not isinstance(value, list) or len(value) != 2 or not isinstance(value[0], str) or (
                            value[0] not in graph or type(value[1]) is not int or value[1] < 0):
                        return "NODE_INPUT_MISMATCH"
                known.update(expanded)
                continue
            if field not in inputs:
                if key in required:
                    return "NODE_INPUT_MISMATCH"
                continue
            known.add(field)
            value = inputs[field]
            if not isinstance(param, (list, tuple)) or not param:
                return "NODE_INPUT_MISMATCH"
            choice = param[0]
            attributes = param[1] if len(param) > 1 and isinstance(param[1], dict) else {}
            if choice == "COMFY_DYNAMICCOMBO_V3":
                option = next((item for item in attributes.get("options", []) if item["key"] == value), None)
                if option is None:
                    return "MODEL_OR_OPTION_UNAVAILABLE"
                if reason := check(option.get("inputs", {}), field + ".", depth + 1):
                    return reason
            else:
                options = choice if isinstance(choice, list) else attributes.get("options") if choice == "COMBO" else None
                linked = (isinstance(value, list) and len(value) == 2
                          and isinstance(value[0], str) and type(value[1]) is int and value[0] in graph)
                if not linked and isinstance(options, list) and value not in options:
                    return "MODEL_OR_OPTION_UNAVAILABLE"
        return None

    return check(schema) or ("NODE_INPUT_MISMATCH" if inputs.keys() != known else None)


def start_image_write_locked(path):
    if os.name != "nt":
        return False
    import pywintypes
    import win32con
    import win32file

    if (not path.is_absolute() or any(plain_entry(parent, S_ISDIR) is None for parent in path.parents)
            or plain_entry(path, S_ISREG) is None):
        return False
    sharing = win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE | win32con.FILE_SHARE_DELETE
    for access in (win32con.GENERIC_WRITE, win32con.DELETE):
        try:
            handle = win32file.CreateFile(str(path), access, sharing, None,
                                          win32con.OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, None)
        except pywintypes.error as error:
            if error.winerror != 32:  # ERROR_SHARING_VIOLATION
                return False
        else:
            handle.Close()
            return False
    return True


class ComfySubmission(ComfyReadback):
    capabilities = frozenset({"video"})

    def __init__(self, approval, graph, connection, clock, *, h3_source=None):
        super().__init__(approval.model_dump(mode="json"))
        self.graph = graph
        self.connection = connection
        self.clock = clock
        self.local_block_reason = None
        self.input_dir = None
        self.h3_source = h3_source

    def authorize(self, job_id, snapshot, node):
        if snapshot.get("composition_binding"):
            return None
        if (job_id, node["id"], snapshot["plan_sha256"]) == (
            self.approval["operation_id"], self.approval["node_id"], self.approval["plan_sha256"],
        ):
            return self.approval
        return None

    def check_service(self):
        stats = self.get(self.connection, "/system_stats")
        if stats["system"]["comfyui_version"] != self.approval["comfyui_version"]:
            return "PROVIDER_VERSION_MISMATCH"
        argv = stats["system"].get("argv", [])
        self.input_dir = None
        if isinstance(argv, list) and argv.count("--input-directory") == 1:
            position = argv.index("--input-directory") + 1
            if position < len(argv) and isinstance(argv[position], str):
                self.input_dir = Path(argv[position])
        if self.h3_source is not None:
            from development.pika_h3_runtime import check_runtime

            if reason := check_runtime(stats, self.input_dir, self.approval["port"]):
                return reason
        queue = self.get(self.connection, "/queue")
        if queue.get("queue_pending") != [] or queue.get("queue_running") != []:
            return "PROVIDER_QUEUE_BUSY_OR_UNAVAILABLE"
        return None

    def check_start_image_lock(self):
        for filename, _, _ in video_media_files(self.graph, self.approval["output_node_id"]):
            if self.input_dir is None or not start_image_write_locked(self.input_dir / filename):
                return "START_IMAGE_LOCK_UNAVAILABLE"
        return None

    def check_start_image(self):
        for filename, digest, media_type in video_media_files(self.graph, self.approval["output_node_id"]):
            maximum = MAX_START_IMAGE_BYTES if media_type == "image/png" else MAX_BYTES
            self.connection.request("GET", f"/view?filename={filename}&type=input", headers={"Accept": media_type})
            with self.connection.getresponse() as response:
                accepted_types = {media_type, "audio/x-wav"} if media_type == "audio/wav" else {media_type}
                if response.status != 200 or response.headers.get_content_type() not in accepted_types:
                    return "START_IMAGE_UNAVAILABLE"
                body = response.read(maximum + 1)
            if (not valid_media_header(body, media_type) or len(body) > maximum
                    or sha256(body).hexdigest() != digest):
                return "START_IMAGE_UNAVAILABLE"
        return None

    def preflight(self):
        reason = self.check_service()
        if reason is not None:
            return reason
        catalog = {}
        has_output = False
        for identifier, node in self.graph.items():
            name, inputs = node["class_type"], node["inputs"]
            if name not in catalog:
                response = self.get(self.connection, "/object_info/" + quote(name, safe=""))
                catalog[name] = response[name]
            spec = catalog[name]
            module = spec["python_module"]
            if spec.get("api_node") or not (module == "nodes" or module.startswith("comfy_extras.")):
                return "NON_LOCAL_NODE"
            schema = spec["input"]
            if name == comfy_h3.CLASSES["ref2va"]:
                schema = comfy_h3.expand_reference_schema(schema)
            if reason := check_node_inputs(self.graph, inputs, schema):
                return reason
            if identifier == self.approval["output_node_id"]:
                has_output = spec.get("output_node") is True
        return (self.check_start_image_lock() or self.check_start_image()) if has_output else "OUTPUT_NODE_MISSING"

    def submit(self, intent):
        provider_id = intent["provider_job_id"]
        try:
            self.local_block_reason = self.check_service()
            if self.local_block_reason is None and not quiet_hours(self.clock(), self.approval["timeout_seconds"]):
                self.local_block_reason = self.check_start_image_lock() or self.check_start_image()
        except (HTTPException, OSError, KeyError, AttributeError, TypeError, ValueError, RecursionError):
            self.local_block_reason = "PROVIDER_PREFLIGHT_UNAVAILABLE"
        if quiet_hours(self.clock(), self.approval["timeout_seconds"]):
            self.local_block_reason = "QUIET_HOURS_BEFORE_POST"
        if self.local_block_reason is not None:
            return self.pre_post_failure(provider_id)
        if self.h3_source is None:
            return self.post_prompt(provider_id)
        # Serialize this final source check with story/material adoption until the provider accepts the original ID.
        jobs, snapshot = self.h3_source
        sent = False
        try:
            with closing(jobs.connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                if not current_h3_materials(db, snapshot):
                    self.local_block_reason = "STORY_H3_INPUT_STALE"
                elif quiet_hours(self.clock(), self.approval["timeout_seconds"]):
                    self.local_block_reason = "QUIET_HOURS_BEFORE_POST"
                else:
                    sent = True
                    return self.post_prompt(provider_id)
        except (OperationalError, ValueError, TypeError, KeyError):
            if sent:
                return None
            self.local_block_reason = "STORY_H3_INPUT_UNAVAILABLE"
        return self.pre_post_failure(provider_id)

    def pre_post_failure(self, provider_id):
        issue = self.local_block_reason if self.local_block_reason in {"START_IMAGE_UNAVAILABLE", "START_IMAGE_LOCK_UNAVAILABLE"} else None
        return Observation(provider_id, "FAILED", json_sha256({"reason": self.local_block_reason}), issue)

    def post_prompt(self, provider_id):
        try:
            headers = prompt_headers(self.connection)
        except (OSError, HTTPException):
            self.local_block_reason = "HOST_COMFY_UNAVAILABLE"
            return self.pre_post_failure(provider_id)
        try:
            metadata = {"ls4_provider_job_id": provider_id}
            if self.approval["reuse_context"] is not None:
                metadata["ls4_execution_identity"] = json_sha256(self.approval["reuse_context"])
            body = json.dumps({
                "prompt_id": provider_id, "prompt": self.graph,
                "partial_execution_targets": [self.approval["output_node_id"]],
                "extra_data": {"extra_pnginfo": metadata},
            }, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.connection.request("POST", "/prompt", body, headers)
            with self.connection.getresponse() as response:
                if response.status != 200 or response.headers.get_content_type() != "application/json":
                    return None
                payload = response.read(MAX_RESPONSE + 1)
            if len(payload) <= MAX_RESPONSE:
                accepted = json.loads(payload)
                if (isinstance(accepted, dict) and accepted.get("prompt_id") == provider_id
                        and type(accepted.get("number")) is int and accepted.get("node_errors") == {}):
                    return Observation(provider_id, "PROVIDER_QUEUED")
        except (OSError, HTTPException, ValueError, RecursionError):
            pass
        return None


def read_comfy_keyframe(db, generation, episode, shot, bindings, *, motion_mesh=None):
    if db is None or not generation.evidence.startswith("Comfy prompt "):
        return None
    try:
        operation = canonical_id(generation.evidence.removeprefix("Comfy prompt "))
        if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='comfy_reference_candidates_v1'").fetchone() is None:
            return None
        row = db.execute("""
            SELECT approval, image, image_sha256 FROM comfy_reference_candidates_v1
            WHERE operation_id=? AND status='READY_FOR_REVIEW' AND evidence_sha256 IS NOT NULL
        """, (operation,)).fetchone()
        if row is None:
            return None
        approved, image, digest = row
        if digest != generation.sha256 or type(image) is not bytes or sha256(image).hexdigest() != digest:
            return None
        candidate = json.loads(approved)
        if motion_mesh is not None and (candidate.get("guide") or {}).get("source_p01_sha256") != motion_mesh:
            return None
        if (candidate["operation_id"], candidate["source_sha256"], candidate["slot"], candidate["variant"],
                candidate["shot_number"]) != (operation, episode["source_sha256"], "SHOT", "keyframe", shot["number"]):
            return None
        frozen = [(slot, bindings[slot]["operation_id"], bindings[slot]["sha256"], bindings[slot]["media_type"])
                  for slot in shot["references"]]
        used = [(anchor["slot"], anchor["asset_operation_id"], anchor["sha256"], anchor["media_type"])
                for anchor in candidate["shot_anchors"]]
        return image if used == frozen else None
    except (KeyError, TypeError, ValueError):
        return None


def frozen_dialogue_input(db, snapshot, shot, spec):
    from production.episode_foley import RATE, encode_pcm, read_pcm

    track = snapshot.get("dialogue_track")
    available = shot["end_frame"] - shot["start_frame"]
    if not track or not shot["dialogue"] or spec.fps != snapshot["episode"]["plan"]["video"]["fps"] or spec.frames > available + 8:
        raise ValueError("The audio guide needs a spoken shot and its frozen episode track")
    observed, body = complete_track(db, track["operation_id"], snapshot["episode"])
    if observed != track:
        raise ValueError("The frozen dialogue track changed")
    samples_per_frame = RATE // spec.fps
    first = shot["start_frame"] * samples_per_frame
    samples = read_pcm(body)[first:first + min(available, spec.frames) * samples_per_frame]
    samples.extend([0] * (spec.frames * samples_per_frame - len(samples)))
    if not any(samples):
        raise ValueError("The selected dialogue guide is silent")
    voice = encode_pcm(samples)
    return DialogueGuide(track_operation_id=UUID(track["operation_id"]), sha256=sha256(voice).hexdigest()), voice


def graph_blocker(approval, graph, shot_list, *, snapshot=None, db=None):
    if snapshot and snapshot.get("composition_binding"):
        return "COMPOSITION_ALREADY_BOUND"
    if (not isinstance(graph, dict) or not 0 < len(graph) <= 150
            or any(not isinstance(node, dict) or not isinstance(node.get("class_type"), str)
                   or not 0 < len(node["class_type"]) <= 128 or not isinstance(node.get("inputs"), dict)
                   for node in graph.values())
            or json_sha256(graph) != approval.graph_sha256):
        return "GRAPH_MISMATCH"
    if (snapshot or {}).get("story_trial", {}).get("video_route") is not None:
        return story_h3_blocker(approval, graph, shot_list, snapshot, db)
    if any(node["class_type"] in comfy_h3.CLASSES.values() for node in graph.values()):
        return "STORY_H3_ROUTE_REQUIRED"
    if snapshot and snapshot.get("source") == EPISODE_SOURCE:
        shots = snapshot["episode"]["plan"]["shots"]
        shot = next((shot for shot in shots if shot["number"] == approval.shot_number), None)
        bindings = snapshot.get("reference_bindings", {})
        if shot is None or any(not has_image_generation(bindings.get(slot)) for slot in shot["references"]):
            return "REFERENCE_GENERATOR_UNVERIFIED"
    suffix, reason = bound_prompt_suffix(db, snapshot, approval)
    if reason:
        return reason
    if not uses_approved_shot(graph, approval, shot_list, prompt_suffix=suffix):
        return "GRAPH_SHOT_BINDING_MISMATCH"
    try:
        images, voice, motion = video_input_bindings(graph, approval.output_node_id, prompt_node=approval.prompt_node_id,
                                                     video_spec=approval.video_spec)
    except VideoSpecMismatch:
        return "VIDEO_SPEC_MISMATCH"
    except ValueError:
        return "START_IMAGE_BINDING_MISMATCH"
    start_image = images[0][1:] if images else None
    if snapshot and snapshot.get("story_trial"):
        if reason := story_trial_blocker(approval, graph, images, voice, motion, snapshot, db):
            return reason
    image_edge = next((edge for edge in (snapshot or {}).get("workflow", {}).get("edges", ())
                       if edge["target"] == str(approval.node_id) and edge["input"] == "image"), None)
    if image_edge is not None or "image" in approval.input_sha256s:
        if image_edge is None or db is None or snapshot.get("source") != EPISODE_SOURCE:
            return "IMAGE_BINDING_MISMATCH"
        image_node = image_edge["source"]
        record = pinned_local_input(db, snapshot, str(approval.operation_id), str(approval.node_id), "image")
        if record is None:
            return "IMAGE_INPUT_UNAVAILABLE"
        if record["namespace"] == COMFY_IMAGE_NAMESPACE:
            frozen = generated_image_output(db, snapshot, record["provider_job_id"], record["payload"], record["evidence_sha256"])
        else:
            frozen = snapshot["image_bindings"][image_node] if image_pin_matches(db, snapshot, image_node) else None
        if frozen is None:
            return "IMAGE_INPUT_UNAVAILABLE"
        generation = approval.start_image_generation
        if (record["evidence_sha256"] != approval.input_sha256s.get("image")
                or frozen.get("shot_number") != approval.shot_number
                or not start_image or start_image[1] != frozen["sha256"]
                or not generation or (generation.engine, generation.evidence, generation.sha256) != (
                    "Comfy", "Comfy prompt " + frozen["operation_id"], frozen["sha256"])):
            return "IMAGE_BINDING_MISMATCH"
    if motion is not None or approval.motion_video is not None:
        guide = approval.motion_video
        generation = approval.start_image_generation
        if (not motion or not guide or not generation or not snapshot or snapshot.get("source") != EPISODE_SOURCE
                or guide.shot != approval.shot_number or shot["dialogue"] or not start_image or generation.sha256 != start_image[1]
                or (motion[1], guide.frames, guide.fps) != (guide.sha256, approval.video_spec.frames, approval.video_spec.fps)
                or guide.frames != (121 if guide.shot == 11 else 73)
                or read_comfy_keyframe(db, generation, snapshot["episode"], shot, bindings,
                                       motion_mesh=guide.source_p01_sha256) is None):
            return "MOTION_GUIDE_UNVERIFIED"
    if (voice is not None or approval.dialogue_guide is not None) and not (snapshot or {}).get("story_trial"):
        if not voice or not approval.dialogue_guide or not snapshot or snapshot.get("source") != EPISODE_SOURCE or db is None:
            return "DIALOGUE_GUIDE_UNVERIFIED"
        try:
            expected, _ = frozen_dialogue_input(db, snapshot, shot, approval.video_spec)
        except (OSError, ValueError, TypeError, KeyError):
            return "DIALOGUE_GUIDE_UNVERIFIED"
        if expected != approval.dialogue_guide or voice[1] != expected.sha256:
            return "DIALOGUE_GUIDE_UNVERIFIED"
    if [(frame, digest) for frame, _, digest in images[1:]] != [
        (item.frame, item.generation.sha256) for item in approval.motion_keyframes
    ]:
        return "START_IMAGE_BINDING_MISMATCH"
    if approval.motion_keyframes and not (snapshot or {}).get("story_trial"):
        if not snapshot or snapshot.get("source") != EPISODE_SOURCE or len(approval.motion_keyframes) != 2 or any(
            item.generation.engine != "Comfy"
            or read_comfy_keyframe(db, item.generation, snapshot["episode"], shot, bindings) is None
            for item in approval.motion_keyframes
        ):
            return "START_IMAGE_GENERATOR_UNVERIFIED"
    if start_image and snapshot and snapshot.get("source") == EPISODE_SOURCE:
        generation = approval.start_image_generation
        verified = generation and generation.sha256 == start_image[1] and (
            generation.engine == "ChatGPT"
            or read_comfy_keyframe(db, generation, snapshot["episode"], shot, bindings) is not None
        )
        if not verified and not any(
            binding and binding.get("sha256") == start_image[1] and has_image_generation(binding)
            for binding in bindings.values()
        ):
            return "START_IMAGE_GENERATOR_UNVERIFIED"
    if suffix or approval.prompt_profile is not None:
        reachable = graph_dependencies(graph, approval.output_node_id)
        ltx_path = start_image is not None and any(
            graph[node_id]["class_type"] == "LTXVImgToVideoInplace" for node_id in reachable
        )
        if approval.prompt_profile is not None and not ltx_path:
            return "GRAPH_SHOT_BINDING_MISMATCH"
        if suffix and not ltx_path:
            for node_id in reachable:
                node = graph[node_id]
                port = POSITIVE_PORTS.get(node["class_type"])
                link = node["inputs"].get(port) if port is not None else None
                if link == [approval.prompt_node_id, 0] and type(link[1]) is int:
                    break
            else:
                return "STYLE_POSITIVE_PATH_UNSUPPORTED"
    return None


def pinned_local_input(db, snapshot, operation, video_node, input_port):
    edge = next((edge for edge in snapshot["workflow"]["edges"]
                 if edge["target"] == video_node and edge["input"] == input_port), None)
    if edge is None:
        return None
    row = db.execute("""
        SELECT namespace, status, evidence_sha256, payload, provider_job_id
        FROM node_dispatch_v1 LEFT JOIN local_plan_artifacts_v1 USING (provider_job_id)
        WHERE job_id=? AND node_id=? ORDER BY attempt DESC LIMIT 1
    """, (operation, edge["source"])).fetchone()
    namespaces = {LOCAL_PLAN_NAMESPACE, COMFY_IMAGE_NAMESPACE} if input_port == "image" else {LOCAL_PLAN_NAMESPACE}
    if (row is None or row["namespace"] not in namespaces or row["status"] != "SUCCEEDED"
            or not isinstance(row["payload"], bytes) or sha256(row["payload"]).hexdigest() != row["evidence_sha256"]):
        return None
    return row


def pinned_shots(db, snapshot, operation, video_node):
    return pinned_local_input(db, snapshot, operation, video_node, "shots")


def bound_prompt_suffix(db, snapshot, approval):
    suffix = video_prompt_suffix(snapshot, approval.node_id)
    camera_link = snapshot and any(
        edge["target"] == str(approval.node_id) and edge["input"] == "camera"
        for edge in snapshot.get("workflow", {}).get("edges", ())
    )
    if not camera_link and "camera" not in approval.input_sha256s:
        return suffix, None
    if not camera_link or snapshot.get("source") != EPISODE_SOURCE or db is None:
        return "", "CAMERA_BINDING_MISMATCH"
    row = pinned_local_input(db, snapshot, str(approval.operation_id), str(approval.node_id), "camera")
    if row is None:
        return "", "CAMERA_UNAVAILABLE"
    if row["evidence_sha256"] != approval.input_sha256s.get("camera"):
        return "", "CAMERA_BINDING_MISMATCH"
    try:
        camera = json.loads(row["payload"])
        shot = next(shot for shot in camera["shots"] if shot["number"] == approval.shot_number)
        if (camera["schema_version"], camera["role"], camera["plan_sha256"], camera["source_sha256"],
                camera["shot_list_sha256"]) != (1, "LOCKED_CAMERA_DIRECTION", approval.plan_sha256,
                                               snapshot["episode"]["source_sha256"], approval.input_sha256s["shots"]):
            return "", "CAMERA_BINDING_MISMATCH"
        direction = "核准鏡頭指引\n" + shot["direction"] + "\n" + "\n".join(camera["continuity"])
    except (ValueError, KeyError, TypeError, StopIteration):
        return "", "CAMERA_BINDING_MISMATCH"
    return "\n\n".join(filter(None, (suffix, direction))), None


def resolve_shot_list(db, snapshot, approval, supplied):
    if snapshot.get("source") != EPISODE_SOURCE and not snapshot.get("story_trial"):
        return (supplied, None) if isinstance(supplied, bytes) else (None, "SHOT_LIST_REQUIRED")
    row = pinned_shots(db, snapshot, str(approval.operation_id), str(approval.node_id))
    if row is None:
        return None, "UPSTREAM_ARTIFACT_UNAVAILABLE"
    if (row["evidence_sha256"] != approval.input_sha256s["shots"]
            or (supplied is not None and supplied != row["payload"])):
        return None, "UPSTREAM_ARTIFACT_MISMATCH"
    return row["payload"], None


def current_h3_materials(db, snapshot):
    from story_production import current_asset, read_source

    trial = snapshot["story_trial"]
    source, draft = read_source(db, snapshot["story_operation_id"])
    if draft is None or source["story_sha256"] != trial["source_sha256"] or source["revision"] != trial["revision"]:
        return False
    try:
        return all(current_asset(db, source, slot)[0] == pin for slot, pin in trial["assets"].items())
    except (ValueError, KeyError, TypeError):
        return False


def story_h3_blocker(approval, graph, shot_list, snapshot, db):
    trial = snapshot["story_trial"]
    route = trial["video_route"]
    try:
        choice = comfy_h3.StoryVideoRoute.model_validate(
            {key: route[key] for key in comfy_h3.StoryVideoRoute.model_fields if key in route}
        )
        if (comfy_h3.freeze_video_route(trial, choice) != route
                or (approval.shot_number, approval.prompt_node_id, approval.output_node_id, approval.port,
                    approval.comfyui_version, approval.requested_mib, approval.timeout_seconds) != (
                    trial["number"], comfy_h3.PROMPT_NODE, comfy_h3.OUTPUT_NODE, comfy_h3.PORT, comfy_h3.VERSION,
                    comfy_h3.reservation_for(route), comfy_h3.TIMEOUT)
                or approval.video_spec.model_dump() != {"width": route["width"], "height": route["height"],
                                                       "fps": route["fps"], "frames": route["native_frames"]}
                or approval.reuse_context or approval.start_image_generation or approval.motion_keyframes
                or approval.dialogue_guide or approval.motion_video or approval.prompt_profile):
            return "STORY_H3_SPEC_MISMATCH"
        if (set(approval.input_sha256s) != {"shots"} or approved_prompt(approval, shot_list) is None
                or approval.graph_sha256 != json_sha256(
                    comfy_h3.story_graph(route, trial["assets"], str(approval.operation_id),
                                         dialogue_sha256=trial.get("dialogue_sha256")))):
            return "STORY_H3_GRAPH_MISMATCH"
        if db is None or not current_h3_materials(db, snapshot):
            return "STORY_H3_INPUT_STALE"
    except (OSError, KeyError, ValueError, TypeError, RecursionError):
        return "STORY_H3_GRAPH_MISMATCH"
    return None


def story_trial_blocker(approval, graph, images, voice, motion, snapshot, db):
    trial = snapshot["story_trial"]
    spec = approval.video_spec
    shot = trial["shot"]
    horizontal, vertical = map(int, trial["aspect_ratio"].split(":"))
    duration = shot["end_frame"] - shot["start_frame"]
    if (approval.shot_number != trial["number"] or spec.fps != trial["fps"]
            or spec.width * vertical != spec.height * horizontal or not 17 <= spec.frames <= duration + 1
            or spec.frames % 8 != 1 or (voice[1] if voice else None) != trial.get("dialogue_sha256")
            or motion or approval.dialogue_guide or approval.motion_video
            or approval.prompt_profile is not None or db is None or len(images) != 2
            or not any(graph[key]["class_type"] == "LTXVImgToVideoInplace"
                       for key in graph_dependencies(graph, approval.output_node_id))):
        return "STORY_TRIAL_SPEC_MISMATCH"
    from story_production import checked_asset

    generations = [(0, approval.start_image_generation), *[
        (keyframe.frame, keyframe.generation) for keyframe in approval.motion_keyframes
    ]]
    if [frame for frame, _ in generations] != [0, spec.frames - 1]:
        return "STORY_TRIAL_FRAME_MISMATCH"
    source = {"story_operation_id": snapshot["story_operation_id"], "story_sha256": trial["source_sha256"]}
    for suffix, (frame, generation), image in zip(("start", "end"), generations, images, strict=True):
        slot = f"shot-{trial['number']:02}-{suffix}"
        pin = trial["assets"][slot]
        row = db.execute("""
            SELECT slot, operation_id, revision, receipt, media FROM story_asset_receipts_v1 WHERE operation_id=?
        """, (pin["operation_id"],)).fetchone()
        try:
            saved = checked_asset(row, source)
            digest = pin["asset"]["sha256"]
            if (saved != pin or generation is None or image[0] != frame or image[2] != digest
                    or (generation.engine, generation.sha256, generation.evidence) != (
                        "Comfy", digest, pin["generation"]["evidence"])):
                raise ValueError("Trial frame differs from the selected asset")
        except (ValueError, KeyError, TypeError):
            return "STORY_TRIAL_FRAME_MISMATCH"
    return None


def preview_references(jobs, snapshot, operation, shot_number):
    if snapshot.get("source") != EPISODE_SOURCE:
        return {}
    shot = next((item for item in snapshot["episode"]["plan"]["shots"] if item["number"] == shot_number), None)
    if shot is None:
        return {}
    references = {}
    for slot in shot["references"]:
        binding = snapshot.get("reference_bindings", {}).get(slot)
        if binding is None:
            references[slot] = {"status": "UNBOUND"}
            continue
        try:
            available = jobs.episode_reference(operation, slot) is not None
        except (ValueError, KeyError, TypeError):
            available = False
        record = {**binding, "status": "VERIFIED" if available else "UNAVAILABLE"}
        if available:
            record["path"] = f"/api/jobs/{operation}/references/{slot}"
        references[slot] = record
    return references


def stage_keyframe(jobs, approval, graph, candidate_id, input_dir, output, *, motion_candidates=(),
                   guide_from_dialogue=False, motion_source=None):
    """Stage Comfy keyframes for an approved video plan without submitting it."""
    if json_sha256(graph) != approval.graph_sha256:
        raise ValueError("Template graph differs from its approval")
    start = video_start_image(graph, approval.output_node_id, prompt_node=approval.prompt_node_id,
                              video_spec=approval.video_spec, allow_unbound=True)
    if start is None:
        raise ValueError("Template must have one approved video start image")
    if not input_dir.is_absolute() or any(plain_entry(path, S_ISDIR) is None for path in (input_dir, *input_dir.parents)):
        raise ValueError("Expected an absolute, isolated Comfy input folder")
    with closing(jobs.connect()) as db:
        db.execute("BEGIN")
        job = jobs.find(db, str(approval.operation_id))
        if job is None:
            raise ValueError("No such frozen episode job")
        snapshot = json.loads(job["snapshot"])
        if (snapshot.get("source") != EPISODE_SOURCE or snapshot["plan_sha256"] != approval.plan_sha256
                or not any(node["id"] == str(approval.node_id) and node["kind"] == "video"
                           for node in snapshot["workflow"]["nodes"])):
            raise ValueError("Episode or video node differs from approval")
        shots, reason = resolve_shot_list(db, snapshot, approval, None)
        if reason:
            raise ValueError(reason)
        has_candidates = db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='comfy_reference_candidates_v1'").fetchone()
        episode = snapshot["episode"]
        shot = next((item for item in episode["plan"]["shots"] if item["number"] == approval.shot_number), None)
        candidates = [(0, candidate_id), *motion_candidates]
        staged, guides = {}, []
        for frame, operation in candidates:
            candidate = db.execute("""
                SELECT image_sha256 FROM comfy_reference_candidates_v1 WHERE operation_id=? AND status='READY_FOR_REVIEW'
            """, (operation,)).fetchone() if has_candidates else None
            if candidate is None:
                raise ValueError("Comfy candidate is not ready for review")
            item = StartImageGeneration(engine="Comfy", evidence="Comfy prompt " + operation, sha256=candidate[0])
            image = None if shot is None else read_comfy_keyframe(db, item, episode, shot, snapshot["reference_bindings"])
            if image is None or not 0 < len(image) <= MAX_START_IMAGE_BYTES:
                raise ValueError("Candidate bytes or frozen shot references differ")
            name = f"ls4-i2v-{item.sha256}.png"
            staged[name] = image
            if frame == 0:
                generation, filename = item, name
            else:
                guides.append(MotionKeyframe(frame=frame, generation=item))
        for key in graph_dependencies(graph, approval.output_node_id):
            node = graph[key]
            if node["class_type"] == "LoadImage" and node["inputs"].get("image") == start[0]:
                node["inputs"]["image"] = filename
        if guides:
            add_motion_guides(graph, [(guide.frame, f"ls4-i2v-{guide.generation.sha256}.png") for guide in guides])
        dialogue = None
        if guide_from_dialogue:
            dialogue, body = frozen_dialogue_input(db, snapshot, shot, approval.video_spec)
            name = f"ls4-a2v-{dialogue.sha256}.wav"
            add_dialogue_guide(graph, name)
            staged[name] = body
        motion_video = None
        if motion_source is not None:
            from episode_animatic import bounded_read

            motion_video = MotionVideoGuide.model_validate_json(bounded_read(motion_source / "motion-guide.json", 64_000))
            sequence = bounded_read(motion_source / "sequence.json", 64_000)
            identity = ("shot", "frames", "source_p01_sha256", "source_blend_sha256")
            manifest = json.loads(sequence)
            if (motion_video.sequence_sha256 != sha256(sequence).hexdigest()
                    or any(manifest.get(key) != getattr(motion_video, key) for key in identity)):
                raise ValueError("The prepared P01 motion video differs from the render-time sequence")
            body = bounded_read(motion_source / "motion-guide.mp4", MAX_BYTES)
            if not valid_media_header(body, "video/mp4") or sha256(body).hexdigest() != motion_video.sha256:
                raise ValueError("The prepared P01 motion video differs from its receipt")
            name = f"ls4-v2v-{motion_video.sha256}.mp4"
            add_motion_video(graph, name)
            staged[name] = body
        approved = approval.model_copy(update={
            "start_image_generation": generation, "motion_keyframes": guides, "dialogue_guide": dialogue,
            "motion_video": motion_video, "graph_sha256": json_sha256(graph),
        })
        if reason := graph_blocker(approved, graph, shots, snapshot=snapshot, db=db):
            raise ValueError(reason)
    for name, image in staged.items():
        destination = input_dir / name
        try:
            with destination.open("xb") as stream:
                stream.write(image)
        except FileExistsError:
            info = plain_entry(destination, S_ISREG)
            if info is None or info.st_nlink != 1 or read_local(destination, MAX_START_IMAGE_BYTES) != image:
                raise ValueError("Staged video input is unsafe or has different bytes") from None
    output.mkdir(exist_ok=False)
    (output / "approval.json").write_text(approved.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (output / "workflow.json").write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"status": "KEYFRAME_STAGED", "candidate_operation_id": candidate_id, "filename": filename,
            "operation_id": str(approval.operation_id), "node_id": str(approval.node_id)}


def inspect_prompt(jobs, approval, shot_list, graph=None):
    operation, node_id = str(approval.operation_id), str(approval.node_id)
    result = {"operation_id": operation, "node_id": node_id}
    with closing(jobs.connect()) as db:
        job = jobs.find(db, operation)
        if job is None:
            return {**result, "status": "BLOCKED", "reason": "JOB_OR_NODE_MISMATCH"}
        snapshot = json.loads(job["snapshot"])
        if snapshot["plan_sha256"] != approval.plan_sha256 or not any(
            node["id"] == node_id and node["kind"] == "video" for node in snapshot["workflow"]["nodes"]
        ):
            return {**result, "status": "BLOCKED", "reason": "JOB_OR_NODE_MISMATCH"}
        shot_list, reason = resolve_shot_list(db, snapshot, approval, shot_list)
        suffix, camera_reason = bound_prompt_suffix(db, snapshot, approval)
    reason = reason or camera_reason
    trial = snapshot.get("story_trial", {})
    route = trial.get("video_route")
    if route is not None and reason is None:
        graph = graph if graph is not None else comfy_h3.story_graph(route, trial["assets"], operation)
        with closing(jobs.connect()) as db:
            reason = graph_blocker(approval, graph, shot_list, snapshot=snapshot, db=db)
        if reason:
            return {**result, "status": "BLOCKED", "reason": reason}
        return {**result, "status": "PREVIEW", "shot_number": approval.shot_number,
                "video_model": route["model"], "mode": route["mode"], "positive_prompt": route["prompt"],
                "requested_seed": route["seed"], "output_spec": approval.video_spec.model_dump(),
                "reference_input_mode": "GRAPH_BOUND",
                "reference_images": [{"slot": slot, "operation_id": trial["assets"][slot]["operation_id"],
                                      "sha256": trial["assets"][slot]["asset"]["sha256"]} for slot in route["slots"]],
                "sampling_parameters": [{"node_id": "8", "class_type": "RandomNoise",
                                         "values": {"noise_seed": route["seed"]}}]}
    prompt = approved_prompt(approval, shot_list, prompt_suffix=suffix)
    if reason or prompt is None:
        return {**result, "status": "BLOCKED", "reason": reason or "GRAPH_SHOT_BINDING_MISMATCH"}
    result.update(status="PREVIEW", shot_number=approval.shot_number, positive_prompt=prompt,
                  output_spec=approval.video_spec.model_dump(),
                  requested_seed=approval.reuse_context.seed if approval.reuse_context is not None else None)
    result.update(reference_input_mode="REVIEW_ONLY",
                  reference_images=preview_references(jobs, snapshot, operation, approval.shot_number))
    if graph is None:
        return result
    with closing(jobs.connect()) as db:
        if reason := graph_blocker(approval, graph, shot_list, snapshot=snapshot, db=db):
            return {"operation_id": operation, "node_id": node_id, "status": "BLOCKED", "reason": reason}
    images = video_images(graph, approval.output_node_id)
    if images:
        _, filename, digest = images[0]
        result["start_image"] = {"filename": filename, "sha256": digest, "status": "PREFLIGHT_REQUIRED"}
    if approval.motion_keyframes:
        result["motion_keyframes"] = [item.model_dump(mode="json") for item in approval.motion_keyframes]
    if approval.dialogue_guide:
        result["dialogue_guide"] = approval.dialogue_guide.model_dump(mode="json")
    if approval.motion_video:
        result["motion_video"] = approval.motion_video.model_dump(mode="json")
    settings = []
    sampling_classes = POSITIVE_PORTS.keys() | {"RandomNoise", "BasicScheduler", "LTXVScheduler", "ManualSigmas"}
    for key in sorted(graph_dependencies(graph, approval.output_node_id)):
        node = graph[key]
        if node["class_type"] not in sampling_classes:
            continue
        values = {
            name: str(value) if type(value) is int and abs(value) > 2**53 - 1 else value
            for name, value in node["inputs"].items()
            if name in NUMERIC_SAMPLING_INPUTS and (type(value) is int or type(value) is float and isfinite(value))
        }
        if node["class_type"] == "ManualSigmas":
            sigmas = node["inputs"].get("sigmas")
            if isinstance(sigmas, str) and re.fullmatch(r"[0-9.eE,+\-\s]{1,1024}", sigmas):
                values["sigmas"] = sigmas
        if values:
            settings.append({"node_id": key, "class_type": node["class_type"], "values": values})
    result["sampling_parameters"] = settings
    return result


def job_with_style_evidence(jobs, operation):
    from image_node_evidence import image_execution_evidence

    receipt = jobs.get(operation)
    styled = receipt.get("snapshot", {}).get("style_plan", {}).get("nodes", {})
    evidence = {}
    for node_id in receipt.get("dispatch_approved_nodes", ()):
        stage = styled.get(node_id)
        if not stage or stage.get("prompt_mode") != "BOUND_TEXT":
            continue
        with closing(jobs.connect()) as db:
            package = db.execute("""
                SELECT approval, graph, shot_list, package_sha256
                FROM comfy_browser_approvals_v1 WHERE job_id=? AND node_id=?
            """, (operation, node_id)).fetchone()
        evidence[node_id] = {"status": "UNAVAILABLE"}
        if package is None:
            continue
        try:
            approval = LocalApproval.model_validate_json(package["approval"])
            if ((str(approval.operation_id), str(approval.node_id)) != (operation, node_id)
                    or json_sha256(approval.model_dump(mode="json")) != package["package_sha256"]):
                continue
            preview = inspect_prompt(jobs, approval, package["shot_list"], json.loads(package["graph"]))
            if preview["status"] == "PREVIEW":
                evidence[node_id] = {
                    "status": "REGISTERED",
                    "graph_sha256": approval.graph_sha256,
                    "positive_prompt": preview["positive_prompt"],
                    "output_spec": preview["output_spec"],
                    "sampling_parameters": preview["sampling_parameters"],
                }
        except (ValueError, TypeError, KeyError, RecursionError):
            continue
    if evidence:
        receipt["style_execution_evidence"] = evidence
    if images := image_execution_evidence(jobs, receipt):
        receipt["image_execution_evidence"] = images
    return receipt


def attempt_receipt(receipt, node_id, number):
    for attempt in receipt.get("node_attempts", ()):
        if (attempt["node_id"], attempt["attempt"]) == (node_id, number):
            return {"operation_id": receipt["operation_id"], "provider_job_id": attempt["provider_job_id"],
                    "status": attempt["status"], "attempt": number}
    return None


def submit_one(jobs, guard, approval, graph, shot_list=None, *, identity_dir=None, expected=None):
    operation, node_id = str(approval.operation_id), str(approval.node_id)

    def blocked(reason):
        return {"operation_id": operation, "status": "BLOCKED", "reason": reason}

    def after_preflight(reason):
        if expected is not None:
            updated = jobs.get(operation, verify_artifacts=False)
            if (existing := attempt_receipt(updated, node_id, expected.attempt)) is not None:
                return existing
        return blocked(reason)

    receipt = jobs.get(operation, verify_artifacts=False)
    if receipt.get("snapshot", {}).get("composition_binding"):
        return blocked("COMPOSITION_ALREADY_BOUND")
    h3_snapshot = receipt.get("snapshot", {}).get("story_trial", {}).get("video_route") is not None
    if h3_snapshot:
        if expected is None:
            return blocked("STORY_H3_REGISTERED_DISPATCH_REQUIRED")
        if (existing := attempt_receipt(receipt, node_id, expected.attempt)) is not None:
            return existing
    supplied = shot_list is not None
    if supplied:
        with closing(jobs.connect()) as db:
            if reason := graph_blocker(approval, graph, shot_list, snapshot=receipt.get("snapshot"), db=db):
                return blocked(reason)
    if expected is not None and (existing := attempt_receipt(receipt, node_id, expected.attempt)) is not None:
        return existing
    if (receipt["status"] != "QUEUED" or receipt["snapshot"]["plan_sha256"] != approval.plan_sha256
            or not any(node["id"] == node_id and node["kind"] == "video"
                       for node in receipt["snapshot"]["workflow"]["nodes"])):
        return blocked("JOB_OR_NODE_MISMATCH")
    latest = next((item for item in reversed(receipt.get("node_attempts", ()))
                   if item["node_id"] == node_id), None)
    if expected is not None and (expected.revision != receipt["revision"] or expected.attempt != (
        latest["attempt"] + 1 if latest is not None else 1
    )):
        return blocked("DISPATCH_STATE_CHANGED")
    if latest is not None and not (latest["status"] == "FAILED" and latest["retry_requested"]):
        return {"operation_id": operation, "provider_job_id": latest["provider_job_id"],
                "status": latest["status"], "attempt": latest["attempt"]}
    with closing(jobs.connect()) as db:
        shot_list, reason = resolve_shot_list(db, receipt["snapshot"], approval, shot_list)
        if reason is not None:
            return after_preflight(reason)
        if not supplied and (reason := graph_blocker(approval, graph, shot_list, snapshot=receipt["snapshot"], db=db)):
            return blocked(reason)
    if quiet_hours(guard.clock(), approval.timeout_seconds):
        return blocked("QUIET_HOURS")
    if approval.reuse_context is not None:
        try:
            verify_identity(identity_dir, approval, graph_weights(graph, approval.output_node_id),
                            quiet=lambda: quiet_hours(guard.clock(), approval.timeout_seconds))
        except (OSError, ValueError, KeyError, TypeError):
            return blocked("EXECUTION_IDENTITY_UNVERIFIED")
    if expected is not None:
        # Reject missing or changed DAG inputs before touching the provider.
        # The atomic claim still repeats these checks after provider preflight.
        eligibility = DispatchWorker(jobs, ComfySubmission(approval, graph, None, guard.clock), gpu_guard=guard)
        with closing(jobs.connect()) as db:
            db.execute("BEGIN")
            current = jobs.find(db, operation)
            unchanged = current is not None and (current["status"], current["revision"]) == ("QUEUED", expected.revision)
            intent = eligibility.next_intent(db, operation, receipt["snapshot"]) if unchanged else None
        if not unchanged:
            return after_preflight("DISPATCH_STATE_CHANGED")
        if intent is None:
            return after_preflight(eligibility.block_reason or "NODE_NOT_READY_OR_ALREADY_DISPATCHED")
        if intent["inputs"] != approval.input_sha256s:
            return after_preflight("UPSTREAM_ARTIFACT_MISMATCH")
    with closing(HTTPConnection("127.0.0.1", approval.port, timeout=4)) as connection:
        options = {}
        if h3_snapshot:
            options["h3_source"] = (jobs, receipt["snapshot"])
        adapter = ComfySubmission(approval, graph, connection, guard.clock, **options)
        try:
            reason = adapter.preflight()
        except (HTTPException, OSError, KeyError, AttributeError, TypeError, ValueError, RecursionError):
            return after_preflight("PROVIDER_PREFLIGHT_UNAVAILABLE")
        if reason is not None:
            return after_preflight(reason)
        worker = DispatchWorker(jobs, adapter, gpu_guard=guard)
        condition = None if expected is None else (operation, expected.revision, expected.attempt)
        result = worker.tick(expected=condition)
    if result is None:
        return after_preflight(worker.block_reason or "NODE_NOT_READY_OR_ALREADY_DISPATCHED")
    response = {"operation_id": operation, "provider_job_id": result["provider_job_id"],
                "status": result["status"], "attempt": result["attempt"]}
    if adapter.local_block_reason is not None:
        response["reason"] = adapter.local_block_reason
    return response


def register_approval(jobs, approval, graph, shot_list=None, *, expected_revision=None):
    operation, node_id = str(approval.operation_id), str(approval.node_id)

    def result(status, reason):
        return {"operation_id": operation, "node_id": node_id, "status": status, "reason": reason}

    if approval.reuse_context is not None:
        return result("BLOCKED", "EXECUTION_IDENTITY_REQUIRED")
    approval_data = approval.model_dump(mode="json")
    digest = json_sha256(approval_data)
    with closing(jobs.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute("""
            SELECT package_sha256 FROM comfy_browser_approvals_v1 WHERE job_id=? AND node_id=?
        """, (operation, node_id)).fetchone()
        if previous is not None and previous[0] != digest:
            return result("BLOCKED", "APPROVAL_CONFLICT")
        job = jobs.find(db, operation)
        if job is None:
            return result("BLOCKED", "JOB_OR_NODE_MISMATCH")
        if expected_revision is not None and (job["status"], job["revision"]) != ("QUEUED", expected_revision):
            return result("BLOCKED", "DISPATCH_STATE_CHANGED")
        snapshot = json.loads(job["snapshot"])
        if snapshot["plan_sha256"] != approval.plan_sha256 or not any(
            node["id"] == node_id and node["kind"] == "video" for node in snapshot["workflow"]["nodes"]
        ):
            return result("BLOCKED", "JOB_OR_NODE_MISMATCH")
        shot_list, reason = resolve_shot_list(db, snapshot, approval, shot_list)
        if reason is not None:
            return result("BLOCKED", reason)
        if reason := graph_blocker(approval, graph, shot_list, snapshot=snapshot, db=db):
            return result("BLOCKED", reason)
        if previous is not None:
            receipt = result("REGISTERED", "ALREADY_REGISTERED")
            return receipt if expected_revision is None else {**receipt, "revision": job["revision"]}
        if job["status"] not in {"QUEUED", "PAUSED"}:
            return result("BLOCKED", "JOB_OR_NODE_MISMATCH")
        if db.execute("SELECT 1 FROM node_dispatch_v1 WHERE job_id=? AND node_id=?", (operation, node_id)).fetchone():
            return result("BLOCKED", "TARGET_HAS_ATTEMPT")
        db.execute("INSERT INTO comfy_browser_approvals_v1 VALUES (?, ?, ?, ?, ?, ?)", (
            operation, node_id, json.dumps(approval_data, ensure_ascii=False), json.dumps(graph, ensure_ascii=False),
            shot_list, digest,
        ))
        db.execute("UPDATE production_queue_v1 SET revision=revision+1 WHERE operation_id=?", (operation,))
    receipt = result("REGISTERED", "READY_FOR_PREFLIGHT")
    return receipt if expected_revision is None else {**receipt, "revision": expected_revision + 1}


def submit_registered(jobs, guard, operation, node_id, change):
    with closing(jobs.connect()) as db:
        package = db.execute("""
            SELECT approval, graph, shot_list, package_sha256 FROM comfy_browser_approvals_v1 WHERE job_id=? AND node_id=?
        """, (operation, node_id)).fetchone()
    if package is None:
        return {"operation_id": operation, "status": "NOT_FOUND", "reason": "APPROVAL_NOT_REGISTERED"}
    try:
        approval = LocalApproval.model_validate_json(package["approval"])
        graph = json.loads(package["graph"])
        if ((str(approval.operation_id), str(approval.node_id)) != (operation, node_id)
                or approval.reuse_context is not None
                or json_sha256(approval.model_dump(mode="json")) != package["package_sha256"]):
            raise ValueError("Registered approval changed")
    except (ValueError, TypeError, RecursionError):
        return {"operation_id": operation, "status": "BLOCKED", "reason": "APPROVAL_UNREADABLE"}
    return submit_one(jobs, guard, approval, graph, package["shot_list"], expected=change)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--approval", type=Path, required=True)
    parser.add_argument("--graph", type=Path)
    parser.add_argument("--shot-list", type=Path, help="Existing shot list. Optional for a job using the locked first episode.")
    parser.add_argument("--identity-dir", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--register", action="store_true", help="Record an immutable approval for the workbench")
    mode.add_argument("--inspect-prompt", action="store_true", help="Show the prompt, reference images and graph parameters without submitting")
    mode.add_argument("--stage-keyframe", type=canonical_id, metavar="CANDIDATE_ID")
    parser.add_argument("--input-dir", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if args.stage_keyframe and (args.input_dir is None or args.output_dir is None):
        parser.error("--stage-keyframe requires --input-dir and --output-dir")
    if not args.inspect_prompt and args.graph is None:
        parser.error("--graph is required for registration or submission")
    path = args.data_dir.resolve() / "receipts.sqlite3"
    if not path.is_file():
        parser.error("The existing LS4 receipts.sqlite3 is missing")
    try:
        approval = LocalApproval.model_validate_json(read_local(args.approval, 8192))
        shot_list = read_local(args.shot_list, MAX_RESPONSE) if args.shot_list is not None else None
        jobs = JobQueue(path.as_uri())
        graph = json.loads(read_local(args.graph, MAX_RESPONSE)) if args.graph is not None else None
        if args.inspect_prompt:
            result = inspect_prompt(jobs, approval, shot_list, graph)
        elif args.stage_keyframe:
            result = stage_keyframe(jobs, approval, graph, args.stage_keyframe, args.input_dir, args.output_dir)
        elif args.register:
            result = register_approval(jobs, approval, graph, shot_list)
        else:
            result = submit_one(jobs, GPUResourceGuard(jobs.db_uri), approval, graph, shot_list,
                                identity_dir=args.identity_dir)
    except (KeyError, TypeError, ValueError, OSError, OperationalError, RecursionError) as error:
        if args.stage_keyframe:
            parser.error(f"Could not stage keyframe: {error}")
        parser.error("Invalid or unreadable approval, graph, or shot list")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
