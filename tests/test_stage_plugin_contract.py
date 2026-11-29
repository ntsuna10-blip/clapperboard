"""Stage plugin contract: mapping, complete request, normalization, single core fallback."""
from __future__ import annotations

import json
from pathlib import Path
import textwrap

import pytest

from production import auto_producer, creative_binding, plugin_registry

# Adapter boilerplate: records the request it received, then delegates to the test body.
ADAPTER_PREFIX = '''\
import hashlib
import json
import sys
from pathlib import Path

request = json.loads(sys.stdin.read() or "{}")
plugin_dir = Path(__file__).parent
(plugin_dir / "seen-request.json").write_text(json.dumps(request), encoding="utf-8")
out_dir = Path(request.get("out_dir") or "")
shots = [int(item["shot"]) for item in request.get("shots") or []]
if not out_dir.is_dir():
    print(json.dumps({"ok": False, "failure": "protocol_error", "error": "out_dir missing"}))
    raise SystemExit(0)


def write_clip(shot, name=None):
    target = out_dir / (name or "shot-%d.mp4" % shot)
    target.write_bytes(("fake-mp4-%d" % shot).encode("utf-8"))
    return target


def clip(shot, name=None, sha256=None):
    target = write_clip(shot, name)
    return {
        "shot": shot,
        "mp4": str(target),
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest() if sha256 is None else sha256,
    }


def emit(payload):
    print(json.dumps(payload))
    raise SystemExit(0)
'''

CLIP_REPLY = 'emit({"ok": True, "clips": [clip(shot) for shot in shots]})\n'
KEYFRAME_REPLY = '''\
frames = []
for shot in shots:
    target = out_dir / ("shot-%d-start.png" % shot)
    target.write_bytes(("fake-png-%d" % shot).encode("utf-8"))
    frames.append({"shot": shot, "png": str(target),
                   "sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
emit({"ok": True, "keyframes": frames})
'''
SINGLE_MP4_REPLY = 'emit({"ok": True, "mp4": str(write_clip(1)), "shot": 1})\n'
ENCODED_REPLY = (
    'emit({"ok": True, "encoded": [{"shot": "shot-%d" % shot, "mp4": clip(shot)["mp4"], '
    '"bytes": 9} for shot in shots]})\n'
)
BAD_NO_ARTIFACTS = 'emit({"ok": True, "value": 3})\n'
BAD_REPORTED_FAILURE = 'emit({"ok": False, "failure": "nonzero_exit", "error": "renderer unavailable"})\n'
BAD_MISSING_FILE = (
    'emit({"ok": True, "clips": [{"shot": shot, "mp4": str(out_dir / ("absent-%d.mp4" % shot))} '
    'for shot in shots]})\n'
)
BAD_DIGEST = 'emit({"ok": True, "clips": [clip(shot, sha256="0" * 64) for shot in shots]})\n'
PARTIAL_REPLY = 'emit({"ok": True, "clips": [clip(shots[0])]})\n'
CRASH = 'sys.stderr.write("boom")\nsys.exit(3)\n'


def _manifest(plugin_id: str, capability: str) -> dict:
    return {
        "schema": "ls5-plugin/1", "id": plugin_id, "version": "1.0.0", "name": "Stage contract demo",
        "author": "local", "license": "GPL-3.0-only", "source": {"kind": "local-folder"},
        "kind": "capability-adapter", "entry": "adapter.py", "protocol": "stdin-json/1",
        "compat": {"core_min": "2.0.0"}, "settings": {"schema": {}},
        "permissions": {"fs": True, "net": False, "exec": True},
        "capabilities": [capability], "resources": {"timeout_s": 10},
    }


def _install(data: Path, tmp_path: Path, plugin_id: str, capability: str, body: str) -> Path:
    source = tmp_path / "src" / plugin_id
    source.mkdir(parents=True, exist_ok=True)
    (source / "manifest.json").write_text(json.dumps(_manifest(plugin_id, capability)), encoding="utf-8")
    (source / "adapter.py").write_text(ADAPTER_PREFIX + textwrap.dedent(body), encoding="utf-8")
    plugin_registry.install(data, source)
    return data / "plugins" / plugin_id / "versions" / "1.0.0"


