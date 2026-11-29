"""Submit and reconcile one approved local Comfy reference-image candidate."""
import argparse
import base64
from collections import Counter
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from stat import S_ISDIR
from time import sleep
from typing import Literal
from urllib.parse import urlencode

from PIL import Image, ImageChops
from pydantic import Field, UUID4

from comfy_reconcile import ComfyReadback, canonical_id, json_sha256
from comfy_submit import Digest, check_node_inputs, start_image_write_locked
from episode_animatic import bounded_read
from episode_assets import TEXT, AssetUpload, EpisodeAssets, ImageGeneration, checked_reference, freeze_references, has_image_generation
from episode_image_nodes import keyframe_edit_input, pin_comfy_image
from episode_library import plain_entry
from gpu_guard import GPUResourceGuard, quiet_hours
from host_admission import prompt_headers
from production_plan import PlanRecord, read_first_episode
from reference_image import MAX_BYTES, ReferenceImage, approved_reference_limit


REFERENCE_PATH = "/api/production/first-episode/comfy-references"


class CandidateAdoption(PlanRecord):
    operation_id: UUID4
    candidate_id: UUID4
    replaces: UUID4 | None
    rights: TEXT
    reviewed: Literal[True]


class ImageInput(PlanRecord):
    sha256: Digest
    media_type: Literal["image/png", "image/jpeg"]

    @property
    def filename(self):
        suffix = "png" if self.media_type == "image/png" else "jpg"
        return f"ls4-ref-{self.sha256}.{suffix}"


class ReferenceAnchor(ImageInput):
    slot: str = Field(pattern=r"^[CLPS]\d{2}$")
    asset_operation_id: UUID4


PHOTO_LICENSES = {
    "CC BY 4.0": "https://creativecommons.org/licenses/by/4.0/",
    "CC0 1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "OGDL 1.0": "https://data.gov.tw/license",
}


class PhotoAnchor(ImageInput):
    slot: Literal["L01", "P01"]
    source_url: str = Field(pattern=r"^https://[^\s/]+/[^\s]+$", max_length=500)
    credit: TEXT
    license: Literal["CC BY 4.0", "CC0 1.0", "OGDL 1.0"]


class GeometryGuide(ImageInput):
    slot: Literal["GUIDE"] = "GUIDE"
    media_type: Literal["image/png"] = "image/png"
    shot: Literal[11, 15]
    source_p01_sha256: Digest
    receipt_sha256: Digest


class KeyframeEditInput(ImageInput):
    slot: Literal["EDIT"] = "EDIT"
    media_type: Literal["image/png"] = "image/png"
    operation_id: UUID4
    shot_number: int = Field(ge=1, le=15)


class ImageEditMask(ImageInput):
    slot: Literal["MASK"] = "MASK"
    media_type: Literal["image/png"] = "image/png"


class ImageApproval(PlanRecord):
    operation_id: UUID4
    source_sha256: Digest
    graph_sha256: Digest
    slot: str = Field(pattern=r"^(?:[CLPS]\d{2}|SHOT|shot-\d{2}-(?:start|end))$")
    story_operation_id: UUID4 | None = Field(default=None, exclude_if=lambda value: value is None)
    output_node_id: str = Field(pattern=r"^[1-9][0-9]{0,6}$")
    width: int = Field(ge=16, le=2048)
    height: int = Field(ge=16, le=2560)
    port: int = Field(ge=1, le=65535)
    comfyui_version: Literal["0.45.0"]
    requested_mib: int = Field(ge=1, le=12288)
    timeout_seconds: int = Field(ge=1, le=900)
    variant: Literal["canonical", "profile", "expression", "lighting", "keyframe", "photo-edit"] = Field(
        default="canonical", exclude_if=lambda value: value == "canonical",
    )
    anchor: ReferenceAnchor | None = Field(default=None, exclude_if=lambda value: value is None)
    shot_number: int | None = Field(default=None, ge=1, le=30, exclude_if=lambda value: value is None)
    shot_anchors: list[ReferenceAnchor] = Field(default_factory=list, max_length=5, exclude_if=lambda value: not value)
    photo: PhotoAnchor | None = Field(default=None, exclude_if=lambda value: value is None)
    guide: GeometryGuide | None = Field(default=None, exclude_if=lambda value: value is None)
    guide_as_latent: bool = Field(default=False, exclude_if=lambda value: not value)
    keyframe_input: KeyframeEditInput | None = Field(default=None, exclude_if=lambda value: value is None)

    edit_mask: ImageEditMask | None = Field(default=None, exclude_if=lambda value: value is None)

    @property
    def runtime_inputs(self):
        return [*self.input_anchors, self.edit_mask] if self.edit_mask else self.input_anchors

    @property
    def input_anchors(self):
        if self.photo:
            return [self.photo]
        if self.guide:
            return [*self.shot_anchors, self.guide]
        if self.keyframe_input:
            return [*self.shot_anchors, self.keyframe_input]
        return [self.anchor] if self.anchor else self.shot_anchors


NODE_KINDS = {"UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode", "ConditioningZeroOut", "CFGGuider",
              "KSamplerSelect", "Flux2Scheduler", "RandomNoise", "EmptyFlux2LatentImage", "SamplerCustomAdvanced",
              "VAEDecode", "SaveImage"}
EDIT_NODES = {"LoadImage", "VAEEncode", "ReferenceLatent"}
TERMINAL = {"PROVIDER_COMPLETED": "COMPLETED", "FAILED": "FAILED", "CANCELLED": "CANCELLED"}


