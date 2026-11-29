from contextlib import closing
import json
import sqlite3
import subprocess
import tempfile
from pathlib import Path

import pytest

import comfy_h3
from media_runtime import BIN
from production import assemble_comfy, failure_codes, story_queue


def _ffmpeg_exe() -> Path:
    return BIN / "ffmpeg.exe"


def test_failure_code_classification_and_escalation():
    fc = failure_codes.classify_failure("DIALOGUE_VALIDATION_FAILED")
    assert fc is not None
    assert fc["code"] == "F-DIALOGUE-TIME"
    assert fc["layer"] == "shot_budget"
    assert failure_codes.classify_failure("UNKNOWN_REASON") is None
    assert failure_codes.should_escalate("F-DIALOGUE-TIME", 1) is False
    assert failure_codes.should_escalate("F-DIALOGUE-TIME", 2) is True
    with pytest.raises(ValueError):
        failure_codes.should_escalate("F-NONEXISTENT", 1)


def test_read_status_attaches_allowlisted_failure_code():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db_path = root / "receipts.sqlite3"
        with closing(sqlite3.connect(db_path)) as db:
            db.execute("CREATE TABLE story_queue_batches_v1 (id TEXT PRIMARY KEY, members TEXT)")
            db.execute(
                "CREATE TABLE story_queue_works_v1 "
                "(id TEXT PRIMARY KEY, batch_id TEXT, status TEXT, request TEXT, detail TEXT)"
            )
            db.execute("CREATE TABLE story_runs_v1 (operation_id TEXT PRIMARY KEY, status TEXT, receipt TEXT)")
            req = json.dumps({"episode_id": "ep-1", "title": "test"})
            run_receipt = json.dumps({
                "operation_id": "op-1",
                "status": "BLOCKED",
                "reason_code": "DIALOGUE_VALIDATION_FAILED",
                "shot": 2,
            })
            db.execute("INSERT INTO story_queue_works_v1 VALUES (?, ?, ?, ?, ?)", ("op-1", "b-1", "BLOCKED", req, "{}"))
            db.execute("INSERT INTO story_runs_v1 VALUES (?, ?, ?)", ("op-1", "BLOCKED", run_receipt))
            db.commit()
        res = story_queue.read_status(root, "op-1")
        assert res["status"] == "BLOCKED"
        assert res["failure_code"]["code"] == "F-DIALOGUE-TIME"
        assert "D:\\" not in json.dumps(res)


def test_assemble_comfy_afade_loudnorm_and_tail_frame():
    assert assemble_comfy.LOUDNORM_FILTER == "loudnorm=I=-14:TP=-1.5:LRA=11"
    normal = assemble_comfy.boundary_afade_filter(4.0)
    assert normal == "afade=t=in:st=0:d=0.120,afade=t=out:st=3.880:d=0.120"
    short = assemble_comfy.boundary_afade_filter(0.15)
    assert "d=0.050" in short and "st=0.100" in short
    with pytest.raises(ValueError):
        assemble_comfy.boundary_afade_filter(0.0)

    with tempfile.TemporaryDirectory() as tmp:
        tdir = Path(tmp)
        clip = tdir / "tiny.mp4"
        tail = tdir / "tail.png"
        subprocess.run(
            [str(_ffmpeg_exe()), "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=0.5:r=24",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)],
            check=True, capture_output=True, timeout=30,
        )
        out = assemble_comfy.extract_tail_frame(clip, tail)
        assert out == tail and tail.is_file() and tail.stat().st_size > 100


def test_fasth3_ref2va_graph_uses_native_nodes_without_lora():
    imgs = [comfy_h3.image_filename("a" * 64), comfy_h3.image_filename("b" * 64)]
    g = comfy_h3.fasth3_ref2va_graph(imgs, "op-ab", "prompt text", 107)
    assert "5" not in g
    assert g["3"]["inputs"]["unet_name"] == "fasth3_omniref_8step_pruned_int8_convrot.safetensors"
    assert g["7"]["inputs"]["model"] == ["3", 0]
    assert g["9"]["inputs"]["sampler_name"] == "euler"
    assert g["10"]["class_type"] == "BasicScheduler" and g["10"]["inputs"]["steps"] == 8


def test_build_bilingual_ass_outputs_compact_zh_and_en_lines(tmp_path):
    ass_path = tmp_path / "bilingual.ass"
    cues = [{"start_ms": 4090, "end_ms": 7930, "zh": "烘衣機長出橘色棉花糖？\n第二行", "en": "A glowing orange fluff?"}]
    out = assemble_comfy.build_bilingual_ass(cues, ass_path)
    assert out == ass_path
    text = ass_path.read_text(encoding="utf-8")
    assert "PlayResY: 1920" in text and "WrapStyle: 2" in text
    assert "Style: ZH,Microsoft JhengHei,46," in text
    assert "Style: EN,Arial,32," in text
    assert "Dialogue: 0,0:00:04.09,0:00:07.93,ZH,,0,0,0,,烘衣機長出橘色棉花糖？ 第二行" in text
    assert "Dialogue: 0,0:00:04.09,0:00:07.93,EN,,0,0,0,,A glowing orange fluff?" in text