def _job(tmp_path: Path, stage: str = "KEYFRAMES", shots=(90, 120, 60)) -> dict:
    workspace = tmp_path / "ws"
    (workspace / "inputs").mkdir(parents=True, exist_ok=True)
    shot_frames = {str(index): frames for index, frames in enumerate(shots, start=1)}
    (workspace / "inputs" / "timeline.json").write_text(
        json.dumps({"shot_frames": shot_frames, "total_frames": sum(shots), "cues": []}),
        encoding="utf-8",
    )
    return {"job_id": "job-contract-1", "stage": stage, "title": "Stage Contract",
            "workspace_dir": str(workspace)}


class _CoreStub:
    def __init__(self, value: dict | None = None) -> None:
        self.value = value if value is not None else {"reused_keyframes": False}
        self.calls = 0

    def __call__(self, job: dict, data_dir: Path) -> dict:
        self.calls += 1
        return dict(self.value)


def _seen_request(version_dir: Path) -> dict:
    return json.loads((version_dir / "seen-request.json").read_text(encoding="utf-8"))


def test_mapping_prefers_the_declared_capabilities(tmp_path):
    assert auto_producer.PLUGIN_STAGE_CAPABILITIES == {
        "KEYFRAMES": ("gen.npr_illustration",),
        "CLIPS": ("gen.blender_animation",),
    }
    data = tmp_path / "data"
    _install(data, tmp_path, "npr.illustration", "gen.npr_illustration", CLIP_REPLY)
    _install(data, tmp_path, "blender.npr-scene", "gen.blender_animation", ENCODED_REPLY)
    assert auto_producer._plugin_stage_capability(data, "KEYFRAMES") == "gen.npr_illustration"
    assert auto_producer._plugin_stage_capability(data, "CLIPS") == "gen.blender_animation"
    assert auto_producer._plugin_stage_capability(data, "AUDIO_PREP") is None


def test_request_contains_the_documented_stage_contract(tmp_path):
    data = tmp_path / "data"
    version_dir = _install(data, tmp_path, "npr.illustration", "gen.npr_illustration", CLIP_REPLY)
    job = _job(tmp_path, stage="KEYFRAMES")
    core = _CoreStub()
    result = auto_producer._plugin_capable("KEYFRAMES", core)(job, data)

    request = _seen_request(version_dir)
    workspace = Path(job["workspace_dir"])
    assert request["stage"] == "KEYFRAMES"
    assert request["job_id"] == job["job_id"]
    assert request["workspace"] == str(workspace)
    assert request["data_dir"] == str(data)
    assert request["job"] == {"title": "Stage Contract"}
    assert request["fps"] == 24
    assert request["shots"] == [
        {"shot": 1, "start_frame": 0, "end_frame": 90},
        {"shot": 2, "start_frame": 90, "end_frame": 210},
        {"shot": 3, "start_frame": 210, "end_frame": 270},
    ]
    assert request["params"]["num_shots"] == 3
    assert request["params"]["total_frames"] == 270
    assert Path(request["params"]["timeline"]).is_file()
    out_dir = Path(request["out_dir"])
    assert out_dir.is_dir() and out_dir == workspace / "plugin-stages" / "keyframes"
    assert core.calls == 0
    assert result["stage_plugin"]["capability"] == "gen.npr_illustration"


def test_clips_reply_is_normalized_into_the_workspace(tmp_path):
    data = tmp_path / "data"
    _install(data, tmp_path, "npr.illustration", "gen.npr_illustration", CLIP_REPLY)
    job = _job(tmp_path, stage="KEYFRAMES")
    core = _CoreStub()
    result = auto_producer._plugin_capable("KEYFRAMES", core)(job, data)

    workspace = Path(job["workspace_dir"])
    assert core.calls == 0
    assert result["reused_clips"] is False
    assert [item["shot"] for item in result["clips"]] == [1, 2, 3]
    for item in result["clips"]:
        target = Path(item["mp4"])
        assert target == workspace / "clips" / f"shot-{item['shot']:02d}.mp4"
        assert target.read_bytes() == f"fake-mp4-{item['shot']}".encode()
        assert len(item["sha256"]) == 64 and item["bytes"] > 0
    assert result["stage_plugin"]["stage"] == "KEYFRAMES"
    assert result["stage_plugin"]["plugin"] == "npr.illustration"


def test_keyframes_reply_is_normalized(tmp_path):
    data = tmp_path / "data"
    _install(data, tmp_path, "npr.illustration", "gen.npr_illustration", KEYFRAME_REPLY)
    job = _job(tmp_path, stage="KEYFRAMES")
    result = auto_producer._plugin_capable("KEYFRAMES", _CoreStub())(job, data)

    workspace = Path(job["workspace_dir"])
    assert result["reused_keyframes"] is False
    assert [item["shot"] for item in result["keyframes"]] == [1, 2, 3]
    assert Path(result["keyframes"][0]["png"]) == workspace / "keyframes" / "shot-01-start.png"
    assert Path(result["keyframes"][0]["png"]).is_file()


