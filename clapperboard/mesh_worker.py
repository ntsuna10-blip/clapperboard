"""Local, isolated inference entry point for pinned upstream mesh engines."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import time
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import ModuleType


def _triposr_marching_cubes(volume, threshold):
    import numpy as np
    import torch
    from skimage.measure import marching_cubes

    density = volume.detach().to(device='cpu', dtype=torch.float32).numpy()
    vertices, faces, _, _ = marching_cubes(
        density, level=threshold, gradient_direction='ascent',
        method='lorensen', allow_degenerate=False,
    )
    # TripoSR reverses native torchmcubes' XYZ output back to volume axis order.
    return (
        torch.from_numpy(np.ascontiguousarray(vertices[:, ::-1])),
        torch.from_numpy(np.ascontiguousarray(faces, dtype=np.int64)),
    )


def _unsupported(*args, **kwargs):
    raise RuntimeError('This isolated worker does not run background removal or Flash Decoder')


def _triposr(args, image, torch, device):
    cube_module = ModuleType('torchmcubes')
    cube_module.marching_cubes = _triposr_marching_cubes
    sys.modules['torchmcubes'] = cube_module

    # tsr.utils imports rembg at load time even when the input is already composited.
    rembg_module = ModuleType('rembg')
    rembg_module.remove = _unsupported
    rembg_module.new_session = _unsupported
    sys.modules['rembg'] = rembg_module

    from tsr.system import TSR

    if args.dino_config is not None:
        from tsr.models.tokenizers import image as tokenizer

        hub_download = tokenizer.hf_hub_download

        def dino_config_path(*, repo_id, filename):
            if repo_id == 'facebook/dino-vitb16' and filename == 'config.json':
                return str(args.dino_config)
            return hub_download(repo_id=repo_id, filename=filename, local_files_only=True)

        tokenizer.hf_hub_download = dino_config_path
    try:
        model = TSR.from_pretrained(
            str(args.weights), config_name='config.yaml', weight_name='model.ckpt',
        ).eval().to(device)
    finally:
        if args.dino_config is not None:
            tokenizer.hf_hub_download = hub_download

    model.renderer.set_chunk_size(args.chunk_size)
    with torch.no_grad():
        scene_codes = model([image], device=device)
        return model.extract_mesh(scene_codes, has_vertex_color=True, resolution=args.resolution)[0]


def _triposg(args, image, torch, device):
    # Upstream imports DiffDMC in both decoder modes. Its hierarchical decoder never calls it.
    diso_module = ModuleType('diso')
    diso_module.DiffDMC = _unsupported
    sys.modules['diso'] = diso_module

    from triposg.pipelines.pipeline_triposg import TripoSGPipeline

    pipeline = TripoSGPipeline.from_pretrained(
        str(args.weights), torch_dtype=torch.float16, use_safetensors=True, local_files_only=True,
    ).to(device)
    output = pipeline(
        image=image, generator=torch.Generator(device=device).manual_seed(args.seed),
        num_inference_steps=args.steps, use_flash_decoder=False,
        dense_octree_depth=args.dense_octree_depth,
        hierarchical_octree_depth=args.hierarchical_octree_depth,
    )
    return output.meshes[0]


def _read_image(source, engine):
    from PIL import Image, ImageOps

    background = 128 if engine == 'triposr' else 255
    with Image.open(source) as original:
        image = ImageOps.exif_transpose(original).convert('RGBA')
        matte = Image.new('RGBA', image.size, (background, background, background, 255))
        return Image.alpha_composite(matte, image).convert('RGB')


def _write_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        name = Path(temporary.name)
        try:
            temporary.write(data)
            temporary.close()
            name.replace(path)
        finally:
            temporary.close()
            name.unlink(missing_ok=True)


def _run(args):
    import numpy as np
    import torch

    if not torch.cuda.is_available():
        raise RuntimeError('CUDA is required in the isolated mesh environment')
    device = 'cuda:0'
    torch.cuda.init()
    torch.cuda.reset_peak_memory_stats(device)
    start = time.perf_counter()
    sys.path.insert(0, str(args.upstream))
    image = _read_image(args.source, args.engine)
    engine = _triposr if args.engine == 'triposr' else _triposg
    mesh = engine(args, image, torch, device)
    torch.cuda.synchronize(device)
    if not len(mesh.faces) or not len(mesh.vertices) or not np.isfinite(mesh.vertices).all():
        raise RuntimeError(f'{args.engine} returned an empty or invalid mesh')
    _write_bytes(args.output, mesh.export(file_type='glb'))
    return {
        'engine': args.engine,
        'device': torch.cuda.get_device_name(device),
        'compute_capability': list(torch.cuda.get_device_capability(device)),
        'torch': torch.__version__,
        'cuda': torch.version.cuda,
        'mesh_extraction': 'lorensen-cpu' if args.engine == 'triposr' else 'hierarchical-lewiner-cpu',
        'seconds': round(time.perf_counter() - start, 3),
        'peak_allocated_bytes': torch.cuda.max_memory_allocated(device),
        'vertices': len(mesh.vertices),
        'faces': len(mesh.faces),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('engine', choices=('triposr', 'triposg'))
    parser.add_argument('source', type=Path, help='Preframed input PNG with optional transparency')
    parser.add_argument('output', type=Path, help='Destination GLB')
    parser.add_argument('--upstream', type=Path, required=True, help='Trusted local upstream checkout')
    parser.add_argument('--weights', type=Path, required=True, help='Local model directory')
    parser.add_argument('--metrics', type=Path, help='Also write metrics JSON to this path')
    parser.add_argument('--dino-config', type=Path, help='TripoSR DINO config JSON from the pinned model repository')
    parser.add_argument('--resolution', type=int, default=256, help='TripoSR marching cubes resolution')
    parser.add_argument('--chunk-size', type=int, default=8192, help='TripoSR decoder query chunk size')
    parser.add_argument('--seed', type=int, default=42, help='TripoSG sampling seed')
    parser.add_argument('--steps', type=int, default=50, help='TripoSG denoising steps')
    parser.add_argument('--dense-octree-depth', type=int, default=8, help='TripoSG dense grid depth')
    parser.add_argument('--hierarchical-octree-depth', type=int, default=9, help='TripoSG final grid depth')
    args = parser.parse_args(argv)
    if not args.source.is_file() or not args.upstream.is_dir() or not args.weights.is_dir():
        parser.error('Local source image, upstream checkout, and model directory must exist')
    if args.dino_config is not None and not args.dino_config.is_file():
        parser.error('Local DINO config file must exist')
    if args.output.suffix.lower() != '.glb':
        parser.error('Output filename must end in .glb')
    if args.metrics and args.metrics.resolve() in (args.source.resolve(), args.output.resolve()):
        parser.error('Metrics destination must differ from both the source and output')
    if args.resolution < 2 or args.chunk_size < 1 or args.steps < 1:
        parser.error('Resolution must be at least 2, and chunk size and steps must be positive')
    if not 1 <= args.dense_octree_depth <= args.hierarchical_octree_depth:
        parser.error('Octree depths must be positive and final depth must be at least the dense depth')
    if args.source.resolve() == args.output.resolve():
        parser.error('Output destination must differ from the source')
    args.upstream = args.upstream.resolve()
    args.weights = args.weights.resolve()
    os.environ['HF_HUB_OFFLINE'] = '1'
    sys.dont_write_bytecode = True
    # Fully local runs need no shared Hugging Face cache, including Transformers cache migration.
    local_assets = args.engine == 'triposg' or args.dino_config is not None
    temporary_cache = local_assets and not os.getenv('HF_HOME')
    cache = TemporaryDirectory() if temporary_cache else contextlib.nullcontext()
    with cache as cache_path, contextlib.redirect_stdout(sys.stderr):
        if cache_path is not None:
            os.environ['HF_HOME'] = cache_path
        metrics = _run(args)
    report = json.dumps(metrics)
    if args.metrics:
        _write_bytes(args.metrics, (report + '\n').encode('utf-8'))
    print(report)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
