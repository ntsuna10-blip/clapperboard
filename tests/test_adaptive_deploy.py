"""Focused offline tests for W12 adaptive deployment and shared capability catalog."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest

from production import adaptive_deploy, capability_catalog


def test_catalog_schema_statuses_and_formal_boundaries():
    entries = capability_catalog.catalog()
    assert entries
    assert set(capability_catalog.STATUSES) == {
        "formal",
        "optional",
        "experimental",
        "not_integrated",
        "retired",
        "incompatible",
    }

    seen_ids: set[str] = set()
    for entry in entries:
        assert entry["id"] not in seen_ids
        seen_ids.add(entry["id"])
        assert "detect" not in entry
        for field in capability_catalog.REQUIRED_FIELDS:
            assert entry.get(field) not in (None, "", [])
        for hw_field in capability_catalog.HARDWARE_FIELDS:
            assert hw_field in entry["hardware"]
        assert entry["status"] in capability_catalog.STATUSES
        if entry["status"] == "formal":
            lowered = f"{entry['id']} {entry['category']}".lower()
            assert not any(word in lowered for word in ("research", "candidate", "experimental", "pilot"))
            source_lower = entry["source"].lower()
            assert ".local" not in source_lower
            assert ".dsh" not in source_lower

    candidate = next(item for item in entries if item["status"] != "formal" and (
        "research" in item["id"] or "candidate" in item["id"]
    ))
    forged = dict(candidate, status="formal")
    with pytest.raises(ValueError):
        capability_catalog.validate_catalog([forged])

    web_json = json.loads((capability_catalog.ROOT / "web" / "capabilities.json").read_text(encoding="utf-8"))
    assert web_json == capability_catalog.web_document()


def test_three_modes_recommendation_and_cloud_avoids_local_downloads():
    hw_capable = {
        "source": "test",
        "ram_gib": 64.0,
        "vram_gib": 12.0,
        "disk_free_gib": 200.0,
        "backends": {"cpu": True, "cuda": True, "comfyui": True, "cloud": True},
        "degraded": False,
        "errors": [],
    }
    active_local = {capability for capability in adaptive_deploy.LOCAL_STAGE_CAPABILITY.values()
                     if capability}
    installed_all_local = {
        "capabilities": {capability: {"installed": True} for capability in active_local}
    }
    installed_hybrid = {
        "capabilities": {
            **{
                adaptive_deploy.LOCAL_STAGE_CAPABILITY[stage]: {"installed": True}
                for stage in ("pipeline", "image", "voice", "llm")
            },
            adaptive_deploy.LOCAL_STAGE_CAPABILITY["video"]: {"installed": False},
        }
    }
    cloud_ready = {
        "providers": {
            name: {"configured": True, "enabled": True, "has_key": True}
            for name in ("comfy", "gemini", "voai")
        }
    }

    local_plan = adaptive_deploy.recommend_payload(
        "local",
        quality_need="standard",
        hardware=hw_capable,
        installed=installed_all_local,
        cloud={"providers": {}},
    )
    assert local_plan["mode"] == "local"
    assert local_plan["status"] == "ready"
    assert local_plan["satisfied"] is True
    for stage in adaptive_deploy.QUALITY_STAGES["standard"]:
        assert local_plan["stage_plan"][stage]["provider"] == "local"

    # Cloud production no longer has an active video or voice capability (Comfy Cloud and VOAI
    # are retired): those stages are reported as unavailable setup records, never planned ids.
    cloud_plan = adaptive_deploy.recommend_payload(
        "cloud",
        quality_need="high",
        hardware=hw_capable,
        installed=installed_all_local,
        cloud=cloud_ready,
    )
    assert cloud_plan["mode"] == "cloud"
    assert cloud_plan["status"] == "setup_required"
    assert cloud_plan["satisfied"] is False
    assert cloud_plan["local_models_required"] is False
    assert cloud_plan["downloads_required"] == []
    assert cloud_plan["download_total_gib"] == 0
    assert cloud_plan["stage_plan"]["pipeline"]["provider"] == "local"
    for stage in ("image", "llm", "vision"):
        assert cloud_plan["stage_plan"][stage]["provider"] == "cloud"
    for stage in ("video", "voice"):
        assert stage not in cloud_plan["stage_plan"]
    unavailable = {step["stage"]: step for step in cloud_plan["setup_steps"]
                   if step.get("action") == "capability_unavailable"}
    assert set(unavailable) == {"video", "voice"}
    assert "已退役" in unavailable["video"]["message"]
    assert "cloud.comfy_cloud" in unavailable["video"]["message"]
    assert "cloud.voai_tts" in unavailable["voice"]["message"]
    assert "capability" in cloud_plan["blocked_by"]

    cloud_weak_hw_plan = adaptive_deploy.recommend_payload(
        "cloud",
        quality_need="high",
        hardware={
            "source": "test",
            "ram_gib": 4.0,
            "vram_gib": 0.0,
            "disk_free_gib": 5.0,
            "backends": {"cpu": True, "cuda": False, "comfyui": False, "cloud": True},
        },
        installed={"capabilities": {}},
        cloud={"providers": {}},
    )
    assert cloud_weak_hw_plan["status"] == "setup_required"
    assert cloud_weak_hw_plan["local_models_required"] is False
    assert cloud_weak_hw_plan["downloads_required"] == []
    assert cloud_weak_hw_plan["download_total_gib"] == 0
    for stage in ("image", "llm", "vision"):
        assert cloud_weak_hw_plan["stage_plan"][stage]["provider"] == "cloud"
    assert cloud_weak_hw_plan["stage_plan"]["pipeline"]["provider"] == "local"

    # Hybrid keeps the retired cloud video path out: video reuses/runs the local Blender plugin.
    hybrid_plan = adaptive_deploy.recommend_payload(
        "hybrid",
        quality_need="standard",
        hardware=hw_capable,
        installed=installed_hybrid,
        cloud=cloud_ready,
    )
    assert hybrid_plan["mode"] == "hybrid"
    assert hybrid_plan["status"] == "setup_required"
    assert hybrid_plan["satisfied"] is False
    for stage in ("image", "voice", "llm"):
        assert hybrid_plan["stage_plan"][stage]["provider"] == "local"
    assert hybrid_plan["stage_plan"]["video"]["provider"] == "local"
    assert hybrid_plan["downloads_required"] == []
    video_setup = [step for step in hybrid_plan["setup_steps"]
                   if step.get("action") == "install_plugin" and step.get("stage") == "video"]
    assert video_setup and video_setup[0]["plugin"] == "blender.npr-scene"


def test_retired_capabilities_are_reported_and_never_planned():
    plan = adaptive_deploy.recommend_payload(
        "local",
        quality_need="high",
        hardware=_hardware(64.0, 12.0, 200.0,
                           {"cpu": True, "cuda": True, "comfyui": True, "cloud": True}),
        installed={"capabilities": {}},
        cloud={"providers": {}},
    )
    retired_ids = {row["id"] for row in capability_catalog.catalog()
                   if row["status"] in capability_catalog.RETIRED_STATUSES}
    planned = {item["capability_id"] for item in plan["minimal_effective_config"]}
    planned |= {row["capability_id"] for row in plan["downloads_required"]}
    planned |= {row["capability_id"] for row in plan["optional_stages"]}
    planned |= {step.get("capability_id") for step in plan["setup_steps"] if step.get("capability_id")}
    assert planned.isdisjoint(retired_ids)
    unsupported = {step["stage"]: step for step in plan["setup_steps"]
                   if step.get("action") == "capability_unavailable"}
    assert "vision" in unsupported
    assert "vision.gemma4_e4b_local" in unsupported["vision"]["message"]
    assert "vision" not in plan["stage_plan"]
    assert plan["status"] == "setup_required"





def _hardware(ram_gib, vram_gib, disk_free_gib, backends):
    return {
        "source": "test",
        "cpu_count": 16,
        "ram_gib": ram_gib,
        "gpu_name": "Test GPU",
        "vram_gib": vram_gib,
        "disk_free_gib": disk_free_gib,
        "backends": backends,
        "degraded": False,
        "errors": [],
    }


def test_recommendation_uses_one_hardware_snapshot_and_cannot_contradict():
    installed_all_local = {
        "capabilities": {cap_id: {"installed": True} for cap_id in adaptive_deploy.LOCAL_STAGE_CAPABILITY.values()}
    }
    # A nominal 12 GiB card probes as 11.9 GiB of usable VRAM.  That is adequate: the
    # old exact comparison produced status=hardware_insufficient together with empty
    # downloads and healthy RAM/disk/GPU facts -- the D6 contradiction.
    adequate = _hardware(63.2, 11.9, 1072.5,
                         {"cpu": True, "cuda": True, "comfyui": True, "cloud": True})
    ready = adaptive_deploy.recommend_payload(
        "local", quality_need="standard", hardware=adequate,
        installed=installed_all_local, cloud={"providers": {}},
    )
    assert ready["status"] == "ready"
    assert ready["decision"]["status"] == ready["status"]
    assert ready["satisfied"] is True
    assert ready["unmet"] == []
    assert ready["decision"]["blocking_reasons"] == []
    # The displayed facts are the same normalised snapshot the decision was made from.
    assert ready["hardware"]["vram_gib"] == 11.9
    assert ready["hardware"]["ram_gib"] == 63.2
    assert ready["hardware"]["disk_free_gib"] == 1072.5

    # Genuinely insufficient hardware: still blocked, but the decision must explain
    # itself and the facts it lists are the snapshot it judged.
    weak = _hardware(8.0, 4.0, 40.0, {"cpu": True, "cuda": True, "comfyui": True, "cloud": True})
    blocked = adaptive_deploy.recommend_payload(
        "local", quality_need="standard", hardware=weak,
        installed={"capabilities": {}}, cloud={"providers": {}},
    )
    assert blocked["status"] == "hardware_insufficient"
    assert blocked["decision"]["status"] == blocked["status"]
    assert blocked["satisfied"] is False
    assert blocked["unmet"], "hardware_insufficient must carry the failing capability reasons"
    reasons = blocked["decision"]["blocking_reasons"]
    assert reasons and all(isinstance(reason, str) and reason.strip() for reason in reasons)
    assert blocked["hardware"]["vram_gib"] == 4.0
    assert blocked["hardware"]["ram_gib"] == 8.0
    # No download is proposed for capabilities that cannot run locally, so the UI
    # silence is the blocked decision, not a "nothing needed" claim.
    assert blocked["downloads_required"] == []

    # An unknown probe is also explained, never a bare label.
    unknown = adaptive_deploy.recommend_payload(
        "local", quality_need="standard",
        hardware={"source": "probe", "ram_gib": None, "vram_gib": None,
                  "disk_free_gib": None, "backends": {}, "degraded": True, "errors": []},
        installed={"capabilities": {}}, cloud={"providers": {}},
    )
    assert unknown["status"] == "hardware_unknown"
    assert unknown["decision"]["hardware_known"] is False
    assert unknown["decision"]["blocking_reasons"]


def test_fit_tolerance_is_bounded_to_probe_precision():
    assert adaptive_deploy._within_floor(11.9, 12.0) is True
    assert adaptive_deploy._within_floor(11.7, 12.0) is False
    assert adaptive_deploy._within_floor(63.2, 64.0) is True
    assert adaptive_deploy._within_floor(4.0, 8.0) is False


def test_consent_gate_blocks_download_without_consent_or_side_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    model_dir = tmp_path / "models"
    vision_dir = tmp_path / "vision"
    data_dir = tmp_path / "data"
    monkeypatch.setenv("LS5_MODEL_DIR", str(model_dir))
    monkeypatch.setenv("LS5_VISION_DIR", str(vision_dir))

    def _fail_urlopen(*args, **kwargs):
        raise AssertionError("unexpected network access")

    monkeypatch.setattr(adaptive_deploy, "urlopen", _fail_urlopen)

    with pytest.raises(adaptive_deploy.ConsentRequired) as dl_exc:
        adaptive_deploy.action_payload(
            data_dir,
            {"action": "download", "capability_ids": ["voice.voxcpm2_local"]},
        )
    assert dl_exc.value.reason_code == "CONSENT_REQUIRED"

    with pytest.raises(adaptive_deploy.ConsentRequired) as resume_exc:
        adaptive_deploy.action_payload(
            data_dir,
            {"action": "resume", "capability_id": "voice.voxcpm2_local"},
        )
    assert resume_exc.value.reason_code == "CONSENT_REQUIRED"

    state = adaptive_deploy.state_payload(data_dir)
    assert state["consent"]["granted"] is False
    assert state["items"] == []
    assert not (data_dir / "adaptive-deployment" / "deploy-state.json").exists()
    assert not model_dir.exists()

    adaptive_deploy.action_payload(
        data_dir,
        {
            "action": "consent",
            "items": [
                {
                    "capability_id": "voice.voxcpm2_local",
                    "url": "https://huggingface.co/org/fixture/resolve/main/voxcpm2.safetensors",
                    "dest_relpath": "VoxCPM2/voxcpm2.safetensors",
                    "size_bytes": 128,
                }
            ],
        },
    )
    adaptive_deploy.action_payload(data_dir, {"action": "revoke_consent"})

    with pytest.raises(adaptive_deploy.ConsentRequired) as revoked_exc:
        adaptive_deploy.action_payload(
            data_dir,
            {"action": "download", "capability_ids": ["voice.voxcpm2_local"]},
        )
    assert revoked_exc.value.reason_code == "CONSENT_REQUIRED"
    assert not model_dir.exists()


def test_pause_and_resume_persists_state_with_http_range_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    model_dir = tmp_path / "models"
    vision_dir = tmp_path / "vision"
    data_dir = tmp_path / "data"
    monkeypatch.setenv("LS5_MODEL_DIR", str(model_dir))
    monkeypatch.setenv("LS5_VISION_DIR", str(vision_dir))

    def _fail_urlopen(*args, **kwargs):
        raise AssertionError("unexpected network access")

    monkeypatch.setattr(adaptive_deploy, "urlopen", _fail_urlopen)

    payload = b"0123456789abcdef" * 256
    expected_sha = hashlib.sha256(payload).hexdigest()
    seen_ranges: list[str | None] = []

    class _FakeResponse:
        def __init__(self, body: bytes, status: int, headers: dict[str, str]):
            self._stream = io.BytesIO(body)
            self.status = status
            self.headers = headers

        def read(self, size: int = -1) -> bytes:
            return self._stream.read(size)

        def getcode(self) -> int:
            return self.status

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def _fake_opener(request, timeout: float = 30.0):
        range_header = request.get_header("Range")
        seen_ranges.append(range_header)
        if range_header is None:
            return _FakeResponse(payload, 200, {"Content-Length": str(len(payload))})
        assert range_header.startswith("bytes=") and range_header.endswith("-")
        offset = int(range_header[len("bytes=") : -1])
        chunk = payload[offset:]
        return _FakeResponse(
            chunk,
            206,
            {
                "Content-Length": str(len(chunk)),
                "Content-Range": f"bytes {offset}-{len(payload) - 1}/{len(payload)}",
            },
        )

    url = "https://huggingface.co/org/fixture/resolve/main/voxcpm2.safetensors"
    relpath = "VoxCPM2/voxcpm2.safetensors"

    mgr1 = adaptive_deploy.DownloadManager(
        data_dir,
        model_root=model_dir,
        vision_root=vision_dir,
        opener=_fake_opener,
        chunk_bytes=1024,
    )
    mgr1.grant_consent(
        [
            {
                "capability_id": "voice.voxcpm2_local",
                "url": url,
                "dest_relpath": relpath,
                "size_bytes": len(payload),
                "sha256": expected_sha,
            }
        ],
        mode="local",
        quality_need="standard",
    )
    part_res = mgr1.download("voice.voxcpm2_local", max_bytes=1500)
    paused = mgr1.pause("voice.voxcpm2_local")

    assert part_res["bytes_done"] == 1500
    assert paused["status"] == "PAUSED"
    assert (model_dir / f"{relpath}.part").stat().st_size == 1500
    assert not (model_dir / relpath).exists()

    mgr2 = adaptive_deploy.DownloadManager(
        data_dir,
        model_root=model_dir,
        vision_root=vision_dir,
        opener=_fake_opener,
        chunk_bytes=1024,
    )
    persisted = mgr2.public_state()
    assert persisted["items"][0]["status"] == "PAUSED"
    assert persisted["items"][0]["bytes_done"] == 1500

    done = mgr2.download("voice.voxcpm2_local")
    assert seen_ranges == [None, "bytes=1500-"]
    assert done["status"] == "DONE"
    assert done["bytes_done"] == len(payload)
    assert done["sha256"] == expected_sha
    assert (model_dir / relpath).read_bytes() == payload
    assert not (model_dir / f"{relpath}.part").exists()
    assert adaptive_deploy.state_payload(data_dir)["items"][0]["status"] == "DONE"


def test_3d_candidates_are_non_formal_and_never_auto_downloaded():
    expected_statuses = {
        "anim.blender_native": "optional",
        "candidate.trellis2_gguf": "not_integrated",
        "candidate.hunyuan3d_2_1": "not_integrated",
        "candidate.pixal3d_gguf": "not_integrated",
        "candidate.unirig": "not_integrated",
        "candidate.mmgp": "not_integrated",
        "cloud.hy3d_3_6": "not_integrated",
    }
    by_id = {entry["id"]: entry for entry in capability_catalog.catalog()}
    for cap_id, expected_status in expected_statuses.items():
        assert cap_id in by_id
        assert by_id[cap_id]["status"] == expected_status
        assert by_id[cap_id]["install"] is None

    hw_capable = {
        "source": "test",
        "ram_gib": 64.0,
        "vram_gib": 12.0,
        "disk_free_gib": 200.0,
        "backends": {"cpu": True, "cuda": True, "comfyui": True, "cloud": True},
    }
    for mode in ("local", "cloud", "hybrid"):
        plan = adaptive_deploy.recommend_payload(
            mode,
            quality_need="high",
            hardware=hw_capable,
            installed={"capabilities": {}},
            cloud={"providers": {}},
        )
        download_ids = {item["capability_id"] for item in plan["downloads_required"]}
        assert download_ids.isdisjoint(expected_statuses.keys())
def test_cloud_capabilities_are_not_reported_as_local_installs():
    """Cloud rows must not reuse the local-install vocabulary (regression: every cloud
    capability used to be reported as 未安裝 regardless of the configured provider)."""
    report = capability_catalog.installed_report()
    configured = [entry["id"] for entry in capability_catalog._ENTRIES
                  if (entry.get("detect") or [None])[0] == "cloud"]
    assert configured
    for cid in configured:
        info = report["capabilities"][cid]
        assert info["installed"] is None
        assert "雲端" in info["evidence"]


def test_shared_root_walks_up_from_a_worktree(tmp_path, monkeypatch):
    """Worktrees do not carry .tools/.runtime; the resolver must find the shared root."""
    main = tmp_path / "main"
    worktree = main / "sub" / "wt"
    (main / ".tools").mkdir(parents=True)
    worktree.mkdir(parents=True)
    monkeypatch.delenv("LS5_TOOLS_DIR", raising=False)
    monkeypatch.setattr(capability_catalog, "ROOT", worktree)
    assert capability_catalog.shared_root(".tools") == main / ".tools"
    monkeypatch.setenv("LS5_TOOLS_DIR", str(tmp_path / "override"))
    assert capability_catalog.shared_root(".tools") == tmp_path / "override"