def check_flux3_keyframe(approval, graph, anchors):
    classes = {"UNETLoader", "CLIPLoader", "VAELoader", "ReferenceMultiLatent", "EmptyFlux2LatentImage",
               "KSampler", "VAEDecodeTiled", "SaveImage"}
    if (approval.story_operation_id is None or approval.variant != "keyframe" or not anchors
            or Counter(node["class_type"] for node in graph.values()) !=
            Counter(classes) + Counter({"CLIPTextEncode": 2, "LoadImage": len(anchors)})):
        raise ValueError("FLUX.3 須使用核准的原生多參考首尾幀工作流")
    typed = {node["class_type"]: (key, node["inputs"]) for key, node in graph.items() if node["class_type"] in classes}

    def link(kind, index=0):
        return [typed[kind][0], index]

    ref = typed["ReferenceMultiLatent"][1]
    dimensions = typed["EmptyFlux2LatentImage"][1]
    sampler = typed["KSampler"][1]
    decoder = typed["VAEDecodeTiled"][1]
    if (typed["UNETLoader"][1] != {"unet_name": "flux3-image-klein-base-int8-convrot.safetensors",
                                   "weight_dtype": "default"}
            or typed["CLIPLoader"][1] != {"clip_name": "qwen3vl_4b_int8_convrot.safetensors",
                                         "type": "flux3", "device": "cpu"}
            or typed["VAELoader"][1] != {"vae_name": "flux2-vae.safetensors"}
            or dimensions != {"width": approval.width, "height": approval.height, "batch_size": 1}
            or (approval.width, approval.height) not in {(1008, 1792), (1152, 2048), (1440, 2560)}
            or any(sampler.get(key) != val for key, val in {
                "model": link("UNETLoader"), "positive": link("ReferenceMultiLatent"),
                "negative": link("ReferenceMultiLatent", 1), "latent_image": link("EmptyFlux2LatentImage"),
                "steps": 50, "cfg": 3.5, "sampler_name": "euler", "scheduler": "simple", "denoise": 1,
            }.items()) or type(sampler.get("seed")) is not int
            or decoder != {"samples": link("KSampler"), "vae": link("VAELoader"), "tile_size": 512,
                           "overlap": 64, "temporal_size": 64, "temporal_overlap": 8}
            or typed["SaveImage"][0] != approval.output_node_id
            or typed["SaveImage"][1].get("images") != link("VAEDecodeTiled")):
        raise ValueError("FLUX.3 模型、取樣、尺寸或解碼與核准規格不同")
    ports = [f"images.image{i}" for i in range(len(anchors))]
    if (ref.keys() != {"positive", "negative", "vae", "resolution", "resolution.megapixels", *ports}
            or ref["vae"] != link("VAELoader") or ref["resolution"] != "resize" or ref["resolution.megapixels"] != 0.28):
        raise ValueError("FLUX.3 的參考解碼設定與核准規格不同")

    def input_node(port, kind):
        key = ref[port]
        if not isinstance(key, list) or len(key) != 2 or key[1] != 0 or graph.get(key[0], {}).get("class_type") != kind:
            raise ValueError("FLUX.3 參考槽位接線與核准規格不同")
        return graph[key[0]]["inputs"]

    positive, negative = (input_node(port, "CLIPTextEncode") for port in ("positive", "negative"))
    prompt = positive.get("text")
    if (positive.get("clip") != link("CLIPLoader") or not isinstance(prompt, str)
            or not 501 <= len(prompt.strip()) <= 4000 or negative != {"clip": link("CLIPLoader"), "text": ""}):
        raise ValueError("FLUX.3 需使用定稿首尾幀提示詞")
    if (len({ref[port][0] for port in ports}) != len(anchors)
            or any(input_node(port, "LoadImage") != {"image": anchor.filename}
                   for port, anchor in zip(ports, anchors, strict=True))):
        raise ValueError("FLUX.3 參考圖必須綁定原槽位與雜湊")


