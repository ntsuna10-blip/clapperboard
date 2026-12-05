"""CPU-only, frame-addressed artwork compositing using the existing FFmpeg."""
from pathlib import Path

from clapperboard import plugins
from clapperboard.produce import ProduceError, sha256

NAME = "ffmpeg-motion-graphic"


def artwork(base, item, *, work_relative=False):
    if not isinstance(item, dict) or set(item) != {"source", "sha256", "license"}:
        raise ProduceError("motion_artwork requires source, sha256 and license")
    source, expected, license_name = (item[key] for key in ("source", "sha256", "license"))
    if not all(isinstance(value, str) and value.strip() for value in (source, expected, license_name)):
        raise ProduceError("motion_artwork fields must be nonempty strings")
    path = (base / source).resolve()
    if work_relative and (Path(source).is_absolute() or not path.is_relative_to(base)):
        raise ProduceError("motion_artwork must be relative to the work directory")
    if path.suffix.lower() != ".png" or sha256(path) != expected:
        raise ProduceError("motion_artwork requires a PNG matching its SHA-256")
    with path.open("rb") as stream:
        header = stream.read(26)
    if (len(header) != 26 or header[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            or any(not 1 <= int.from_bytes(header[offset:offset + 4], "big") <= 8192 for offset in (16, 20))):
        raise ProduceError("motion_artwork requires a valid PNG no larger than 8192 pixels per side")
    return item | {"source": str(path)}


def identity():
    return plugins.builtin_identity(Path(__file__), NAME, "clapperboard.motion_graphics:plan")


def plan(spec, run_dir, action, tools):
    """Extend a trusted edit command and graph, then return the standard process plan."""
    if action != "compose":
        raise ValueError("motion graphic planner only supports compose")
    cue = spec["cue"]
    start, end, fade = (cue[key] for key in ("start", "end", "fade_frames"))
    fps = spec["fps"]
    index = tools["index"]
    graph = tools["graph"]
    artwork = f"[{index}:v:0]format=rgba"
    if fade:
        artwork += (f",fade=t=in:s={start}:n={fade}:alpha=1"
                    f",fade=t=out:s={end - fade}:n={fade}:alpha=1")
    graph.append(artwork + "[graphic]")
    burn = tools["burn"]
    graph.append(f"[vbase][graphic]overlay=shortest=1:enable='gte(n,{start})*lt(n,{end})'"
                 f"{',' + burn if burn else ''}[v]")
    tools["script"].write_text(";\n".join(graph), encoding="utf-8")
    inputs = [*tools["inputs"], "-f", "image2", "-pattern_type", "none", "-c:v", "png",
              "-framerate", str(fps), "-loop", "1", "-i", tools["source"]]
    cmd = [*tools["prefix"], *inputs, *tools["suffix"]]
    return {"cmd": list(map(str, cmd)), "cwd": run_dir, "env": {}, "progress_spec": None}
