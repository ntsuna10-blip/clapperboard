"""blender.npr-scene 0.4.0 renders the requested shot duration (no tpad frame clone).

The defect: 0.3.0 rendered a fixed 96-frame sequence per scene shot and the adapter padded
every longer shot by cloning the last frame.  New-work shots are 330-342 frames at 24 fps,
so the accepted master was 79 % frozen.  These tests prove the 0.4.0 contract without
Blender:

* the adapter derives one render length per scene shot from the request and passes it to
  scene.py through LS5_SCENE_FRAMES;
* it encodes exactly the requested frames and reports cloned_frames (0 on the normal path,
  >0 only when a renderer produced too few frames);
* a 96-frame request still takes the exact 0.3.0 code path (byte-identical clips);
* the pure timing helpers (motion.py) keep the performance continuously moving.

The real Blender A/B numbers are produced by tools/blender_freeze_ab.py (see RESULT.md).
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import textwrap

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
STAGED_V4 = Path(os.environ.get("LS5_BLENDER_V0_4")
                 or REPO_ROOT / "plugins-work" / "blender-npr-scene-v0.4")
STAGED_V3 = Path(os.environ.get("LS5_BLENDER_V0_3")
                 or REPO_ROOT / "plugins-work" / "blender-npr-scene-v0.3")
NEEDS_PLUGIN = pytest.mark.skipif(
    not (STAGED_V4 / "manifest.json").is_file(),
    reason="blender.npr-scene 0.4.0 staging is unavailable")


FAKE_BLENDER = textwrap.dedent('''\
    import json, os, sys
    from pathlib import Path
    from PIL import Image, ImageDraw

    argv = sys.argv[1:]
    tail = argv[argv.index("--") + 1:] if "--" in argv else argv
    out_dir, result_path = Path(tail[0]), Path(tail[1])
    mapping = {}
    for part in (os.environ.get("LS5_SCENE_FRAMES") or "").split(","):
        if ":" in part:
            key, value = part.split(":", 1)
            mapping[int(key)] = int(value)
    default = int(os.environ.get("LS5_FAKE_FRAMES", "6"))
    truncate = int(os.environ.get("LS5_FAKE_RENDER_CAP", "0"))
    creative_path = out_dir / "creative.json"
    creative = json.loads(creative_path.read_text(encoding="utf-8")) if creative_path.is_file() else {}
    looks = {}
    for key, item in (creative.get("scene_shots") or {}).items():
        try:
            looks[int(key)] = item.get("look") or {}
        except (TypeError, ValueError):
            continue
    wanted = [v.strip() for v in os.environ.get("LS5_SHOTS", "shot-1,shot-2,shot-3").split(",") if v.strip()]
    (out_dir / "invocation.json").write_text(json.dumps({
        "shots": os.environ.get("LS5_SHOTS"),
        "scene_frames": os.environ.get("LS5_SCENE_FRAMES"),
        "render_aa": os.environ.get("LS5_RENDER_AA") or "",
        "creative_json": creative_path.is_file()}), encoding="utf-8")
    shots = []
    for index in (1, 2, 3):
        name = "shot-%d" % index
        if name not in wanted:
            continue
        total = mapping.get(index, default)
        if truncate:
            total = min(total, truncate)
        frames_dir = out_dir / "frames" / name
        frames_dir.mkdir(parents=True, exist_ok=True)
        look = looks.get(index) or {}
        lens = int(look.get("lens_mm") or 42)
        for frame in range(1, total + 1):
            image = Image.new("RGB", (64, 96), (10, 12, 16))
            draw = ImageDraw.Draw(image)
            x = (frame // 3) % 40
            draw.rectangle([x, 20, x + 10, 60], fill=(200, 150, 90))
            image.save(frames_dir / ("frame-%04d.png" % frame))
        shots.append({"shot": name, "frames_dir": str(frames_dir), "frames": total,
                      "resolution": [64, 96], "fps": 24,
                      "creative": {"lens_mm": lens, "camera": look.get("camera"),
                                   "camera_start": [0, 0, 0],
                                   "camera_end": [1 if look.get("camera") == "push" else 0, 0, 0]}})
    result_path.write_text(json.dumps({"schema": "ls5-blender-scene/1", "shots": shots}),
                           encoding="utf-8")
''')


def _load_adapter(plugin: Path, tag: str):
    spec = importlib.util.spec_from_file_location("blender_adapter_%s" % tag, plugin / "adapter.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _load_motion(plugin: Path = STAGED_V4):
    spec = importlib.util.spec_from_file_location("motion_%s" % plugin.name, plugin / "motion.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _ffmpeg() -> str:
    from tools import creative_ab
    return str(creative_ab._media_tools()[0])


def _request(root: Path, shots: list[tuple[int, int, int]], *, creative=None,
             settings=None, fps: int = 24) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    request = {
        "stage": "CLIPS", "job_id": "blender-duration-test", "workspace": str(root),
        "data_dir": str(root / "data"), "out_dir": str(root / "out"), "fps": fps,
        "shots": [{"shot": number, "start_frame": start, "end_frame": end}
                  for number, start, end in shots],
        "params": {"fps": fps, "total_frames": shots[-1][2], "num_shots": len(shots),
                   "timeline": None},
    }
    if creative is not None:
        request["params"]["creative"] = creative
    if settings is not None:
        request["settings"] = settings
    return request


def _run(plugin: Path, request: dict, tmp_path: Path, monkeypatch, tag: str, *,
         fake_frames: int = 6, render_cap: int = 0) -> dict:
    fake = tmp_path / ("fake-%s" % tag)
    fake.mkdir(parents=True, exist_ok=True)
    (fake / "fake_blender.py").write_text(FAKE_BLENDER, encoding="utf-8")
    wrapper = fake / "blender.cmd"
    wrapper.write_text('@echo off\r\n"%s" "%%~dp0fake_blender.py" %%*\r\n' % __import__("sys").executable,
                       encoding="utf-8")
    monkeypatch.setenv("LS5_BLENDER", str(wrapper))
    monkeypatch.setenv("LS5_FFMPEG", _ffmpeg())
    monkeypatch.setenv("LS5_FAKE_FRAMES", str(fake_frames))
    monkeypatch.setenv("LS5_FAKE_RENDER_CAP", str(render_cap))
    module = _load_adapter(plugin, tag)
    return module.run(request, [])


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _clip_probe(path: Path) -> dict:
    import subprocess
    proc = subprocess.run([str(Path(_ffmpeg()).with_name("ffprobe.exe")), "-v", "error",
                           "-select_streams", "v:0", "-show_entries",
                           "stream=width,height,nb_frames,avg_frame_rate", "-of", "json",
                           str(path)], capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)["streams"][0]


# ---------------------------------------------------------------------------
# Adapter: requested duration drives the render plan
# ---------------------------------------------------------------------------

@NEEDS_PLUGIN
def test_long_shot_request_renders_full_duration(tmp_path, monkeypatch):
    request = _request(tmp_path / "long", [(1, 0, 342), (2, 342, 672)])
    result = _run(STAGED_V4, request, tmp_path, monkeypatch, "long")
    invocation = json.loads((tmp_path / "long" / "out" / "invocation.json").read_text(encoding="utf-8"))
    assert invocation["scene_frames"] == "1:342,2:330"
    assert invocation["shots"] == "shot-1,shot-2"
    assert result["scene_frames"] == {"1": 342, "2": 330}
    clip1, clip2 = result["clips"]
    assert (clip1["frames"], clip1["rendered_frames"], clip1["cloned_frames"]) == (342, 342, 0)
    assert (clip2["frames"], clip2["rendered_frames"], clip2["cloned_frames"]) == (330, 330, 0)
    probe1 = _clip_probe(Path(clip1["mp4"]))
    probe2 = _clip_probe(Path(clip2["mp4"]))
    assert int(probe1["nb_frames"]) == 342 and int(probe2["nb_frames"]) == 330
    assert (probe1["width"], probe1["height"]) == (64, 96)
    assert probe1["avg_frame_rate"] == "24/1" and probe2["avg_frame_rate"] == "24/1"


@NEEDS_PLUGIN
def test_shared_scene_shot_renders_longest_then_trims(tmp_path, monkeypatch):
    # requested shots map cyclically onto scene shots 1,2,3,1: scene shot 1 must render
    # the longest of requested shot 1 (100) and shot 4 (120), each clip keeps its own length.
    request = _request(tmp_path / "shared", [(1, 0, 100), (2, 100, 150), (3, 150, 230),
                                             (4, 230, 310)])
    result = _run(STAGED_V4, request, tmp_path, monkeypatch, "shared")
    invocation = json.loads((tmp_path / "shared" / "out" / "invocation.json").read_text(encoding="utf-8"))
    assert invocation["scene_frames"] == "1:100,2:50,3:80"
    assert [(clip["frames"], clip["rendered_frames"], clip["cloned_frames"])
            for clip in result["clips"]] == [(100, 100, 0), (50, 50, 0), (80, 80, 0), (80, 100, 0)]
    assert int(_clip_probe(Path(result["clips"][0]["mp4"]))["nb_frames"]) == 100
    assert int(_clip_probe(Path(result["clips"][3]["mp4"]))["nb_frames"]) == 80


@NEEDS_PLUGIN
def test_short_renderer_is_reported_not_hidden(tmp_path, monkeypatch):
    request = _request(tmp_path / "short", [(1, 0, 20)])
    result = _run(STAGED_V4, request, tmp_path, monkeypatch, "short", render_cap=6)
    clip = result["clips"][0]
    assert clip["frames"] == 20
    assert clip["rendered_frames"] == 6
    assert clip["cloned_frames"] == 14  # defensive tpad fallback, reported honestly
    assert int(_clip_probe(Path(clip["mp4"]))["nb_frames"]) == 20


@NEEDS_PLUGIN
def test_96_frame_request_matches_0_3_0_bytes(tmp_path, monkeypatch):
    request = _request(tmp_path / "legacy", [(1, 0, 96), (2, 96, 192), (3, 192, 288)])
    new = _run(STAGED_V4, request, tmp_path, monkeypatch, "legacy4")
    invocation = json.loads((tmp_path / "legacy" / "out" / "invocation.json").read_text(encoding="utf-8"))
    old = _run(STAGED_V3, request, tmp_path, monkeypatch, "legacy3")
    assert [clip["sha256"] for clip in new["clips"]] == [clip["sha256"] for clip in old["clips"]]
    assert all(clip["cloned_frames"] == 0 for clip in new["clips"])
    assert invocation["scene_frames"] == "1:96,2:96,3:96"
    assert invocation["creative_json"] is False


@NEEDS_PLUGIN
def test_creative_card_still_applied_on_long_shot(tmp_path, monkeypatch):
    creative = {"schema": "ls5-creative-binding/1", "stage": "CLIPS",
                "shots": [{"shot": 1, "camera": "50mm push", "entry": "from-left",
                           "performance": "subtle"}]}
    request = _request(tmp_path / "creative", [(1, 0, 120)], creative=creative)
    result = _run(STAGED_V4, request, tmp_path, monkeypatch, "creative")
    reply = result["creative"]
    assert reply["applied_shots"] == [1]
    row = reply["applied"][0]
    assert row["lens_mm"] == 50 and row["camera"] == "push"
    assert row["entry"] == "from-left" and row["performance_scale"] == 0.6
    assert result["clips"][0]["cloned_frames"] == 0


# ---------------------------------------------------------------------------
# motion.py: deterministic full-duration timing
# ---------------------------------------------------------------------------

@NEEDS_PLUGIN
def test_scene_frames_parser():
    motion = _load_motion()
    assert motion.scene_frames("1:342,2:330") == {1: 342, 2: 330}
    assert motion.scene_frames("") == {}
    assert motion.scene_frames(None) == {}
    assert motion.scene_frames("bad,3:0,4:999999999,-1:5,5:120") == {5: 120}
    assert motion.scene_frames("6:96") == {6: 96}


@NEEDS_PLUGIN
def test_score_frame_endpoints_and_monotonicity():
    motion = _load_motion()
    assert motion.score_frame(1, 342) == 1
    assert motion.score_frame(96, 342) == 342
    assert motion.score_frame(96, 96) == 96
    previous = 0
    for frame in range(1, 97):
        value = motion.score_frame(frame, 342)
        assert value > previous
        previous = value


@NEEDS_PLUGIN
def test_piecewise_linear_and_sample_grid():
    motion = _load_motion()
    path = motion.Piecewise([(1, 0.0), (11, 1.0)])
    assert path(1) == 0.0 and path(6) == 0.5 and path(11) == 1.0
    assert path(-5) == 0.0 and path(99) == 1.0
    times = motion.sample_times(120, [1.0, 37.5, 120.0])
    assert times[0] == 1 and times[-1] == 120
    assert len(times) == len(set(times))
    assert all(isinstance(value, int) and 1 <= value <= 120 for value in times)
    assert 4 in times  # 3-frame grid keeps the linear interpolation honest
    assert 38 in times  # scaled anchor lands on the grid


@NEEDS_PLUGIN
def test_secondary_motion_is_continuous_and_never_still():
    motion = _load_motion()
    # Every consecutive frame must shift the body laterally: a sine spends too long near
    # its extremes below the freezedetect threshold, so the dominant sway is a triangle.
    total = 14 * 24
    shifts = [motion.body_motion(frame, total)["shift"][0] for frame in range(1, total + 1)]
    steps = [abs(left - right) for left, right in zip(shifts, shifts[1:])]
    assert min(steps) > 0.0005, "secondary shift stalls: no frame pair may be identical"
    assert sum(steps) / len(steps) >= 0.004, "average lateral speed is too low to defeat freezedetect"
    # The end-to-end freezedetect result (never a still interval in the delivered clips) is
    # measured by tools/blender_freeze_ab.py on real renders; here only the body-layer
    # contract is unit-tested: it must never stand still frame-to-frame.
    assert min(steps) > 0.0005 and sum(steps) / len(steps) >= 0.006
    assert motion.performance_floor(0.6) == 0.8
    assert motion.performance_floor(1.5) == 1.5
    assert motion.performance_floor(None) == 1.0
    assert motion.performance_floor(9.0) == 2.0
    # prop life advances every frame and is bounded
    for frame in range(1, 200):
        first = motion.prop_motion(frame, 14 * 24)
        second = motion.prop_motion(frame + 1, 14 * 24)
        assert second["second_hand"] > first["second_hand"]
        assert abs(first["sign_sway"]) <= 0.1


@NEEDS_PLUGIN
def test_entry_exit_offsets_retimed_to_the_shot():
    motion = _load_motion()
    entry_dirs = {"from-left": -1.0, "from-right": 1.0, "delayed": 1.0}
    entry_frames = {"from-left": 20, "from-right": 20, "delayed": 40}
    total = 342
    assert motion.entry_offset(1, total, "from-left", entry_dirs, entry_frames) == -1.0
    done = int(round(motion.score_frame(20, total)))
    assert motion.entry_offset(done, total, "from-left", entry_dirs, entry_frames) == 0.0
    assert motion.entry_offset(total, total, "from-left", entry_dirs, entry_frames) == 0.0
    exit_dirs = {"exit-left": -1.2, "exit-right": 1.2}
    assert motion.exit_offset(1, total, "exit-right", exit_dirs) == 0.0
    assert motion.exit_offset(total, total, "exit-right", exit_dirs) == 1.2
    assert motion.entry_offset(1, total, "unknown", entry_dirs, entry_frames) == 0.0
    assert motion.exit_offset(1, total, None, exit_dirs) == 0.0


@NEEDS_PLUGIN
def test_deterministic_scene_render_plan():
    """The same request shape always produces the same per-scene-shot render lengths."""
    module = _load_adapter(STAGED_V4, "plan")
    first = module.scene_frame_plan([{"shot": 1, "frames": 342, "scene_shot": 1},
                                     {"shot": 2, "frames": 330, "scene_shot": 2},
                                     {"shot": 3, "frames": 200, "scene_shot": 3},
                                     {"shot": 4, "frames": 120, "scene_shot": 1}])
    second = module.scene_frame_plan([{"shot": 1, "frames": 342, "scene_shot": 1},
                                      {"shot": 2, "frames": 330, "scene_shot": 2},
                                      {"shot": 3, "frames": 200, "scene_shot": 3},
                                      {"shot": 4, "frames": 120, "scene_shot": 1}])
    assert first == second == {1: 342, 2: 330, 3: 200}