def check_graph(approval, graph):
    if approval.story_operation_id is not None:
        if approval.variant == "keyframe":
            is_keyframe = (approval.shot_number is not None and
                           approval.slot in {f"shot-{approval.shot_number:02}-start", f"shot-{approval.shot_number:02}-end"}
                           and approval.shot_anchors and approval.input_anchors == approval.shot_anchors
                           and not approval.edit_mask and not approval.guide_as_latent)
            if not is_keyframe:
                raise ValueError("New story keyframes require exact approved reference slots")
        elif (approval.variant != "canonical" or approval.slot[0] not in "CLP" or approval.runtime_inputs
              or approval.shot_number is not None or approval.guide_as_latent):
            raise ValueError("New story canonical references must be independent image generations")
        expected_source = approval.source_sha256
        episode = None
    else:
        episode = read_first_episode()
        expected_source = episode["source_sha256"]
        if approval.slot not in {"C01", "C02", "L01", "P01", "S01", "SHOT"}:
            raise ValueError("Unknown first-episode reference slot")
        if approval.shot_number is not None and approval.shot_number > len(episode["plan"]["shots"]):
            raise ValueError("Unknown first-episode shot")
    expected_anchors = []
    if approval.edit_mask and not approval.keyframe_input:
        raise ValueError("A mask requires the approved same-shot keyframe")
    if approval.keyframe_input and (
        approval.photo or approval.guide or approval.variant != "keyframe" or approval.slot != "SHOT"
        or approval.shot_number != approval.keyframe_input.shot_number
        or approval.operation_id == approval.keyframe_input.operation_id
    ):
        raise ValueError("An edit must bind a different, verified keyframe from the same shot")
    if approval.guide and (approval.photo or approval.variant != "keyframe" or approval.slot != "SHOT"
                           or approval.guide.shot != approval.shot_number):
        raise ValueError("A geometry guide must bind to its matching shot keyframe")
    if approval.guide_as_latent and not approval.guide:
        raise ValueError("The starting latent requires an approved geometry guide")
    if approval.story_operation_id is not None and approval.variant == "keyframe":
        expected_anchors = sorted({anchor.slot for anchor in approval.shot_anchors})
    elif approval.photo or approval.variant == "photo-edit":
        if (approval.variant != "photo-edit" or not approval.photo or approval.photo.slot != approval.slot
                or approval.anchor or approval.shot_anchors or approval.shot_number is not None):
            raise ValueError("A photo edit must bind one licensed photo to its matching canonical slot")
        expected_anchors = [approval.slot]
    elif approval.variant == "keyframe" and approval.slot == "SHOT" and approval.shot_number is not None:
        expected_anchors = [*episode["plan"]["shots"][approval.shot_number - 1]["references"]]
        if approval.guide:
            expected_anchors.append("GUIDE")
        if approval.keyframe_input:
            expected_anchors.append("EDIT")
        if approval.anchor:
            raise ValueError("A shot keyframe must bind the approved reference set")
    elif approval.shot_number is not None or approval.shot_anchors:
        raise ValueError("Only shot keyframes may use a shot reference set")
    elif approval.variant in {"profile", "expression"} and approval.slot in {"C01", "C02"}:
        expected_anchors = [approval.slot]
    elif approval.variant == "lighting" and approval.slot == "S01":
        expected_anchors = ["L01"]
    elif approval.variant != "canonical" or approval.slot in {"S01", "SHOT"}:
        raise ValueError("Reference variant and destination slot differ")
    anchors = approval.input_anchors
    if [anchor.slot for anchor in anchors] != expected_anchors:
        raise ValueError("Derivative must use the original approved character, shop or exact shot references")
    if any(node["class_type"] == "ReferenceMultiLatent" for node in graph.values()):
        if approval.source_sha256 != expected_source or json_sha256(graph) != approval.graph_sha256:
            raise ValueError("Reference graph or story version differs from approval")
        check_flux3_keyframe(approval, graph, anchors)
        return
    if approval.height > 2048:
        raise ValueError("Reference dimensions exceed the approved output range")
    base_kinds = NODE_KINDS
    if approval.guide_as_latent:
        base_kinds = (NODE_KINDS - {"EmptyFlux2LatentImage"}) | {"SplitSigmas"}
    if approval.edit_mask:
        base_kinds = base_kinds | {"ImageCompositeMasked", "LoadImageMask"}
    required_kinds = Counter(base_kinds) + Counter({kind: len(anchors) for kind in EDIT_NODES})
    if (approval.source_sha256 != expected_source or json_sha256(graph) != approval.graph_sha256
            or Counter(node["class_type"] for node in graph.values()) != required_kinds):
        raise ValueError("Reference graph or story version differs from approval")
    nodes = {node["class_type"]: (key, node["inputs"]) for key, node in graph.items() if node["class_type"] in base_kinds}
    if approval.story_operation_id is not None and approval.variant == "keyframe":
        prompt = nodes["CLIPTextEncode"][1].get("text")
        if not isinstance(prompt, str) or not 501 <= len(prompt.strip()) <= 4000:
            raise ValueError("New story keyframes require a frozen detailed prompt")
    if nodes["SaveImage"][0] != approval.output_node_id:
        raise ValueError("Expected exactly one approved native image output")
    schedule = nodes["Flux2Scheduler"][1]
    dimensions = (schedule.get("width"), schedule.get("height"))
    if not approval.guide_as_latent:
        latent = nodes["EmptyFlux2LatentImage"][1]
        dimensions += (latent.get("width"), latent.get("height"), latent.get("batch_size"))
    expected = (approval.width, approval.height)
    if not approval.guide_as_latent:
        expected += (approval.width, approval.height, 1)
    if dimensions != expected or any(type(value) is not int for value in dimensions):
        raise ValueError("Reference dimensions or batch size differ from approval")
    output = "ImageCompositeMasked" if approval.edit_mask else "VAEDecode"
    links = (("SaveImage", "images", output), ("VAEDecode", "samples", "SamplerCustomAdvanced"),
             ("VAEDecode", "vae", "VAELoader"),
             ("SamplerCustomAdvanced", "guider", "CFGGuider"), ("CFGGuider", "model", "UNETLoader"),
             ("CLIPTextEncode", "clip", "CLIPLoader"))
    if not approval.guide_as_latent:
        links += (("SamplerCustomAdvanced", "latent_image", "EmptyFlux2LatentImage"),)
    if any(nodes[kind][1].get(port) != [nodes[source][0], 0] for kind, port, source in links):
        raise ValueError("Reference output does not follow the approved native model path")

    def follow(link, kind):
        if (not isinstance(link, list) or len(link) != 2 or not isinstance(link[0], str)
                or type(link[1]) is not int or link[1] != 0 or graph.get(link[0], {}).get("class_type") != kind):
            raise ValueError("Reference conditioning does not reach the approved input")
        return graph[link[0]]["inputs"]

    positive = nodes["CFGGuider"][1].get("positive")
    sampler = nodes["SamplerCustomAdvanced"][1]
    used = set()
    for anchor in reversed(anchors):
        reference = follow(positive, "ReferenceLatent")
        encoder = follow(reference.get("latent"), "VAEEncode")
        loader = follow(encoder.get("pixels"), "LoadImage")
        if (loader.get("image") != anchor.filename or encoder.get("vae") != [nodes["VAELoader"][0], 0]
                or used.intersection((positive[0], reference["latent"][0], encoder["pixels"][0]))):
            raise ValueError("Reference image does not bind the original slot and SHA-256")
        if approval.edit_mask and anchor.slot == "EDIT":
            composite = nodes["ImageCompositeMasked"][1]
            mask_node, mask_loader = nodes["LoadImageMask"]
            if (composite != {"destination": encoder["pixels"], "source": [nodes["VAEDecode"][0], 0],
                              "mask": [mask_node, 0], "x": 0, "y": 0, "resize_source": False}
                    or mask_loader != {"image": approval.edit_mask.filename, "channel": "red"}):
                raise ValueError("Masked output must composite over the original full frame")
        if approval.guide_as_latent and anchor.slot == "GUIDE":
            split_id, split = nodes["SplitSigmas"]
            step = split.get("step")
            if (sampler.get("latent_image") != reference["latent"] or sampler.get("sigmas") != [split_id, 1]
                    or type(step) is not int or step not in (1, 2)
                    or split != {"sigmas": [nodes["Flux2Scheduler"][0], 0], "step": step}
                    or schedule.get("steps") != 4):
                raise ValueError("Guide redraw must apply the final schedule steps to the exact geometry latent")
        used.update((positive[0], reference["latent"][0], encoder["pixels"][0]))
        positive = reference.get("conditioning")
    if positive != [nodes["CLIPTextEncode"][0], 0]:
        raise ValueError("Expected the approved text prompt before the reference inputs")


def approved_anchor_bytes(db, approval, anchor=None):
    anchor = anchor or approval.anchor
    if approval.story_operation_id is not None:
        from story_production import current_asset, read_source

        source, draft = read_source(db, str(approval.story_operation_id))
        if draft is None or source["story_sha256"] != approval.source_sha256:
            raise ValueError("The approved story revision changed before submission")
        pin, media = current_asset(db, source, anchor.slot)
        if (pin["operation_id"], pin["asset"]["sha256"], pin["asset"]["media_type"]) != (
                str(anchor.asset_operation_id), anchor.sha256, anchor.media_type):
            raise ValueError("The approved story anchor version changed before submission")
        return media
    row = db.execute("""SELECT operation_id, revision, receipt_json, media FROM first_episode_assets
                        WHERE source_sha256=? AND slot=? ORDER BY revision DESC LIMIT 1""",
                     (approval.source_sha256, anchor.slot)).fetchone()
    if row is None or row[0] != str(anchor.asset_operation_id):
        raise ValueError("The approved anchor version changed before submission")
    binding = checked_reference(row, source_sha256=approval.source_sha256, slot=anchor.slot)
    if not has_image_generation(binding) or (binding["sha256"], binding["media_type"]) != (anchor.sha256, anchor.media_type):
        raise ValueError("Anchor must be the exact approved Comfy or ChatGPT reference")
    return row[3]


def approved_edit_bytes(db, approval):
    anchor = approval.keyframe_input
    episode = read_first_episode()
    pin = pin_comfy_image(db, str(anchor.operation_id), episode, freeze_references(db, episode))
    if (not pin or "shot_number" not in pin or episode["source_sha256"] != approval.source_sha256
            or keyframe_edit_input(pin) != anchor.model_dump(mode="json")):
        raise ValueError("Original approved edit image is unavailable")
    return db.execute("SELECT image FROM comfy_reference_candidates_v1 WHERE operation_id=?",
                      (str(anchor.operation_id),)).fetchone()[0]


