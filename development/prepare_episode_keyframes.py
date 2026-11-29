"""Prepare shareable, version-bound Comfy keyframe bundles for the locked first episode."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from comfy_reference import ImageCandidates
from development.local_comfy_trial import write_new
from episode_animatic import bounded_read
from gpu_guard import GPUResourceGuard
from production_plan import read_first_episode


PROMPTS = Path(__file__).resolve().parents[1] / "production" / "ep01_keyframe_prompts.json"
QUALITY_PROMPTS = PROMPTS.with_name("ep01_keyframe_prompts_quality.json")


def keyframe_graph(prototype, slots, prompt, seed, prefix):
    graph = deepcopy(prototype)
    if any(node["class_type"] == "ReferenceMultiLatent" for node in graph.values()):
        return bind_flux3_keyframe(graph, slots, prompt, seed, prefix)
    for key in list(graph):
        if graph[key]["class_type"] in {"LoadImage", "VAEEncode", "ReferenceLatent"}:
            del graph[key]
    ids = {node["class_type"]: key for key, node in graph.items()}
    graph[ids["CLIPLoader"]]["inputs"]["device"] = "cpu"
    graph[ids["CLIPTextEncode"]]["inputs"]["text"] = prompt
    graph[ids["RandomNoise"]]["inputs"]["noise_seed"] = seed
    graph[ids["SaveImage"]]["inputs"]["filename_prefix"] = prefix
    previous = [ids["CLIPTextEncode"], 0]
    start = max(map(int, graph)) + 1
    for index, slot in enumerate(slots):
        load, encode, reference = (str(start + index * 3 + offset) for offset in range(3))
        graph[load] = {"class_type": "LoadImage", "inputs": {"image": f"__BIND_APPROVED_COMFY_{slot}__"}}
        graph[encode] = {"class_type": "VAEEncode", "inputs": {"pixels": [load, 0], "vae": [ids["VAELoader"], 0]}}
        graph[reference] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": previous, "latent": [encode, 0]}}
        previous = [reference, 0]
    graph[ids["CFGGuider"]]["inputs"]["positive"] = previous
    return graph


def bind_flux3_keyframe(graph, slots, prompt, seed, prefix):
    refs, = (node["inputs"] for node in graph.values() if node["class_type"] == "ReferenceMultiLatent")
    graph[refs["positive"][0]]["inputs"]["text"] = prompt
    graph[refs["negative"][0]]["inputs"]["text"] = ""
    for key in list(graph):
        if graph[key]["class_type"] == "LoadImage":
            del graph[key]
    for key in list(refs):
        if key.startswith("images."):
            del refs[key]
    base = max(map(int, graph)) + 1
    for index, slot in enumerate(slots):
        key = str(base + index)
        graph[key] = {"class_type": "LoadImage", "inputs": {"image": f"__BIND_APPROVED_COMFY_{slot}__"}}
        refs[f"images.image{index}"] = [key, 0]
    sampler, = (node["inputs"] for node in graph.values() if node["class_type"] == "KSampler")
    sampler.update(seed=seed, denoise=float(sampler["denoise"]))
    save, = (node["inputs"] for node in graph.values() if node["class_type"] == "SaveImage")
    save["filename_prefix"] = prefix
    return graph


def template_for(prototype, episode, number, prompt):
    shot = episode["plan"]["shots"][number - 1]
    graph = keyframe_graph(prototype, shot["references"], prompt, 174400 + number, f"ls4-ep01-keyframe-{number:02}")
    return {"shot_number": number, "episode_sha256": episode["source_sha256"],
            "required_anchor_slots": shot["references"], "prompt": graph}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("data-dir", "input-dir", "prototype", "output"):
        parser.add_argument(f"--{field}", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    guide_source = parser.add_mutually_exclusive_group()
    guide_source.add_argument("--guide", type=Path, nargs=2, help="Frame and receipt for shot 15")
    guide_source.add_argument("--closing-guides", type=Path, help="Batch all three Blender guides for shot 15")
    guide_source.add_argument("--spin-guides", type=Path, help="Batch all three Blender guides for shot 11")
    parser.add_argument("--closing-frame", choices=("start", "slowing", "rest"), action="append",
                        help="Regenerate only these approved closing-shot frames")
    parser.add_argument("--guide-as-latent", action="store_true", help="Redraw the geometry guide in place for shot 15")
    parser.add_argument("--guide-redraw-steps", type=int, choices=(2, 3), default=2)
    parser.add_argument("--long-keyframe-prompts", action="store_true",
                        help="Use the locked Codex text for the shot 15 start, slowing and rest frames")
    parser.add_argument("--first-reservation-mib", type=int, choices=range(5000, 12289), default=7300,
                        metavar="MIB", help="VRAM admission estimate for the first image, based on the selected runtime")
    parser.add_argument("shots", type=int, choices=range(1, 16), nargs="+")
    args = parser.parse_args()
    library_bytes = (QUALITY_PROMPTS if args.long_keyframe_prompts else PROMPTS).read_bytes()
    library = json.loads(library_bytes)
    episode = read_first_episode()
    if library["source_sha256"] != episode["source_sha256"] or len(set(args.shots)) != len(args.shots):
        parser.error("The prompt library and shot numbers must match the locked episode")
    if any(str(shot) not in library["shots"] for shot in args.shots) or (
        15 in args.shots and not (args.guide or args.closing_guides)
    ):
        parser.error("Each shot needs a prepared prompt. Shot 15 also requires its geometry guide")
    if args.closing_guides and args.shots != [15]:
        parser.error("The closing guide batch requires shot 15 alone")
    if args.closing_frame and (not args.closing_guides or len(set(args.closing_frame)) != len(args.closing_frame)):
        parser.error("Select distinct closing frames from the shot 15 guide batch")
    if args.long_keyframe_prompts:
        prompts = library["shots"]["15"]
        if not args.closing_guides or args.shots != [15]:
            parser.error("Long keyframe prompts require the matched shot 15 closing guide batch")
        if set(prompts) != {"start", "slowing", "rest"} or any(
            not isinstance(text, str) or not 500 < len(text.strip()) <= 4000 for text in prompts.values()
        ):
            parser.error("Each locked keyframe prompt must contain 501-4000 characters")
    if (args.spin_guides and args.shots != [11]) or (11 in args.shots and not args.spin_guides):
        parser.error("The shot 11 guide batch requires --spin-guides and shot 11 alone")
    if args.guide_as_latent and not (15 in args.shots or args.spin_guides):
        parser.error("The geometry-redraw option requires a shot 11 or 15 guide")
    if args.guide_redraw_steps != 2 and not args.guide_as_latent:
        parser.error("The redraw steps require --guide-as-latent")
    raw = bounded_read(args.prototype, 512_000)
    prototype = json.loads(raw)["prompt"]
    jobs = ImageCandidates(GPUResourceGuard((args.data_dir.resolve() / "receipts.sqlite3").as_uri()))
    work = [(number, f"{number:02}", args.guide if number == 15 else None, None) for number in args.shots]
    if args.closing_guides:
        work = [
            (15, label, (args.closing_guides / f"shot15-{label}.png", args.closing_guides / "motion.json"), frame)
            for label, frame in (("start", 0), ("slowing", 32), ("rest", 64))
            if not args.closing_frame or label in args.closing_frame
        ]
    if args.spin_guides:
        work = [
            (11, label, (args.spin_guides / f"shot11-{label}.png", args.spin_guides / "motion.json"), frame)
            for label, frame in (("start", 0), ("mid", 56), ("end", 112))
        ]
    args.output.mkdir(exist_ok=False)
    items, bindings = [], []
    for index, (number, name, guide, frame) in enumerate(work):
        prompt = library["shots"][str(number)]
        if args.long_keyframe_prompts:
            prompt = prompt[name]
        template = template_for(prototype, episode, number, prompt)
        operation = str(uuid4())
        binding = jobs.bind_shot(operation, template, args.input_dir.resolve(), args.output / name,
                                 port=args.port, requested_mib=args.first_reservation_mib if index == 0 else 5000,
                                 timeout_seconds=600,
                                 guide=guide,
                                 guide_as_latent=args.guide_as_latent and guide is not None,
                                 guide_redraw_steps=args.guide_redraw_steps if guide is not None else 2)
        items.append({"approval": f"{name}/approval.json", "graph": f"{name}/workflow.json"})
        bindings.append({"shot": number, **binding})
        if frame is not None:
            bindings[-1]["video_frame"] = frame
    write_new(args.output / "manifest.json", {"items": items})
    write_new(args.output / "preparation.json", {
        "status": "BOUND_NOT_SUBMITTED", "prompt_version": library["version"],
        "prompts_sha256": sha256(library_bytes).hexdigest(), "prototype_sha256": sha256(raw).hexdigest(),
        "bindings": bindings,
    })
    print(json.dumps({"status": "BOUND_NOT_SUBMITTED", "count": len(bindings)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
