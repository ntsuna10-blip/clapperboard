"""Canonical failure-code taxonomy for LS5 production stages (original LS5 implementation)."""
from __future__ import annotations

FAILURE_CATALOG: dict[str, dict[str, str]] = {
    "F-SUBMIT-API": {
        "code": "F-SUBMIT-API",
        "tier": "L0",
        "layer": "submission",
        "minimal_fix": "Check local ComfyUI listener/health before retrying original operation ID.",
    },
    "F-SUBMIT-RESP": {
        "code": "F-SUBMIT-RESP",
        "tier": "L0",
        "layer": "server",
        "minimal_fix": "Inspect node_errors/server log and verify graph schema before retry.",
    },
    "F-DUP-SUBMIT": {
        "code": "F-DUP-SUBMIT",
        "tier": "L0",
        "layer": "queue",
        "minimal_fix": "Query original operation ID; do not re-submit while active or unresolved.",
    },
    "F-LOST": {
        "code": "F-LOST",
        "tier": "L0",
        "layer": "server",
        "minimal_fix": "Reconcile provider history; re-submit only if confirmed absent.",
    },
    "F-TIMEOUT": {
        "code": "F-TIMEOUT",
        "tier": "L0",
        "layer": "platform",
        "minimal_fix": "Check GPU lease/memory headroom or scale timeout / lower step tier.",
    },
    "F-ASSET-QA": {
        "code": "F-ASSET-QA",
        "tier": "L0",
        "layer": "asset",
        "minimal_fix": "Inspect visual/asset QA issues and repair only the failing asset.",
    },
    "F-DIALOGUE-TIME": {
        "code": "F-DIALOGUE-TIME",
        "tier": "L0",
        "layer": "shot_budget",
        "minimal_fix": "Keep original WAV and revise shot window/split rather than retaking ASR-divergent audio.",
    },
    "F-AUDIO-MIX": {
        "code": "F-AUDIO-MIX",
        "tier": "L0",
        "layer": "audio_mux",
        "minimal_fix": "Verify PCM16 48 kHz decode, apply boundary afade and -14 LUFS loudnorm.",
    },
    "F-AUDIO-CONTRACT": {
        "code": "F-AUDIO-CONTRACT",
        "tier": "L0",
        "layer": "audio_contract",
        "minimal_fix": "Read evidence/voice-sanity.json: the TTS WAV header/duration/plan "
                       "or local-ASR recognition contradicts the plugin reply or the expected "
                       "line. Fix the voice plugin output rate/duration or re-take; do not "
                       "relabel a WAV header by hand.",
    },
    "F-DISK-LOW": {
        "code": "F-DISK-LOW",
        "tier": "L0",
        "layer": "storage",
        "minimal_fix": "Run disk_manager summary/dry-run archive to F: and verify free headroom.",
    },
    "F-GPU-RESOURCE": {
        "code": "F-GPU-RESOURCE",
        "tier": "L0",
        "layer": "platform",
        "minimal_fix": "Verify GPU lock PID liveness, clear stale dead-PID lock, enforce serial execution.",
    },
    "F-VOICE-ASR-WARN": {
        "code": "F-VOICE-ASR-WARN",
        "tier": "L0",
        "layer": "voice_qc",
        "minimal_fix": "Treat Chinese homophone/polyphone ASR variance as non-blocking warning when WAV is valid.",
    },
    "F-QUOTA-AUTH": {
        "code": "F-QUOTA-AUTH",
        "tier": "L3",
        "layer": "provider_auth",
        "minimal_fix": "Pause automated paid/API dispatch and prompt user for OAuth re-auth or quota reset.",
    },
}

REASON_TO_CODE: dict[str, str] = {
    "COMFY_SUBMIT_FAILED": "F-SUBMIT-API",
    "COMFY_SUBMIT_REJECTED": "F-SUBMIT-RESP",
    "IMPORT_STAGING_FAILED": "F-SUBMIT-RESP",
    "DUPLICATE_SUBMIT": "F-DUP-SUBMIT",
    "SUBMISSION_UNKNOWN": "F-DUP-SUBMIT",
    "COMFY_JOB_LOST": "F-LOST",
    "COMFY_UNKNOWN": "F-LOST",
    "COMFY_TIMEOUT": "F-TIMEOUT",
    "ASSET_QA_FAILED": "F-ASSET-QA",
    "DIALOGUE_VALIDATION_FAILED": "F-DIALOGUE-TIME",
    "DIALOGUE_WINDOW_OVERFLOW": "F-DIALOGUE-TIME",
    "AUDIO_DECODE_FAILED": "F-AUDIO-MIX",
    "AUDIO_RATE_CONTRACT": "F-AUDIO-CONTRACT",
    "AUDIO_DURATION_SUSPECT": "F-AUDIO-CONTRACT",
    "AUDIO_RECOGNITION_LOW": "F-AUDIO-CONTRACT",
    "AUDIO_WAV_INVALID": "F-AUDIO-CONTRACT",
    "AUDIO_CONTRACT_UNVERIFIED": "F-AUDIO-CONTRACT",
    "DISK_LOW_SPACE": "F-DISK-LOW",
    "GPU_VRAM_PRESSURE": "F-GPU-RESOURCE",
    "VOICE_HOMOPHONE_WARNING": "F-VOICE-ASR-WARN",
    "QUOTA_EXCEEDED": "F-QUOTA-AUTH",
    "OAUTH_REAUTH_REQUIRED": "F-QUOTA-AUTH",
}

MAX_SAME_ERROR_RETRIES = 2


def classify_failure(reason_code: str | None) -> dict[str, str] | None:
    """Return an allowlisted failure taxonomy record for a known LS5 reason code."""
    if not reason_code:
        return None
    code = REASON_TO_CODE.get(str(reason_code).strip().upper())
    if not code:
        return None
    return dict(FAILURE_CATALOG[code])


def should_escalate(code: str, consecutive_failures: int) -> bool:
    """Escalate to upper-layer shot/asset revision after 2 consecutive identical failures."""
    if code not in FAILURE_CATALOG:
        raise ValueError(f"Unknown failure code: {code}")
    return consecutive_failures >= MAX_SAME_ERROR_RETRIES
