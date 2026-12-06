"""Offline ComfyUI graph for Krea 2 Identity Edit V2."""

from pathlib import Path

from clapperboard import visual
from clapperboard.visual import add_node, loaders
from clapperboard.produce import sha256


IDENTITY_MODELS = {
    "unet": visual.MODEL_FILES["unet_name"],
    "clip": visual.MODEL_FILES["clip_name"],
    "vae": "vae/qwen_image_vae.safetensors",
    "lora": "loras/krea2_identity_edit_v2.safetensors",
}
NODE = "comfyui-krea2edit"
NODE_COMMIT = "13ef60f20828949becada815d3cbc371eb5ccaab"
NODE_SHA256 = "20c89b7ac7a8c911c05a983b0c1b2b519b7feb7387d2f9d2cb6134ef1731bf77"
WEIGHT_COMMIT = "f33b26291c640e8ec50b0da420bfee3c9a660daa"
WEIGHT_SHA256 = "c53843f9451963a6cb3c22dc4975205056b93a6575fb9347dd2bc6e055ef9877"
WEIGHT_REPO = "https://huggingface.co/conradlocke/krea2-identity-edit"
LICENSE = {
    "node": "Apache-2.0",
    "node_commit": NODE_COMMIT,
    "node_sha256": NODE_SHA256,
    "weight": "Identity Edit V2 License and Krea 2 Community License",
    "weight_revision": WEIGHT_COMMIT,
    "weight_source": f"{WEIGHT_REPO}/resolve/{WEIGHT_COMMIT}/krea2_identity_edit_v2.safetensors",
    "terms": f"{WEIGHT_REPO}/blob/{WEIGHT_COMMIT}/LICENSE_V2.md",
    "base_terms": f"{WEIGHT_REPO}/blob/{WEIGHT_COMMIT}/LICENSE.pdf",
    "use": "Noncommercial evaluation only. Commercial use requires the V2 publisher's written license.",
    "krea_enterprise": "Also required for commercial use at US$1 million or more in company-wide annual revenue.",
}

ALIGNED = "aligned (trained)"
BESIDE = "beside (right of target)"


def checked_node(runtime=None):
    path = (Path(runtime or visual.RUNTIME) / "custom_nodes" / NODE).resolve()
    module = path / "__init__.py"
    if not module.is_file() or sha256(module) != NODE_SHA256:
        raise ValueError(f"Krea2Edit requires the audited v2.0.0 custom node at {path}")
    return path


def installed_models(model_root=None):
    from clapperboard import dependencies

    result=dependencies.require("image_edit",preferred="krea2-identity-edit",accept_license=True,
                                _roots=dependencies.execution_roots(model_root,runtime=visual.RUNTIME))
    lora=Path(result["files"]["lora"])
    if sha256(lora)!=WEIGHT_SHA256:
        raise ValueError(f"Krea2Edit requires the verified Identity Edit V2 weight at {lora}")
    return result["files"]


def identity_workflow(images, prompt, width, height, seed, *, steps=8, ref_boost=2.0,
                      grounding_px=768, ref_position=None, lora_strength=1.0):
    """Use one subject reference, or one scene followed by one subject."""
    if isinstance(images, str) or len(images) not in (1, 2):
        raise ValueError("Krea 2 Identity Edit needs one subject or a scene and a subject")

    graph = {}
    unet, clip, vae = loaders(graph, IDENTITY_MODELS, "krea2")
    model = add_node(graph, "LoraLoaderModelOnly", model=unet,
                     lora_name=Path(IDENTITY_MODELS["lora"]).name, strength_model=lora_strength)
    target = add_node(graph, "EmptySD3LatentImage", width=width, height=height, batch_size=1)
    image = add_node(graph, "LoadImage", image=images[0])
    latent = add_node(graph, "VAEEncode", pixels=image, vae=vae)
    grounding = {"clip": clip, "image": image, "grounding_px": grounding_px}
    source = {"source_image": image, "source_latent": latent}
    if len(images) == 2:
        subject = add_node(graph, "LoadImage", image=images[1])
        subject_latent = add_node(graph, "VAEEncode", pixels=subject, vae=vae)
        grounding["image_b"] = subject
        source.update(source_image_b=subject, source_latent_b=subject_latent)
        default_position = BESIDE
    else:
        default_position = ALIGNED

    patched = add_node(graph, "Krea2EditModelPatch", model=model, vae=vae, target_latent=target,
                       fit_mode="fit", ref_boost=ref_boost, ref_boost_a=1.0,
                       ref_position=ref_position or default_position, ref_position_a=ALIGNED, **source)
    positive = add_node(graph, "Krea2EditGroundedEncode", prompt=prompt, **grounding)
    negative = add_node(graph, "Krea2EditGroundedEncode", prompt="", **grounding)
    sample = add_node(graph, "KSampler", model=patched, positive=positive, negative=negative,
                      latent_image=target, seed=seed, steps=steps, cfg=1.0,
                      sampler_name="euler", scheduler="simple", denoise=1.0)
    decoded = add_node(graph, "VAEDecode", samples=sample, vae=vae)
    output = add_node(graph, "SaveImage", images=decoded, filename_prefix="krea2_identity_edit")
    return graph, output[0]