def verified_mask(body, approval):
    if sha256(body).hexdigest() != approval.edit_mask.sha256:
        raise ValueError("The edit mask differs from approval")
    with Image.open(BytesIO(body), formats=["PNG"]) as mask:
        if (mask.mode != "L" or mask.size != (approval.width, approval.height)
                or mask.n_frames != 1 or mask.getexif()):
            raise ValueError("Expected a single grayscale mask matching the full frame")
        if mask.getextrema() != (0, 255):
            raise ValueError("The mask needs black protection and a white edit region")
        return mask.copy()


class MaskOutputRejected(ValueError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def verify_masked_pixels(original, edited, mask):
    with Image.open(BytesIO(original), formats=["PNG"]) as source, Image.open(BytesIO(edited), formats=["PNG"]) as result:
        if source.size != mask.size or result.size != mask.size:
            raise MaskOutputRejected("MASK_SIZE_MISMATCH", "Masked output dimensions differ from the source")
        difference = ImageChops.difference(source.convert("RGBA"), result.convert("RGBA"))
    protected = mask.point(lambda value: 255 if value == 0 else 0)
    black = Image.new("RGBA", mask.size)
    if Image.composite(difference, black, protected).getbbox(alpha_only=False):
        raise MaskOutputRejected("MASK_PIXELS_CHANGED", "Comfy changed pixels outside the approved mask")
    if not difference.getbbox(alpha_only=False):
        raise MaskOutputRejected("MASK_NO_CHANGE", "No edited pixels found inside the mask")


def check_native_image_nodes(conn, graph):
    schemas = {}
    for node in graph.values():
        kind = node["class_type"]
        if kind not in schemas:
            schemas[kind] = ComfyReadback.get(conn, "/object_info/" + kind)[kind]
        info = schemas[kind]
        if info.get("api_node") or check_node_inputs(graph, node["inputs"], info["input"]):
            raise ValueError("Native node or model options differ from approval")


def verify_runtime_anchor(conn, stats, anchor):
    argv = stats["system"].get("argv", [])
    if not isinstance(argv, list) or argv.count("--input-directory") != 1:
        raise ValueError("Expected an isolated Comfy input directory")
    index = argv.index("--input-directory") + 1
    if index >= len(argv) or not start_image_write_locked(Path(argv[index]) / anchor.filename):
        raise ValueError("Reference input needs a shared-read lock until the original operation settles")
    conn.request("GET", "/view?" + urlencode({"filename": anchor.filename, "type": "input"}))
    with conn.getresponse() as response:
        body = response.read(MAX_BYTES + 1)
        if (response.status != 200 or response.headers.get_content_type() != anchor.media_type
                or not 0 < len(body) <= MAX_BYTES or sha256(body).hexdigest() != anchor.sha256):
            raise ValueError("Comfy is not reading the approved reference image bytes")
        return body


def reference_graph_matches(graph, approval):
    digest = approval["graph_sha256"]
    if json_sha256(graph) == digest:
        return True
    if approval.get("variant") != "keyframe" or not approval.get("story_operation_id") or not isinstance(graph, dict):
        return False
    if not all(isinstance(node, dict) for node in graph.values()) or not any(
            node.get("class_type") == "ReferenceMultiLatent" for node in graph.values()):
        return False
    samplers = [(key, node) for key, node in graph.items() if node.get("class_type") == "KSampler"]
    if len(samplers) != 1:
        return False
    key, sampler = samplers[0]
    inputs = sampler.get("inputs")
    if not isinstance(inputs, dict) or type(inputs.get("denoise")) is not float or inputs["denoise"] != 1.0:
        return False
    normalized = {**graph, key: {**sampler, "inputs": {**inputs, "denoise": 1}}}
    return json_sha256(normalized) == digest


class ReferenceReadback(ComfyReadback):
    def graph_matches(self, prompt):
        return reference_graph_matches(prompt, self.approval)


def output_graph_sha256(encoded_graph, approval):
    graph = json.loads(encoded_graph)
    request = ImageApproval.model_validate_json(json.dumps(approval))
    fingerprints = {anchor.filename: [anchor.sha256] for anchor in request.runtime_inputs}
    for node in graph.values():
        if node.get("class_type") in {"LoadImage", "LoadImageMask"} and "is_changed" in node:
            expected = fingerprints.get(node["inputs"].get("image"))
            if expected and node["is_changed"] == expected:
                del node["is_changed"]
    return approval["graph_sha256"] if reference_graph_matches(graph, approval) else json_sha256(graph)


class ImageCandidates:
    def __init__(self, guard):
        self.guard = guard
        with closing(guard.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS comfy_reference_candidates_v1 (
                          operation_id TEXT PRIMARY KEY, approval TEXT NOT NULL, status TEXT NOT NULL,
                          evidence_sha256 TEXT, image BLOB, image_sha256 TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS comfy_reference_outputs_v1 (
                          operation_id TEXT PRIMARY KEY, evidence_sha256 TEXT NOT NULL, filename TEXT NOT NULL)""")

            db.execute("""CREATE TABLE IF NOT EXISTS comfy_edit_masks_v1 (
                operation_id TEXT PRIMARY KEY, mask BLOB NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS comfy_edit_mask_rejections_v1 (
                operation_id TEXT PRIMARY KEY, reason TEXT NOT NULL)""")

    def recent(self):
        with closing(self.guard.connect()) as db:
            rows = db.execute("""
                SELECT operation_id, status, json_extract(approval, '$.slot'),
                       json_extract(approval, '$.variant'), json_extract(approval, '$.shot_number')
                FROM comfy_reference_candidates_v1
                WHERE json_extract(approval, '$.source_sha256')=?
                ORDER BY rowid DESC LIMIT 20
            """, (read_first_episode()["source_sha256"],)).fetchall()
            parents = {}
            if rows and db.execute("SELECT 1 FROM sqlite_schema WHERE name='node_dispatch_v1'").fetchone():
                marks = ",".join("?" for _ in rows)
                parents = dict(db.execute(f"""SELECT provider_job_id, job_id FROM node_dispatch_v1
                                              WHERE namespace='comfy-image-node-v1' AND status='SUCCEEDED'
                                                AND provider_job_id IN ({marks})""", [row[0] for row in rows]))
        return [{"operation_id": operation, "status": status, "slot": slot,
                 "variant": variant or "canonical", "shot_number": shot,
                 **({"parent_operation_id": parents[operation]} if operation in parents else {})}
                for operation, status, slot, variant, shot in rows]

    def get(self, operation):
        with closing(self.guard.connect()) as db:
            row = db.execute("""SELECT operation_id, approval, status, evidence_sha256, image_sha256, reason
                                 FROM comfy_reference_candidates_v1 LEFT JOIN comfy_edit_mask_rejections_v1 USING (operation_id)
                                 WHERE operation_id=?""", (operation,)).fetchone()
        if row is None:
            return {"operation_id": operation, "status": "NOT_FOUND"}
        return {"operation_id": row[0], "approval": json.loads(row[1]), "status": row[2],
                "evidence_sha256": row[3], "image_sha256": row[4], **({"reason": row[5]} if row[5] else {})}

    def recent_story(self, operation):
        with closing(self.guard.connect()) as db:
            rows = db.execute("""
                SELECT operation_id, json_extract(approval, '$.slot')
                FROM comfy_reference_candidates_v1
                WHERE json_extract(approval, '$.story_operation_id')=? AND status='READY_FOR_REVIEW'
                ORDER BY rowid DESC LIMIT 60
            """, (operation,)).fetchall()
        return [{"operation_id": candidate, "slot": slot} for candidate, slot in rows]

    @staticmethod
    def reserved_by_workflow(db, operation):
        return (db.execute("SELECT 1 FROM sqlite_schema WHERE name='image_node_approvals_v1'").fetchone()
                and db.execute("SELECT 1 FROM image_node_approvals_v1 WHERE operation_id=?", (operation,)).fetchone())

    def submit(self, approval, graph, *, link_workflow=None, parent=None):
        check_graph(approval, graph)
        operation = str(approval.operation_id)
        wanted = approval.model_dump(mode="json")
        existing = self.get(operation)
        if existing["status"] != "NOT_FOUND":
            return existing if existing["approval"] == wanted else {"operation_id": operation, "status": "CONFLICT"}
        if link_workflow is None:
            with closing(self.guard.connect()) as db:
                if self.reserved_by_workflow(db, operation):
                    return {"operation_id": operation, "status": "BLOCKED", "reason": "WORKFLOW_IMAGE_RESERVED"}
        if quiet_hours(self.guard.clock(), approval.timeout_seconds):
            return {"operation_id": operation, "status": "BLOCKED", "reason": "QUIET_HOURS"}
        with closing(HTTPConnection("127.0.0.1", approval.port, timeout=4)) as conn:
            stats = ComfyReadback.get(conn, "/system_stats")
            if stats["system"]["comfyui_version"] != approval.comfyui_version or not any(
                device["type"] == "cuda" for device in stats["devices"]
            ):
                raise ValueError("Expected the approved local Comfy version and GPU")
            check_native_image_nodes(conn, graph)
            for anchor in approval.input_anchors:
                verify_runtime_anchor(conn, stats, anchor)
            mask_body = None
            if approval.edit_mask:
                mask_body = verify_runtime_anchor(conn, stats, approval.edit_mask)
                verified_mask(mask_body, approval)
            queue = ComfyReadback.get(conn, "/queue")
            if queue["queue_running"] or queue["queue_pending"]:
                return {"operation_id": operation, "status": "BLOCKED", "reason": "PROVIDER_BUSY"}
            try:
                headers = prompt_headers(conn)
            except (OSError, HTTPException):
                return {"operation_id": operation, "status": "BLOCKED", "reason": "HOST_COMFY_UNAVAILABLE"}
            with closing(self.guard.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if link_workflow is None and self.reserved_by_workflow(db, operation):
                    return {"operation_id": operation, "status": "BLOCKED", "reason": "WORKFLOW_IMAGE_RESERVED"}
                if approval.story_operation_id is not None:
                    from story_production import read_source

                    story, draft = read_source(db, str(approval.story_operation_id))
                    source_matches = draft is not None and story["story_sha256"] == approval.source_sha256
                    if not source_matches:
                        return {"operation_id": operation, "status": "BLOCKED", "reason": "STORY_SOURCE_CHANGED"}
                    if approval.variant == "keyframe":
                        shot = next((shot for shot in draft.shots if shot.number == approval.shot_number), None)
                        if shot is None or sorted(shot.assets) != [anchor.slot for anchor in approval.shot_anchors]:
                            return {"operation_id": operation, "status": "BLOCKED", "reason": "STORY_ANCHORS_CHANGED"}
                    elif approval.slot not in draft.assets:
                        return {"operation_id": operation, "status": "BLOCKED", "reason": "STORY_SLOT_CHANGED"}
                for anchor in approval.input_anchors:
                    if isinstance(anchor, ReferenceAnchor):
                        approved_anchor_bytes(db, approval, anchor)
                if approval.keyframe_input:
                    approved_edit_bytes(db, approval)
                lease = self.guard.reserve(db, operation, operation, approval.requested_mib, approval.timeout_seconds, parent=parent)
                if lease != "CLAIMED":
                    return {"operation_id": operation, "status": "BLOCKED", "reason": lease}
                if link_workflow is not None:
                    link_workflow(db)
                db.execute("INSERT INTO comfy_reference_candidates_v1 VALUES (?,?,'UNKNOWN',NULL,NULL,NULL)",
                           (operation, approval.model_dump_json()))
                if mask_body is not None:
                    db.execute("INSERT INTO comfy_edit_masks_v1 VALUES (?,?)", (operation, mask_body))
            try:
                conn.request("POST", "/prompt", json.dumps({"prompt": graph, "prompt_id": operation,
                             "partial_execution_targets": [approval.output_node_id],
                             "extra_data": {"extra_pnginfo": {"ls4_operation_id": operation}}}).encode(),
                             headers)
                with conn.getresponse() as response:
                    body = json.loads(response.read(65537))
                    accepted = response.status == 200 and body.get("prompt_id") == operation and body.get("node_errors") == {}
                if accepted:
                    with closing(self.guard.connect()) as db, db:
                        db.execute("UPDATE comfy_reference_candidates_v1 SET status='PROVIDER_QUEUED' "
                                   "WHERE operation_id=? AND status='UNKNOWN'", (operation,))
            except (OSError, HTTPException, ValueError, TypeError, AttributeError):
                pass
        return self.get(operation)

    def reconcile(self, operation):
        current = self.get(operation)
        if current["status"] == "PROVIDER_COMPLETED":
            self.download(operation, current["approval"], current["evidence_sha256"])
            return self.get(operation)
        if current["status"] not in {"UNKNOWN", "PROVIDER_QUEUED", "RUNNING"}:
            return current
        approval = current["approval"]
        observation = ReferenceReadback(approval).lookup(operation)
        if observation is None or observation.provider_job_id != operation:
            return current
        status, digest = observation.status, observation.evidence_sha256
        if current["status"] == "RUNNING" and status == "PROVIDER_QUEUED":
            return current
        with closing(self.guard.connect()) as db, db:
            changed = db.execute("""UPDATE comfy_reference_candidates_v1 SET status=?, evidence_sha256=?
                                    WHERE operation_id=? AND status=? AND evidence_sha256 IS ?""",
                                 (status, digest, operation, current["status"], current["evidence_sha256"])).rowcount
            if changed and status in TERMINAL:
                self.guard.release(db, operation, operation, TERMINAL[status])
        if changed and status == "PROVIDER_COMPLETED":
            self.download(operation, approval, digest)
        return self.get(operation)

    def output_filename(self, conn, operation, approval, digest):
        with closing(self.guard.connect()) as db:
            saved = db.execute("SELECT evidence_sha256, filename FROM comfy_reference_outputs_v1 WHERE operation_id=?",
                               (operation,)).fetchone()
        if saved is not None:
            if saved[0] != digest:
                raise ValueError("Comfy output locator differs from original receipt")
            return saved[1]
        detail = ComfyReadback.get(conn, f"/api/jobs/{operation}")
        if detail.get("id") != operation or json_sha256(detail) != digest:
            raise ValueError("Comfy completion receipt unavailable or changed")
        images = detail["outputs"][approval["output_node_id"]]["images"]
        if len(images) != 1:
            raise ValueError("Expected one reference image")
        image = images[0]
        name = image["filename"]
        if (not name.endswith(".png") or image["type"] != "output" or image.get("subfolder", "")
                or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for ch in name)):
            raise ValueError("Unsafe Comfy reference output")
        with closing(self.guard.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO comfy_reference_outputs_v1 VALUES (?, ?, ?)", (operation, digest, name))
        return name

    def download(self, operation, approval, digest):
        maximum = approved_reference_limit(approval)
        with closing(HTTPConnection("127.0.0.1", approval["port"], timeout=5)) as conn:
            name = self.output_filename(conn, operation, approval, digest)
            conn.request("GET", "/view?" + urlencode({"filename": name, "type": "output"}))
            with conn.getresponse() as response:
                if response.status != 200 or response.headers.get_content_type() != "image/png":
                    raise ValueError("Reference output did not return PNG")
                contents = response.read(maximum + 1)
        result = ReferenceImage.read(base64.b64encode(contents).decode(), maximum=maximum)
        with Image.open(BytesIO(contents), formats=["PNG"]) as metadata:
            if (json.loads(metadata.info["ls4_operation_id"]) != operation
                    or output_graph_sha256(metadata.info["prompt"], approval) != approval["graph_sha256"]):
                raise ValueError("Output PNG belongs to a different Comfy attempt")
        expected_size = (approval["width"], approval["height"], "image/png")
        if not approval.get("edit_mask") and (result.width, result.height, result.media_type) != expected_size:
            raise ValueError("Decoded reference differs from approval")
        with closing(self.guard.connect()) as db, db:
            if approval.get("edit_mask"):
                request = ImageApproval.model_validate_json(json.dumps(approval))
                mask_row = db.execute("SELECT mask FROM comfy_edit_masks_v1 WHERE operation_id=?", (operation,)).fetchone()
                source = db.execute("""
                    SELECT image FROM comfy_reference_candidates_v1
                    WHERE operation_id=? AND status='READY_FOR_REVIEW' AND image_sha256=?
                """, (str(request.keyframe_input.operation_id), request.keyframe_input.sha256)).fetchone()
                if not mask_row or not source or sha256(source[0]).hexdigest() != request.keyframe_input.sha256:
                    raise ValueError("Missing original image or the frozen edit mask")
                try:
                    verify_masked_pixels(source[0], contents, verified_mask(mask_row[0], request))
                except MaskOutputRejected as error:
                    changed = db.execute("""UPDATE comfy_reference_candidates_v1 SET status='FAILED'
                        WHERE operation_id=? AND status='PROVIDER_COMPLETED' AND evidence_sha256=?""",
                        (operation, digest)).rowcount
                    if changed:
                        db.execute("INSERT INTO comfy_edit_mask_rejections_v1 VALUES (?,?)", (operation, error.reason))
                    return
            db.execute("""UPDATE comfy_reference_candidates_v1 SET status='READY_FOR_REVIEW', image=?, image_sha256=?
                          WHERE operation_id=? AND status='PROVIDER_COMPLETED' AND evidence_sha256=?""",
                       (contents, result.metadata()["sha256"], operation, digest))

    def reviewed_bytes(self, operation):
        receipt = self.get(operation)
        if receipt["status"] != "READY_FOR_REVIEW":
            raise ValueError("Only a decoded and reviewed Comfy candidate can be adopted")
        with closing(self.guard.connect()) as db:
            body = db.execute("SELECT image FROM comfy_reference_candidates_v1 WHERE operation_id=?", (operation,)).fetchone()[0]
        encoded = base64.b64encode(body).decode()
        image = ReferenceImage.read(encoded, maximum=approved_reference_limit(receipt["approval"]))
        if image.metadata()["sha256"] != receipt["image_sha256"]:
            raise ValueError("Candidate bytes changed")
        return receipt, body

    def adopt(self, operation, asset_operation, replaces, rights):
        receipt, body = self.reviewed_bytes(operation)
        approval = receipt["approval"]
        if approval.get("story_operation_id"):
            raise ValueError("Adopt this reference in its original story")
        if approval.get("variant") in {"profile", "expression", "keyframe"}:
            raise ValueError("Keep the derivative under its original candidate ID; it cannot replace the canonical character")
        source = "Local ComfyUI image candidate"
        if approval.get("photo"):
            photo = approval["photo"]
            source = photo["source_url"]
            license_name = photo["license"]
            rights = f'{photo["credit"]}. {license_name} ({PHOTO_LICENSES[license_name]}). Edited in ComfyUI. {rights}'
        encoded = base64.b64encode(body).decode()
        upload = AssetUpload.model_validate_json(json.dumps({"operation_id": asset_operation, "replaces": replaces,
            "source_sha256": approval["source_sha256"], "slot": approval["slot"], "source": source,
            "rights": rights, "local_use_confirmed": True, "content": encoded,
            "generation": ImageGeneration(engine="Comfy", evidence="Comfy prompt " + operation).model_dump()}))
        request = ImageApproval.model_validate_json(json.dumps(approval)) if "anchor" in approval else None
        return EpisodeAssets(self.guard.db_uri).save(
            upload, verify_predecessor=(lambda db: approved_anchor_bytes(db, request)) if request else None,
        )

    def bind_edit(self, approval, template, input_dir, output, *, photo_file=None, guide_file=None, mask_file=None):
        anchors = approval.input_anchors
        slots = [anchor.slot for anchor in anchors]
        required = template.get("required_anchor_slots") or [template.get("required_anchor_slot")]
        if not anchors or required != slots:
            raise ValueError("Edit template and approved anchor slots differ")
        if bool(approval.photo) != (photo_file is not None):
            raise ValueError("A photo edit requires the licensed local photo file")
        if bool(approval.guide) != (guide_file is not None):
            raise ValueError("A geometry guide edit requires a local PNG")
        if bool(approval.edit_mask) != (mask_file is not None):
            raise ValueError("A masked edit requires the approved local mask")
        graph = deepcopy(template["prompt"])
        placeholders = {"__BIND_APPROVED_COMFY_" + anchor.slot + "__": anchor.filename for anchor in approval.runtime_inputs}
        for node in graph.values():
            if node["class_type"] in {"LoadImage", "LoadImageMask"}:
                placeholder = node["inputs"].get("image")
                if placeholder not in placeholders:
                    raise ValueError("Expected an unbound template with one input per approved reference")
                node["inputs"]["image"] = placeholders.pop(placeholder)
        if placeholders:
            raise ValueError("Edit template omits an approved reference")
        approval = approval.model_copy(update={"graph_sha256": json_sha256(graph)})
        check_graph(approval, graph)
        if not input_dir.is_absolute() or any(plain_entry(folder, S_ISDIR) is None for folder in (input_dir, *input_dir.parents)):
            raise ValueError("Expected the absolute, isolated Comfy input folder")
        if approval.photo:
            body = bounded_read(photo_file, MAX_BYTES)
            if sha256(body).hexdigest() != approval.photo.sha256:
                raise ValueError("The photo differs from the registered SHA-256")
            if ReferenceImage.read(base64.b64encode(body).decode()).media_type != approval.photo.media_type:
                raise ValueError("The photo media type differs from approval")
            staged = [(approval.photo, body)]
        else:
            with closing(self.guard.connect()) as db:
                db.execute("BEGIN")
                staged = [(anchor, approved_anchor_bytes(db, approval, anchor))
                          for anchor in anchors if isinstance(anchor, ReferenceAnchor)]
                if approval.keyframe_input:
                    staged.append((approval.keyframe_input, approved_edit_bytes(db, approval)))
        if approval.guide:
            body = bounded_read(guide_file, MAX_BYTES)
            if sha256(body).hexdigest() != approval.guide.sha256:
                raise ValueError("The geometry guide differs from the registered SHA-256")
            if ReferenceImage.read(base64.b64encode(body).decode()).media_type != "image/png":
                raise ValueError("The geometry guide must decode as PNG")
            if approval.guide_as_latent:
                with Image.open(BytesIO(body)) as image:
                    if image.size != (approval.width, approval.height):
                        raise ValueError("The redraw guide must match the approved output dimensions")
            staged.append((approval.guide, body))
        if mask_file is not None:
            mask_body = bounded_read(mask_file, MAX_BYTES)
            verified_mask(mask_body, approval)
            staged.append((approval.edit_mask, mask_body))
        for anchor, body in staged:
            destination = input_dir / anchor.filename
            try:
                with destination.open("xb") as stream:
                    stream.write(body)
            except FileExistsError:
                if bounded_read(destination, MAX_BYTES) != body:
                    raise ValueError("The staged anchor already exists with different bytes") from None
        output.mkdir(exist_ok=False)
        (output / "approval.json").write_text(approval.model_dump_json(indent=2) + "\n", encoding="utf-8")
        (output / "workflow.json").write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"status": "BOUND_NOT_SUBMITTED", "operation_id": str(approval.operation_id),
                "inputs": [anchor.filename for anchor in approval.runtime_inputs]}

    def bind_shot(self, operation, template, input_dir, output, *, port, requested_mib, timeout_seconds, guide=None,
                  guide_as_latent=False, guide_redraw_steps=2, edit_keyframe=None, mask=None):
        episode = read_first_episode()
        shot = template["shot_number"]
        if (type(shot) is not int or not 1 <= shot <= len(episode["plan"]["shots"])
                or template["episode_sha256"] != episode["source_sha256"]):
            raise ValueError("Template does not match the locked episode")
        slots = episode["plan"]["shots"][shot - 1]["references"]
        with closing(self.guard.connect()) as db:
            db.execute("BEGIN")
            bindings = freeze_references(db, episode)
            parent = pin_comfy_image(db, edit_keyframe, episode, bindings) if edit_keyframe else None
        if edit_keyframe and (guide or not parent or parent.get("shot_number") != shot):
            raise ValueError("Select a verified keyframe from this shot without a geometry guide")
        if mask is not None and not parent:
            raise ValueError("A mask requires an original edit keyframe")
        edit_input = keyframe_edit_input(parent) if parent else None
        edit_mask = ImageEditMask(sha256=sha256(bounded_read(mask, MAX_BYTES)).hexdigest()) if mask else None
        anchors = []
        for slot in slots:
            binding = bindings[slot]
            if not has_image_generation(binding):
                raise ValueError(f"Missing approved generated reference for {slot}")
            anchors.append({"slot": slot, "asset_operation_id": binding["operation_id"],
                            "sha256": binding["sha256"], "media_type": binding["media_type"]})
        geometry = None
        if guide_as_latent and not guide:
            raise ValueError("The redraw requires a geometry guide")
        if guide_redraw_steps not in (2, 3) or (not guide_as_latent and guide_redraw_steps != 2):
            raise ValueError("Select two or three redraw steps for a geometry latent")
        if guide:
            image, manifest = guide
            raw = bounded_read(manifest, 128_000)
            record = json.loads(raw)
            digest = sha256(bounded_read(image, MAX_BYTES)).hexdigest()
            if record["role"] != "AUXILIARY_COMFY_GUIDANCE_ONLY" or record["shot"] != shot:
                raise ValueError("The geometry guide is for a different shot")
            if record["preview_sha256s"].get(image.name) != digest:
                raise ValueError("The geometry guide does not match its receipt SHA-256")
            geometry = GeometryGuide(shot=shot, sha256=digest, source_p01_sha256=record["source_p01_sha256"],
                                     receipt_sha256=sha256(raw).hexdigest())
        if geometry or edit_input:
            slot = "GUIDE" if geometry else "EDIT"
            template = deepcopy(template)
            template["required_anchor_slots"] = [*template["required_anchor_slots"], slot]
            graph = template["prompt"]
            load_id, encode_id, ref_id = (str(max(map(int, graph)) + offset) for offset in (1, 2, 3))
            vae_id, = (key for key, node in graph.items() if node["class_type"] == "VAELoader")
            guider, = (node["inputs"] for node in graph.values() if node["class_type"] == "CFGGuider")
            graph[load_id] = {"class_type": "LoadImage", "inputs": {"image": "__BIND_APPROVED_COMFY_" + slot + "__"}}
            graph[encode_id] = {"class_type": "VAEEncode", "inputs": {"pixels": [load_id, 0], "vae": [vae_id, 0]}}
            graph[ref_id] = {"class_type": "ReferenceLatent",
                             "inputs": {"conditioning": guider["positive"], "latent": [encode_id, 0]}}
            guider["positive"] = [ref_id, 0]
        graph = template["prompt"]
        output_node, = (key for key, node in graph.items() if node["class_type"] == "SaveImage")
        dimensions, = (node["inputs"] for node in graph.values() if node["class_type"] == "EmptyFlux2LatentImage")
        if edit_mask:
            mask_id, merge_id = (str(max(map(int, graph)) + offset) for offset in (1, 2))
            graph[mask_id] = {"class_type": "LoadImageMask",
                              "inputs": {"image": "__BIND_APPROVED_COMFY_MASK__", "channel": "red"}}
            save_inputs = graph[output_node]["inputs"]
            graph[merge_id] = {"class_type": "ImageCompositeMasked", "inputs": {
                "destination": [load_id, 0], "source": save_inputs["images"], "mask": [mask_id, 0],
                "x": 0, "y": 0, "resize_source": False,
            }}
            save_inputs["images"] = [merge_id, 0]
        if guide_as_latent:
            empty_id, = (key for key, node in graph.items() if node["class_type"] == "EmptyFlux2LatentImage")
            schedule_id, = (key for key, node in graph.items() if node["class_type"] == "Flux2Scheduler")
            sampler, = (node["inputs"] for node in graph.values() if node["class_type"] == "SamplerCustomAdvanced")
            graph[empty_id] = {"class_type": "SplitSigmas",
                               "inputs": {"sigmas": [schedule_id, 0], "step": 4 - guide_redraw_steps}}
            sampler.update(latent_image=[encode_id, 0], sigmas=[empty_id, 1])
        approval = ImageApproval.model_validate_json(json.dumps({
            "operation_id": operation, "source_sha256": episode["source_sha256"], "graph_sha256": json_sha256(graph),
            "slot": "SHOT", "variant": "keyframe", "shot_number": shot, "shot_anchors": anchors,
            "output_node_id": output_node, "width": dimensions["width"], "height": dimensions["height"],
            "port": port, "comfyui_version": "0.45.0", "requested_mib": requested_mib, "timeout_seconds": timeout_seconds,
            "guide": geometry.model_dump(mode="json") if geometry else None,
            "guide_as_latent": guide_as_latent, "keyframe_input": edit_input, "edit_mask": edit_mask.model_dump(mode="json") if edit_mask else None,
        }))
        return self.bind_edit(approval, template, input_dir, output, guide_file=guide[0] if guide else None, mask_file=mask)

    def hold_edit(self, approval, input_dir, slot=None):
        from development.hold_comfy_start_image import hold_until_settled

        anchors = [item for item in approval.runtime_inputs if slot is None or item.slot == slot]
        if len(anchors) != 1 or not input_dir.is_absolute():
            raise ValueError("Select one approved anchor slot and an absolute input folder")
        anchor = anchors[0]
        if isinstance(anchor, ReferenceAnchor):
            with closing(self.guard.connect()) as db:
                approved_anchor_bytes(db, approval, anchor)
        if isinstance(anchor, KeyframeEditInput):
            with closing(self.guard.connect()) as db:
                db.execute("BEGIN")
                approved_edit_bytes(db, approval)
        operation = str(approval.operation_id)
        wanted = approval.model_dump(mode="json")

        def observe():
            result = self.get(operation)
            if (result["status"] in {*TERMINAL, "READY_FOR_REVIEW"} and result.get("approval") == wanted
                    and result.get("evidence_sha256")):
                return result
            return None

        return hold_until_settled(input_dir / anchor.filename, anchor.sha256, observe,
                                  lambda: print(json.dumps({"status": "LOCKED", "operation_id": operation, "slot": anchor.slot}), flush=True),
                                  lambda: sleep(2), media_type=anchor.media_type)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    submit = commands.add_parser("submit")
    submit.add_argument("approval", type=Path)
    submit.add_argument("graph", type=Path)
    hold = commands.add_parser("hold-edit")
    hold.add_argument("approval", type=Path)
    hold.add_argument("input_dir", type=Path)
    hold.add_argument("--slot")
    bind = commands.add_parser("bind-edit")
    bind.add_argument("approval", type=Path)
    bind.add_argument("template", type=Path)
    bind.add_argument("input_dir", type=Path)
    bind.add_argument("output", type=Path)
    bind.add_argument("--photo-file", type=Path)
    shot = commands.add_parser("bind-shot")
    shot.add_argument("operation", type=canonical_id)
    shot.add_argument("template", type=Path)
    shot.add_argument("input_dir", type=Path)
    shot.add_argument("output", type=Path)
    shot.add_argument("--port", type=int, required=True)
    shot.add_argument("--requested-mib", type=int, required=True)
    shot.add_argument("--timeout-seconds", type=int, required=True)
    shot.add_argument("--guide", type=Path, nargs=2, metavar=("PNG", "RECEIPT"))
    shot.add_argument("--edit-keyframe", type=canonical_id)
    shot.add_argument("--mask", type=Path)
    for name in ("get", "reconcile", "preview", "adopt"):
        action = commands.add_parser(name)
        action.add_argument("operation", type=canonical_id)
        if name == "preview":
            action.add_argument("output", type=Path)
        if name == "adopt":
            action.add_argument("asset_operation", type=canonical_id)
            action.add_argument("--replaces", type=canonical_id)
            action.add_argument("--rights", required=True)
    args = parser.parse_args()
    try:
        uri = (args.data_dir.resolve() / "receipts.sqlite3").as_uri()
        jobs = ImageCandidates(GPUResourceGuard(uri))
        if args.action == "submit":
            result = jobs.submit(ImageApproval.model_validate_json(bounded_read(args.approval, 64000)),
                                 json.loads(bounded_read(args.graph, 512000)))
        elif args.action == "hold-edit":
            result = jobs.hold_edit(ImageApproval.model_validate_json(bounded_read(args.approval, 64000)), args.input_dir, args.slot)
        elif args.action == "bind-edit":
            result = jobs.bind_edit(ImageApproval.model_validate_json(bounded_read(args.approval, 64000)),
                                    json.loads(bounded_read(args.template, 512000)), args.input_dir, args.output,
                                    photo_file=args.photo_file)
        elif args.action == "bind-shot":
            result = jobs.bind_shot(args.operation, json.loads(bounded_read(args.template, 512000)),
                                    args.input_dir, args.output, port=args.port, requested_mib=args.requested_mib,
                                    timeout_seconds=args.timeout_seconds, guide=args.guide, edit_keyframe=args.edit_keyframe, mask=args.mask)
        elif args.action == "preview":
            result, body = jobs.reviewed_bytes(args.operation)
            with args.output.open("xb") as stream:
                stream.write(body)
        elif args.action == "adopt":
            result = jobs.adopt(args.operation, args.asset_operation, args.replaces, args.rights)
        else:
            result = getattr(jobs, args.action)(args.operation)
    except (OSError, HTTPException, KeyError, TypeError, ValueError, sqlite3.Error) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