@pytest.mark.parametrize("reply", [SINGLE_MP4_REPLY, ENCODED_REPLY])
def test_single_mp4_and_encoded_replies_normalize(tmp_path, reply):
    data = tmp_path / "data"
    stage = "CLIPS" if reply == ENCODED_REPLY else "KEYFRAMES"
    capability = "gen.blender_animation" if stage == "CLIPS" else "gen.npr_illustration"
    plugin_id = "blender.npr-scene" if stage == "CLIPS" else "npr.illustration"
    _install(data, tmp_path, plugin_id, capability, reply)
    job = _job(tmp_path, stage=stage, shots=(90,) if reply == SINGLE_MP4_REPLY else (90, 120, 60))
    core = _CoreStub()
    result = auto_producer._plugin_capable(stage, core)(job, data)

    assert core.calls == 0
    assert result["reused_clips"] is False
    expected = [1] if reply == SINGLE_MP4_REPLY else [1, 2, 3]
    assert [item["shot"] for item in result["clips"]] == expected
    assert Path(result["clips"][0]["mp4"]).is_file()


@pytest.mark.parametrize("body,fallback", [
    (BAD_NO_ARTIFACTS, "unusable_artifacts"),
    (BAD_REPORTED_FAILURE, "unusable_artifacts"),
    (BAD_MISSING_FILE, "unusable_artifacts"),
    (BAD_DIGEST, "unusable_artifacts"),
])
def test_unusable_replies_fall_back_to_core_once(tmp_path, body, fallback):
    data = tmp_path / "data"
    _install(data, tmp_path, "npr.illustration", "gen.npr_illustration", body)
    core = _CoreStub({"reused_keyframes": False})
    result = auto_producer._plugin_capable("KEYFRAMES", core)(_job(tmp_path), data)

    assert core.calls == 1
    assert result["reused_keyframes"] is False
    assert result["stage_plugin"]["fallback"] == fallback
    assert result["stage_plugin"]["plugin"] == "npr.illustration"


def test_incomplete_artifact_set_falls_back_without_materializing(tmp_path):
    data = tmp_path / "data"
    _install(data, tmp_path, "npr.illustration", "gen.npr_illustration", PARTIAL_REPLY)
    job = _job(tmp_path)
    core = _CoreStub()
    result = auto_producer._plugin_capable("KEYFRAMES", core)(job, data)

    workspace = Path(job["workspace_dir"])
    assert core.calls == 1
    assert result["stage_plugin"]["fallback"] == "unusable_artifacts"
    clips_dir = workspace / "clips"
    assert not (clips_dir.is_dir() and any(clips_dir.glob("shot-*.mp4")))


def test_disabled_plugin_falls_back_without_running_it(tmp_path):
    data = tmp_path / "data"
    version_dir = _install(data, tmp_path, "npr.illustration", "gen.npr_illustration", CLIP_REPLY)
    plugin_registry.set_enabled(data, "npr.illustration", False)
    core = _CoreStub({"reused_keyframes": True})
    result = auto_producer._plugin_capable("KEYFRAMES", core)(_job(tmp_path), data)

    assert auto_producer._plugin_stage_capability(data, "KEYFRAMES") is None
    assert core.calls == 1
    assert result == {"reused_keyframes": True}
    assert not (version_dir / "seen-request.json").exists()


def test_missing_plugin_falls_back_to_core(tmp_path):
    core = _CoreStub({"reused_keyframes": True})
    result = auto_producer._plugin_capable("KEYFRAMES", core)(_job(tmp_path), tmp_path / "no-data")
    assert core.calls == 1
    assert result == {"reused_keyframes": True}


def test_plugin_host_failure_calls_core_exactly_once(tmp_path):
    data = tmp_path / "data"
    _install(data, tmp_path, "npr.illustration", "gen.npr_illustration", CRASH)
    core = _CoreStub({"reused_keyframes": True})
    result = auto_producer._plugin_capable("KEYFRAMES", core)(_job(tmp_path), data)

    assert core.calls == 1
    assert result["reused_keyframes"] is True
    assert result["stage_plugin"]["fallback"] == "plugin_failure"
    assert result["stage_plugin"]["error"]["failure"] == "nonzero_exit"


