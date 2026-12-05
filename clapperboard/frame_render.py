"""Run Dimension Zero post-production on a subset using the work's compositor."""
from __future__ import annotations

import argparse
import json
import shutil
import struct
import sys
import time
from pathlib import Path
from types import FunctionType


def verify_hdri_dem(assets: Path) -> None:
    from clapperboard.produce import ProduceError, sha256

    prov = json.loads((assets / "provenance.json").read_text(encoding="utf-8"))
    if sha256(assets / "sky_8k.hdr") != prov["hdri"]["sha256"]:
        raise ProduceError(f"HDRI 雜湊不符: {assets}")
    for tile in prov["dem"]["tiles"]:
        p = assets / "tiles" / Path(*tile["url"].split("/")[-3:])
        if not p.exists() or sha256(p) != tile["sha256"]:
            raise ProduceError(f"DEM 圖磚雜湊不符: {p}")


def copy_patch_inputs(base, new, timeline, start, end):
    ignore = patch_filter(base, timeline, start, end)
    for name in ("assets", "model", "plates", "three", "frames"):
        shutil.copytree(base / name, new / name, ignore=ignore)
    for name in ("score.wav", "audio_qc.json", "render_config.json"):
        shutil.copy2(base / name, new / name)


def patch_filter(base, timeline, start, end):
    selected = {f"{n:04}.png" for n in range(start, end + 1)}
    plates, three = raw_frames(timeline, start, end)
    invalid_plates = {f"{n:04}.png" for n in plates}
    invalid_three = {f"{n:04}.png" for n in three}

    def ignore(folder, entries):
        key = Path(folder).relative_to(base).as_posix()
        excluded = {"frames": selected, "plates/sky": invalid_plates,
                    "plates/bird": invalid_plates, "three": invalid_three}.get(key, set())
        return [name for name in entries if name in excluded or ".part." in name]

    return ignore


def progress(run: Path, timeline: dict, since: float) -> dict:
    def images(directory):
        return [p for p in directory.glob("*.png") if ".part" not in p.name and p.is_file()]

    sources = {f["source"] for f in timeline["frames"] if f["level"] in ("real", "anime")}
    four = next(level for level in timeline["levels"] if level["name"] == "four_d")
    bird = images(run / "plates" / "bird")
    sky = images(run / "plates" / "sky")
    three = sum(p.stem.isdigit() for p in images(run / "three"))
    times = sorted(t for t in (p.stat().st_mtime for p in bird) if t >= since)[-21:]
    rate = (times[-1] - times[0]) / (len(times) - 1) if len(times) > 1 else None
    remaining = len(sources) - len(bird)
    eta = round(rate * remaining / 60, 1) if rate is not None and remaining > 0 else None
    return {
        "progress": {"plates_sky": [len(sky), len(sources)], "plates_bird": [len(bird), len(sources)],
                     "three": [three, four["end"] - four["start"]]},
        "plates_eta_min": eta,
        "diagnostics": {"frames_done": {"plates_sky": len(sky), "plates_bird": len(bird)},
                        "status_eta_min": eta, "sec_per_plate_recent": round(rate, 2) if rate is not None else None,
                        "last_plate_age_s": round(time.time() - times[-1], 1) if times else None},
    }


def complete_image(path: Path, dimensions: tuple[int, int] | None = None) -> bool:
    try:
        with path.open("rb") as stream:
            if dimensions is None:
                start = stream.read(2)
                stream.seek(-2, 2)
                return start == b"\xff\xd8" and stream.read() == b"\xff\xd9"
            header = stream.read(24)
            if (len(header) != 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or
                    struct.unpack(">II", header[16:24]) != dimensions):
                return False
            stream.seek(-12, 2)
            return stream.read() == b"\x00\x00\x00\x00IEND\xaeB`\x82"
    except OSError:
        return False


