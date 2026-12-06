"""Pinned local depth estimation and video control model evidence."""


from clapperboard.produce import sha256


MODELS = {
    "da3-small": {
        "repository": "Comfy-Org/Depth-Anything-3",
        "revision": "8265be070134dc7459217308cdc03109bde199b0",
        "path": "geometry_estimation/depth_anything_3_small.safetensors",
        "sha256": "9c0a53d157c5b315d4c82908a43d93eeaa3a9ac3de9d15c2b4242ef46b5508ad",
        "license": "Apache-2.0",
        "license_source": ("https://raw.githubusercontent.com/ByteDance-Seed/Depth-Anything-3/"
                           "3d835ec1a5802d64a8b8b15f817a1ab54809bfe4/LICENSE"),
        "license_sha256": "78446e29c48900cda82620a8df183cca61f0a595e05a49d0401a5fd604dd1870",
    },
    "wan-vace-1.3b": {
        "repository": "Comfy-Org/Wan-2.1",
        "revision": "d6258323e18f14c60d37899da97ca555f3118259",
        "path": "diffusion_models/wan2.1_vace_1.3B_fp16.safetensors",
        "repository_prefix": "split_files/",
        "sha256": "640ccc0577e6a5d4bb15cd91b11b699ef914fc55f126c5a1c544e152130784f2",
        "license": "Apache-2.0",
        "license_source": ("https://huggingface.co/Wan-AI/Wan2.1-VACE-1.3B/resolve/"
                           "574e6a744642ce3bee319afc31496b88bde8aac4/LICENSE.txt"),
        "license_sha256": "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
    },
}


def control_workflow(image, model, *, depth):
    """Produce a DA3 depth image or BiRefNet foreground mask from one RGB reference."""
    from pathlib import Path

    from clapperboard.visual import add_node

    graph = {}
    source = add_node(graph, "LoadImage", image=image)
    name = Path(model).name
    if depth:
        loader = add_node(graph, "LoadDA3Model", model_name=name, weight_dtype="default")
        geometry = add_node(graph, "DA3Inference", da3_model=loader, image=source, resolution=504,
                            resize_method="upper_bound_resize", mode="mono")
        image = add_node(graph, "DA3Render", da3_geometry=geometry, output="depth",
                         **{"output.normalization": "v2_style", "output.apply_sky_clip": False})
    else:
        loader = add_node(graph, "LoadBackgroundRemovalModel", bg_removal_name=name)
        mask = add_node(graph, "RemoveBackground", bg_removal_model=loader, image=source)
        image = add_node(graph, "MaskToImage", mask=mask)
    save = add_node(graph, "SaveImage", images=image, filename_prefix="control")
    return graph, save[0]


def verify_installation(models_directory):
    """Return provenance only after both weights and license texts match the pins."""
    from clapperboard import dependencies

    roots = dependencies.model_search_roots(models_directory)
    installed = {}
    for name, model in MODELS.items():
        weight = next((root / model["path"] for root in roots if (root / model["path"]).is_file()),
                      roots[0] / model["path"])
        weight = dependencies.safe_model_path(weight)
        root = next(root for root in roots if weight.is_relative_to(root))
        license_file = weight.with_name(weight.name + ".LICENSE.txt")
        for label, path, expected in (("weight", weight, model["sha256"]),
                                      ("license", license_file, model["license_sha256"])):
            if not path.is_file() or sha256(path) != expected:
                raise ValueError(f"Depth control requires the verified {label} for {name} at {path}")
        repository_path = model.get("repository_prefix", "") + model["path"]
        source = f"https://huggingface.co/{model['repository']}/resolve/{model['revision']}/{repository_path}"
        installed[name] = model | {
            "source": source,
            "license_path": license_file.relative_to(root).as_posix(),
            "bytes": weight.stat().st_size,
        }
    return {"schema": "clapperboard-depth-control-install/1", "models": installed}
