from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from production.auto_producer import AutoStageError, create_job
from production.provider_hub import (
    EXECUTION_MODES,
    detect_providers,
    record_usage,
    summarize_usage,
    validate_stage_routing,
)
from receipts import Receipts
from studio import StudioServer


def test_provider_hub_modes_and_usage(tmp_path):
    providers = detect_providers(tmp_path)
    ids = {p["id"] for p in providers}
    assert {"codex", "claude", "gemini", "local_comfyui", "local_llm", "skills_engine"} == ids
    assert len(EXECUTION_MODES) == 6

    # Unauthorized paid mode rejected
    blocked = validate_stage_routing("ai_enhanced", allow_paid_apis=False)
    assert blocked["ok"] is False and blocked["reason"] == "PAID_AUTHORIZATION_REQUIRED"
    ok = validate_stage_routing("automated", allow_paid_apis=False)
    assert ok["ok"] is True

    # auto_producer rejects unauthorized paid mode
    try:
        create_job(tmp_path, "PaidBlocked", execution_mode="ai_enhanced", allow_paid_apis=False)
        assert False, "Expected AutoStageError"
    except AutoStageError as exc:
        assert exc.reason_code == "COMFY_SUBMIT_REJECTED"

    # Usage ledger never marks UNKNOWN cost as free
    record_usage(tmp_path, job_id="j1", provider="gemini", model="lyria-3", stage="music", cost_usd=0.0, cost_status="UNKNOWN")
    summary = summarize_usage(tmp_path, job_id="j1")
    assert summary["has_unknown_cost"] is True
    assert summary["known_cost_usd"] == 0.0


def test_studio_v2_loopback_endpoints(tmp_path):
    with StudioServer(0, Receipts.open(tmp_path), api_only=False) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"{server.origin}/api/providers/hub", timeout=5) as r:
                assert r.status == 200
                hub = json.loads(r.read().decode("utf-8"))
                assert len(hub["providers"]) == 6 and len(hub["execution_modes"]) == 6

            for endpoint in ("/provider-hub.js", "/services.js", "/episode.js"):
                with urllib.request.urlopen(f"{server.origin}{endpoint}", timeout=5) as r:
                    assert r.status == 200

            # Retired Comfy Cloud workflow studio and VOAI trial surfaces are gone.
            for gone in ("/workflow-studio.js", "/voai-trials.js"):
                with pytest.raises(urllib.error.HTTPError) as exc:
                    urllib.request.urlopen(f"{server.origin}{gone}", timeout=5)
                assert exc.value.code == 404
            with pytest.raises(urllib.error.HTTPError) as exc_post:
                urllib.request.urlopen(urllib.request.Request(
                    f"{server.origin}/api/workflows/studio", data=b"{}",
                    headers={"Content-Type": "application/json", "Origin": server.origin},
                    method="POST",
                ), timeout=5)
            assert exc_post.value.code == 404
        finally:
            server.shutdown()
