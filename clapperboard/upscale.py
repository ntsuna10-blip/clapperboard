"""Opt-in, frame-independent upscaling for image-first delivery."""
from pathlib import Path

from clapperboard import visual
from clapperboard.produce import sha256


REALESRGAN = "realesrgan-x2"
WEIGHT = "RealESRGAN_x2plus.pth"
WEIGHT_SHA256 = "49fafd45f8fd7aa8d31ab2a22d14d91b536c34494a5cfe31eb5d89c2fa266abb"
SOURCE = "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth"


def setting(spec):
    name = spec["production"].get("delivery_upscale", "lanczos")
    if name not in ("lanczos", REALESRGAN):
        raise ValueError(f"Unsupported production.delivery_upscale: {name}")
    return name


def checked_weight():
    path = (visual.RUNTIME / "models" / "upscale_models" / WEIGHT).resolve()
    if not path.is_file() or sha256(path) != WEIGHT_SHA256:
        raise ValueError(f"RealESRGAN requires the verified v0.2.1 model at {path}")
    return path


def enlarges(sample_size, output_size):
    return any(target > source for target, source in zip(output_size, sample_size))


def output_pixels(graph, pixels, sample_size, output_size, method):
    from clapperboard.visual import add_node

    if output_size is None or output_size == sample_size:
        return pixels
    if method == REALESRGAN and enlarges(sample_size, output_size):
        model = add_node(graph, "UpscaleModelLoader", model_name=WEIGHT)
        pixels = add_node(graph, "ImageUpscaleWithModel", upscale_model=model, image=pixels)
    return add_node(graph, "ImageScale", image=pixels, upscale_method="lanczos",
                    width=output_size[0], height=output_size[1], crop="center")