# --- creative binding on the formal stage request (ls5-creative-binding/1) -------

def _director_plan() -> dict:
    sha = "1" * 64
    return {
        "schema_version": 1,
        "project_id": "3f2a9c1e-4b7d-4e2f-9a61-8c5d0e7b2a13",
        "episode_id": "alu001-EP01",
        "scene_id": "S01",
        "version": 1,
        "script": {"path": "00-项目管理/05-正式剧本/alu001-ep01.md", "sha256": sha},
        "screenplay_scene": "1-1",
        "conflict": "打烊前角色一發現時鐘慢了一格。",
        "style": {
            "id": "taiwan-warm-realism", "version": 1, "title": "台灣溫馨寫實短劇",
            "lens_mm": [35, 50], "moves": ["locked", "slow-push"],
            "light_kelvin": [3800, 4800], "cut_ms": [2300, 6500],
            "framing": "35mm 中景交代雙人距離。",
            "light_direction": "窗位暖黃主光 4400K。",
            "palette": "低飽和木色、暖灰、自然膚色。",
            "edit": "反應完成後切鏡。",
            "performance": "自然音量，手勢與停頓。",
            "sound": "保留室內環境底聲。",
        },
        "assets": [{"asset_id": "C01", "candidate_id": "cand-c01",
                    "binding_version": 1, "sha256": sha}],
        "shots": [{
            "shot_id": "S%02d" % number, "beat": "節拍", "purpose": "推進",
            "blocking": "角色一先看鐘再看向客人。", "framing": "35mm 中景",
            "lens_mm": 35, "move": "locked", "lighting": "暖黃窗光 4400K",
            "kelvin": 4400, "duration_ms": 4000, "cut_reason": "動作完成後切鏡。",
            "entry": "承接前鏡", "exit": "手停在取件單上", "dialogue": [],
            "asset_ids": ["C01"],
        } for number in (1, 2, 3)],
    }


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def test_stage_request_omits_creative_without_a_card(tmp_path):
    data = tmp_path / "data"
    version_dir = _install(data, tmp_path, "npr.illustration", "gen.npr_illustration", CLIP_REPLY)
    job = _job(tmp_path, stage="KEYFRAMES")
    result = auto_producer._plugin_capable("KEYFRAMES", _CoreStub())(job, data)

    request = _seen_request(version_dir)
    assert "creative" not in request["params"]
    assert set(request["params"]) == {"fps", "total_frames", "num_shots", "timeline"}
    assert "creative_sha256" not in result["stage_plugin"]


def test_stage_request_carries_the_director_card_whitelist(tmp_path):
    data = tmp_path / "data"
    version_dir = _install(data, tmp_path, "npr.illustration", "gen.npr_illustration", CLIP_REPLY)
    job = _job(tmp_path, stage="KEYFRAMES")
    workspace = Path(job["workspace_dir"])
    (workspace / "inputs" / "director_plan.json").write_text(
        json.dumps(_director_plan(), ensure_ascii=False), encoding="utf-8")
    result = auto_producer._plugin_capable("KEYFRAMES", _CoreStub())(job, data)

    request = _seen_request(version_dir)
    block = request["params"]["creative"]
    assert block["schema"] == "ls5-creative-binding/1"
    assert block["source"] == "director_plan"
    assert block["stage"] == "KEYFRAMES"
    assert block["director_id"] == "taiwan-warm-realism"
    assert [row["shot"] for row in block["shots"]] == [1, 2, 3]
    assert set(block["shots"][0]) == {"shot", "framing", "lens_mm", "lighting",
                                      "kelvin", "palette"}
    assert block["shots"][0]["kelvin"] == 4400
    assert result["stage_plugin"]["creative_sha256"] == creative_binding.digest(block)
    assert result["stage_plugin"]["plugin"] == "npr.illustration"
    assert [item["shot"] for item in result["clips"]] == [1, 2, 3]


def test_stage_request_without_a_card_is_byte_identical(tmp_path):
    data = tmp_path / "data"
    version_dir = _install(data, tmp_path, "npr.illustration", "gen.npr_illustration", CLIP_REPLY)
    job = _job(tmp_path, stage="KEYFRAMES")
    auto_producer._plugin_capable("KEYFRAMES", _CoreStub())(job, data)
    first = _canonical(_seen_request(version_dir))

    (version_dir / "seen-request.json").unlink()
    auto_producer._plugin_capable("KEYFRAMES", _CoreStub())(job, data)
    second = _canonical(_seen_request(version_dir))
    assert first == second