def compose(run: Path, numbers: set[int] | None, post) -> None:
    timeline = json.loads((run / "timeline.json").read_text(encoding="utf8"))
    levels = timeline["levels"]
    if numbers is None:
        numbers = set(range(timeline["count"]))
    size = timeline["width"], timeline["height"]
    numbers = {n for n in numbers if not complete_image(run / "frames" / f"{n:04}.png", size)}
    oil = next(level for level in levels if level["name"] == "oil")
    cover = run / "delivery" / "cover_1600x1200.jpg"
    if oil["end"] - 1 in numbers:
        cover.unlink(missing_ok=True)
    make_cover = not complete_image(cover)
    touched = {level["name"] for level in levels
               if any(n in numbers for n in range(level["start"], level["end"]))}
    review_dir = run / "review"
    review_dir.mkdir(exist_ok=True)
    for name in touched:
        (review_dir / f"{name}.jpg").unlink(missing_ok=True)
    review = review_dir / "visual_review.json"
    if not review.is_file():
        pending = review.with_suffix(".json.part")
        pending.write_text(json.dumps({
            "status_by_level": {level["name"]: "PENDING" for level in levels},
            "reviewer": "", "notes": "Set each level PASS only after visual inspection.",
        }, indent=2), encoding="utf8")
        pending.replace(review)
    if not (numbers or make_cover or any(
            not complete_image(review_dir / (level["name"] + ".jpg")) for level in levels)):
        return
    boundaries = {(level["start"], level["end"]): level for level in levels}

    def selected_frames(start, end):
        level = boundaries[start, end]
        selected = [n for n in range(start, end) if n in numbers]
        # The following level uses the final unlabelled image of these levels as its blend input.
        if level["name"] in {"oil", "line", "skeleton"} and end - 1 not in numbers:
            selected.append(end - 1)
        return selected

    def write_frame(path, image):
        if int(path.stem) in numbers:
            post.write(path, image)

    def contact(root, data, level):
        sheet = root / "review" / (level["name"] + ".jpg")
        if not complete_image(sheet):
            post.contact(root, data, level)

    # The work exposes one composition function. Scope these hooks to that function so
    # helpers (including Oil's progressive painting) keep their original built-ins and writes.
    original = post.compose
    scope = {**original.__globals__, "range": selected_frames, "write": write_frame,
             "contact": contact}
    selected = "all" if make_cover else ",".join(level["name"] for level in levels)
    FunctionType(original.__code__, scope)(run, selected)

def raw_frames(timeline: dict, start: int, end: int) -> tuple[set[int], set[int]]:
    rows = timeline["frames"][start:end + 1]
    plates = {row["source"] for row in rows if row["level"] in {"real", "anime"}}
    three = {i for i in range(start, end + 1) if timeline["frames"][i]["level"] == "four_d"}
    return plates, three


def render_patch(run: Path, args, production, post) -> None:
    plan = json.loads((run / "frame_patch.json").read_text(encoding="utf8"))
    timeline = json.loads((run / "timeline.json").read_text(encoding="utf8"))
    start, end = plan["start"], plan["end"]
    plates, three = raw_frames(timeline, start, end)
    if plates:
        production.execute(run, "cycles", [args.blender, "-b", "--python-exit-code", "1",
                           "--python", production.BASE / "blender_scene.py", "--", "--run", run,
                           "--stage", "plates", "--samples", args.samples, "--device", args.device,
                           "--only", ",".join(map(str, sorted(plates)))])
    if three:
        production.py(run, "three", "browser_render.py", "--browser", args.browser,
                      "--three", args.three, "--only", ",".join(map(str, sorted(three))))
    print("STAGE compose", flush=True)
    compose(run, set(range(start, end + 1)), post)
    print("REVIEW REQUIRED:", run / "review" / "visual_review.json", flush=True)


def render_full(run: Path, args, production, post) -> None:
    run_stage = production.py

    def run_or_compose(root, name, script, *stage_args):
        if script == "post.py":
            print("STAGE compose", flush=True)
            compose(root, None, post)
        else:
            run_stage(root, name, script, *stage_args)

    production.py = run_or_compose
    try:
        production.render(run, args)
    finally:
        production.py = run_stage


def main() -> None:
    parser = argparse.ArgumentParser()
    for name in ("source", "run", "blender", "browser", "three"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--samples", type=int, required=True)
    parser.add_argument("--device", required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.source))
    import post
    import production

    run = production.check(args.run)
    if (run / "frame_patch.json").is_file():
        render_patch(run, args, production, post)
    else:
        render_full(run, args, production, post)


if __name__ == "__main__":
    main()
