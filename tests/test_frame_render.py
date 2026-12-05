import contextlib
import io
import json
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from clapperboard import frame_render, produce, work
from test_work_manifest import install_dimension_manifest


def png_chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


PNG = (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
       + png_chunk(b"IDAT", zlib.compress(b"\x00\x00")) + png_chunk(b"IEND", b""))
JPEG_MARKERS = b"\xff\xd8test\xff\xd9"


def fake_compose(root, only):
    data = json.loads((root / "timeline.json").read_text())
    for level in data["levels"]:
        for n in range(level["start"], level["end"]):
            write(root / "frames" / f"{n:04}.png", PNG)
        contact(root, data, level)
    if only == "all":
        (root / "delivery" / "cover_1600x1200.jpg").write_bytes(JPEG_MARKERS)


class TestFramePatch(unittest.TestCase):
    def test_render_selected_range_into_new_take(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(work, "ROOT", Path(tmp)):
            root = Path(tmp)
            install_dimension_manifest()
            base = work.run_dir("dimension-zero", "take-002")
            for name in ("assets", "model", "frames", "plates/sky", "plates/bird",
                         "three", "delivery", "review"):
                (base / name).mkdir(parents=True)
            levels = [{"name": name, "start": i, "end": i + 1}
                      for i, name in enumerate(("four_d", "real", "oil"))]
            timeline = {"count": 3, "width": 1, "height": 1, "levels": levels,
                        "frames": [{"level": level["name"], "source": i}
                                   for i, level in enumerate(levels)]}
            (base / "timeline.json").write_text(json.dumps(timeline), encoding="utf8")
            tools = {key: str(root / key) for key in ("python", "blender", "browser", "three")}
            tools.update(samples=48, device="OPTIX")
            (base / "render_config.json").write_text(json.dumps(
                {k: v for k, v in tools.items() if k != "python"}), encoding="utf8")
            for name in ("frames/0000.png", "frames/0001.png", "frames/0002.png",
                         "plates/sky/0001.png", "plates/bird/0001.png",
                         "three/0000.png", "score.wav", "audio_qc.json",
                         "delivery/cover_1600x1200.jpg", "review/real.jpg",
                         "review/visual_review.json", "delivery/receipt.json"):
                (base / name).write_bytes(name.encode())
            base_cover = b"\xff\xd8original cover\xff\xd9"
            (base / "delivery/cover_1600x1200.jpg").write_bytes(base_cover)
            before = {p.relative_to(base): p.read_bytes()
                      for p in base.rglob("*") if p.is_file()}

            def init(cmd, **kwargs):
                take = Path(cmd[4])
                take.mkdir()
                (take / "timeline.json").write_bytes((base / "timeline.json").read_bytes())

            with (patch.object(work, "tools", return_value=tools),
                  patch.object(work.subprocess, "run", side_effect=init),
                  patch.object(work.subprocess, "Popen", return_value=SimpleNamespace(pid=1)),
                  patch.object(work, "process_started", return_value=None),
                  contextlib.redirect_stdout(io.StringIO())):
                self.assertEqual(produce.main(["render", "dimension-zero", "--take", "take-003",
                                              "--from-take", "take-002", "--frames", "0-1"]), 0)
                with self.assertRaises(produce.ProduceError):
                    work.render("dimension-zero", "take-002", "take-002", "0-1")

            take = work.run_dir("dimension-zero", "take-003")
            for name in ("frames/0000.png", "frames/0001.png", "plates/sky/0001.png",
                         "plates/bird/0001.png", "three/0000.png", "delivery/receipt.json"):
                self.assertFalse((take / name).exists(), name)
            self.assertEqual((take / "frames/0002.png").read_bytes(), before[Path("frames/0002.png")])

            writes, sheets, stages = [], [], []
            def write_frame(path, data):
                writes.append(path.name)
                path.write_bytes(data)

            post = SimpleNamespace(compose=fake_compose, write=write_frame,
                                   contact=lambda _, data, level: sheets.append(level["name"]))
            (take / "review/oil.jpg").write_bytes(JPEG_MARKERS)
            renderer = SimpleNamespace(BASE=root, execute=lambda *args: stages.append(args),
                                       py=lambda *args: stages.append(args))
            with contextlib.redirect_stdout(io.StringIO()):
                frame_render.render_patch(take, SimpleNamespace(**tools), renderer, post)
            self.assertEqual(writes, ["0000.png", "0001.png"])
            self.assertEqual(sheets, ["four_d", "real"])
            self.assertEqual((take / "delivery/cover_1600x1200.jpg").read_bytes(), base_cover)
            self.assertEqual(stages[0][2][-2:], ["--only", "1"])
            self.assertEqual(stages[1][-2:], ("--only", "0"))
            review = json.loads((take / "review/visual_review.json").read_text())
            self.assertEqual(set(review["status_by_level"].values()), {"PENDING"})
            self.assertEqual((take / "frames/0002.png").read_bytes(), before[Path("frames/0002.png")])
            self.assertEqual(before, {p.relative_to(base): p.read_bytes()
                                      for p in base.rglob("*") if p.is_file()})

    def test_cancel_and_resume_skips_complete_frames(self):
        for is_patch in (False, True):
            with (self.subTest(is_patch=is_patch), tempfile.TemporaryDirectory() as tmp,
                  patch.object(work, "ROOT", Path(tmp)), contextlib.redirect_stdout(io.StringIO())):
                install_dimension_manifest()
                take = work.run_dir("dimension-zero", "take-003")
                for name in ("pilot", "frames", "delivery", "review"):
                    (take / name).mkdir(parents=True)
                timeline = {"count": 3, "width": 1, "height": 1, "levels": [
                    {"name": "four_d", "start": 0, "end": 1},
                    {"name": "oil", "start": 1, "end": 3}],
                    "frames": [{"level": name} for name in ("four_d", "oil", "oil")]}
                (take / "timeline.json").write_text(json.dumps(timeline), encoding="utf8")
                if is_patch:
                    (take / "frame_patch.json").write_text('{"start": 0, "end": 2}', encoding="utf8")
                tools = {name: name for name in ("python", "blender", "browser", "three")}
                tools.update(samples=48, device="OPTIX")
                live = {}

                def launch(cmd, **kwargs):
                    self.assertIn("from clapperboard.plugins import supervise", cmd[3])
                    self.assertIn("1", cmd)
                    self.assertTrue(any(arg.endswith("frame_render.py") for arg in cmd))
                    self.assertEqual(kwargs["creationflags"], 0x08000200)
                    self.assertEqual(kwargs["env"]["CLAPPERBOARD_BLENDER_BACKGROUND_ARG"], "--background")
                    live[10] = 123.0
                    return SimpleNamespace(pid=10)

                def kill(cmd, **kwargs):
                    self.assertEqual(cmd, ["taskkill", "/PID", "10", "/T", "/F"])
                    live.clear()
                    return SimpleNamespace(returncode=0)

                completed = take / "frames/0000.png"
                with (patch.object(work, "tools", return_value=tools),
                      patch.object(work, "process_started", side_effect=live.get),
                      patch.object(work.subprocess, "Popen", side_effect=launch),
                      patch.object(work.subprocess, "run", side_effect=kill)):
                    launch_record = work.render("dimension-zero", "take-003")
                    self.assertEqual(launch_record["headless"], "CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP")
                    completed.write_bytes(PNG)
                    (take / "frames/0001.part.png").write_bytes(PNG)
                    (take / "frames/0002.png").write_bytes(PNG[:-12])
                    before = completed.stat().st_mtime_ns
                    self.assertTrue(work.cancel("dimension-zero", "take-003")["stopped"])
                    self.assertEqual(work.status("dimension-zero", "take-003")["state"], "CANCELLED")
                    work.render("dimension-zero", "take-003")
                    self.assertEqual(work.status("dimension-zero", "take-003")["state"], "RUNNING")

                writes, stages = [], []

                def write_frame(path, data):
                    writes.append(path.name)
                    path.write_bytes(data)

                def contact(root, data, level):
                    (root / "review" / (level["name"] + ".jpg")).write_bytes(JPEG_MARKERS)

                def full_render(run, args):
                    renderer.py(run, "three", "browser_render.py")
                    renderer.py(run, "compose", "post.py")
                    renderer.py(run, "audio", "audio.py")

                post = SimpleNamespace(compose=fake_compose, write=write_frame, contact=contact)
                renderer = SimpleNamespace(render=full_render, py=lambda *args: stages.append(args[1]))
                resume = frame_render.render_patch if is_patch else frame_render.render_full
                resume(take, SimpleNamespace(**tools), renderer, post)
                self.assertEqual(writes, ["0001.png", "0002.png"])
                self.assertEqual(completed.stat().st_mtime_ns, before)
                self.assertEqual(completed.read_bytes(), PNG)
                self.assertEqual(stages, ["three"] if is_patch else ["three", "audio"])
                resume(take, SimpleNamespace(**tools), renderer, post)
                self.assertEqual(writes, ["0001.png", "0002.png"])
