r"""Formal new-work production runner for LS5/拍板 acceptance (development harness).

One new original story is supplied as a JSON story spec (title, 2-3 shots with dialogue,
characters/settings). This tool does not generate, repair or assemble the master itself:
it stages the spec plus a creative director card as production inputs and then runs
production.auto_producer.run_job, the single formal stage machine, with:

    AUDIO_PREP  production.auto_producer._default_audio_prep, preceded by per-line TTS
                through production.plugin_dispatch -> voice.voxcpm2 (isolated plugin host);
                every line request carries a stable seed
                sha256(staged story spec sha256 + line index + text) mod 2**31, so the same
                story spec asks the model for the same take (voice.voxcpm2 1.1.0)
    KEYFRAMES   production.auto_producer._plugin_capable("KEYFRAMES", ...) served by
                npr.illustration through the plugin registry, with the director plan card
                bound by production.creative_binding into params.creative
    CLIPS       production.auto_producer._plugin_capable("CLIPS", ...) served by
                blender.npr-scene through the plugin registry
    ASSEMBLE    production.auto_producer._default_assemble (ffmpeg core only), or
                production.auto_producer.assemble_music_bed + production.series_music
                when a local music bed is supplied (--music-bed/--music-from-series):
                one deterministic FFmpeg filter_complex with voice-keyed sidechain
                ducking and the existing delivery loudnorm; with no music option the
                dialogue-only assemble path and its bytes are unchanged
    QC          production.auto_producer._default_qc (ls5-delivery-verdict/1)

The core engine fallback of KEYFRAMES/CLIPS is disabled on purpose: a stage that cannot
run through its installed plugin fails closed instead of silently calling ComfyUI. Paid
providers are not authorised (allow_paid_apis=False); no ComfyUI and no llama.cpp path is
used at any stage.

Provenance. A story spec declares source.kind either "dev-cli-generated" (development-time
--spec/--generate input) or "provider" (--generate-provider: production creative text through
the installed shot_assist.WritingAssistance path and the Studio provider settings). The
provider path is authorised but not enabled on every machine: it needs a valid API key and
sanity cap (max_cost > the quoted estimate), see docs/development-archive/MODEL-SOURCE-AUDIT.md.
A provider story is recorded as production creative input with operation/model/usage/cost
provenance; the runner never falls back to agent.external-cli and never fabricates a story.
Plugin registry state for the run data dir is an exact read-only copy of an installed registry
(default %LS5_ROOT%\data\plugins); the formal data dir itself is never written by this tool.

Write confinement. Every path this tool writes (run dir, data dir, evidence, receipt) is
resolved through RunScope and must stay under --run-dir; --run-dir is also the data dir,
so the whole pipeline writes only there.

Usage:
    python tools/new_work_production.py story --run-dir R --spec story.json
    python tools/new_work_production.py story --run-dir R --generate --cli claude ^
        --plugins-from %LS5_ROOT%\data\plugins
    python tools/new_work_production.py story --run-dir R --generate-provider openai
    python tools/new_work_production.py story --run-dir R --generate-provider gemini ^
        --premise "雨夜收攤" [--provider-db %LS5_ROOT%\data\receipts.sqlite3]
    python tools/new_work_production.py run --run-dir R [--plugins-from %LS5_ROOT%\data\plugins]
    python tools/new_work_production.py run --run-dir R --music-bed ASSET.wav ^
        --music-gain-db -16 [--series S ...]
    python tools/new_work_production.py run --run-dir R --series S --music-from-series

Series continuity (tools/series_state.py; deterministic, no model call):
    python tools/new_work_production.py story --run-dir R --spec story.json --series S ^
        [--state-root ROOT] [--reuse-from WORK] [--allow-similar]
    python tools/new_work_production.py run --run-dir R --series S --reuse-from WORK

With --series the story command runs the pre-generation gate before anything is staged and
the run command repeats it before the formal job exists: anti-formula (title repeat, n-gram
similarity to a recorded work, same structural signature as the previous work) and series
continuity (cast/roles, unknown character, missing lead, disappearing prop, series rules).
Warnings are recorded in the receipt and the series state; errors and anti-formula blocks
raise before a job is created, and --allow-similar records an explicit override.  --reuse-from
merges the prior accepted director-card style profile and voice settings into the new story
one field at a time (the story may override individual fields).  The series state root is
caller supplied (default %LS5_ROOT%\.local\series-state) and the formal data root %LS5_ROOT%\data is
never written.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from provider_settings import ProviderSettings  # noqa: E402  (path bootstrap above)
from production import (  # noqa: E402  (path bootstrap above)
    assemble_comfy,
    auto_producer,
    capability_catalog,
    creative_binding,
    output_sanity,
    plugin_dispatch,
    plugin_effects,
    plugin_registry,
    plugin_resources,
    review_video_qc,
    series_music,
)
from tools import series_state  # noqa: E402  (path bootstrap above)

STORY_SCHEMA = "ls5-new-work-story/1"
RECEIPT_SCHEMA = "ls5-new-work-production/1"
STAGES_SCHEMA = "ls5-new-work-stages/1"
BOOTSTRAP_SCHEMA = "ls5-new-work-plugin-bootstrap/1"
# L0/L1 content pack wiring: when a story spec declares no style, an installed data-only
# pack may supply the style_profile role through the same DirectorPlan/creative_binding
# path as an authored style. Explicit user/story style always wins; provenance is recorded
# in inputs/content_source.json and the receipt. No plugin code runs for this.
CONTENT_CAPABILITY = "content.style-profiles"
CONTENT_ROLE_STYLE = "style_profile"
CONTENT_SOURCE_SCHEMA = "ls5-content-source/1"
CONTENT_SOURCE_RELATIVE = "inputs/content_source.json"
# The P0 stage/plugin identity comes from the single capability catalog (P1). new-work keeps its
# fail-closed identity check (resolved plugin must equal the expected plugin id) unchanged.
VOICE_CAPABILITY, VOICE_PLUGIN = capability_catalog.required_production_plugins()[0]
STAGE_PLUGINS: dict[str, tuple[str, str]] = capability_catalog.plugin_stage_plugins()
REQUIRED_PLUGINS: tuple[tuple[str, str], ...] = capability_catalog.required_production_plugins()
DEFAULT_PLUGINS_FROM = Path(__file__).resolve().parent.parent / "data" / "plugins"
STORY_SHOTS_MIN = 2
STORY_SHOTS_MAX = 3
# Production creative text goes through the installed Studio writing-assistance path
# (shot_assist.WritingAssistance + provider_settings), never through a parallel provider
# client and never through the development-time agent.external-cli plugin.
PROVIDER_SOURCE_KIND = "provider"
LOCAL_PROVIDER = "local-llama-cpp"
LOCAL_SOURCE_KIND = "local-llama-cpp"
PROVIDER_CHOICES = ("openai", "gemini", "deepseek", LOCAL_PROVIDER)
STORY_SOURCE_KINDS = ("dev-cli-generated", PROVIDER_SOURCE_KIND, LOCAL_SOURCE_KIND)
DEFAULT_PROVIDER_DB = Path(__file__).resolve().parent.parent / "data" / "receipts.sqlite3"
LOCAL_TIMEZONE = timezone(timedelta(hours=8))  # Asia/Taipei, the production calendar day
PROVIDER_INSTRUCTION_MAX_CHARS = 1800  # shot_assist.WritingQuote.text limit
PROVIDER_UNKNOWN_RETRY_LIMIT = 1
PROVIDER_STORY_THEMES = (
    "收攤前最後一位客人",
    "雨天臨時借傘",
    "多找的一塊錢",
    "鄰居寄放的盆栽",
    "停電的十分鐘",
    "最後一班公車",
)
PROVIDER_BLOCKED_HELP = (
    "請在 Studio「服務設定」為該 provider 填入有效 API Key，並把「每次上限」（max_cost）"
    "調到高於單次估算成本；本工具不自行提高上限、不重試失效金鑰，也不會改用 "
    "agent.external-cli 或假造故事。"
)
PROVIDER_REASON_HELP = {
    "KEY_REJECTED": "provider 以 401 拒絕目前金鑰（KEY_REJECTED）",
    "PROVIDER_REJECTED": "provider 拒絕請求（HTTP 400，PROVIDER_REJECTED）",
    "BILLING_REQUIRED": "provider 要求計費設定（HTTP 402，BILLING_REQUIRED）",
    "MODEL_ACCESS_DENIED": "目前金鑰無此模型權限（HTTP 403，MODEL_ACCESS_DENIED）",
    "MODEL_UNAVAILABLE": "模型不可用（HTTP 404，MODEL_UNAVAILABLE）",
    "PROVIDER_LIMIT": "provider 限流（HTTP 429，PROVIDER_LIMIT）",
    "INCOMPLETE_DRAFT": "provider 回應未完成（既有介面的輸出上限可能不足，INCOMPLETE_DRAFT）",
    "EMPTY_OR_LONG_DRAFT": "provider 回應為空或過長（EMPTY_OR_LONG_DRAFT）",
}
PRODUCTION_VERDICT_SCHEMA = "ls5-delivery-verdict/1"
DIALOGUE_WINDOW_SCHEMA = "ls5-dialogue-window/1"
SERIES_CHECK_RELATIVE = "inputs/series_check.json"
# Shot rhythm: a planning estimate for spoken Mandarin dialogue (5-6 chars/s) plus
# one holdable moment per physical action beat. The estimate is a creative target;
# the measured voice window is always the floor.
SPEECH_MS_PER_CHAR = 320  # conservative director-planning estimate; voice gate keeps its own calibrated 180 ms/char
ACTION_BEAT_MS = 350
# Voice stage speech-extent measurement lives in production.output_sanity so the
# dialogue window and the output-sanity gate measure the same samples identically.
SILENCE_ABS_THRESHOLD = output_sanity.SILENCE_ABS_THRESHOLD
SPEECH_EDGE_PAD_MS = output_sanity.SPEECH_EDGE_PAD_MS
MIN_SIGNAL_PEAK = output_sanity.MIN_SIGNAL_PEAK
# Voice reproducibility: one stable seed per dialogue line, derived from the staged story
# spec sha + line index + text. The same story spec therefore produces the same TTS
# request; the voice plugin (1.1.0+) reseeds torch/numpy/random from it before generate.
VOICE_SEED_MODULUS = 2 ** 31
VOICE_SEED_ALGORITHM = "sha256(story_spec_sha256 + NUL + line_index + NUL + text) mod 2**31"


class NewWorkError(RuntimeError):
    """Fail-closed rejection of an unavailable stage, plugin or invalid story."""

    def __init__(self, code: str, message: str, *, stage: str | None = None,
                 details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.stage = stage
        self.details = details or {}

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "stage": self.stage, "message": str(self),
                **({"details": self.details} if self.details else {})}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


class RunScope:
    """Write fence: every file this tool writes must resolve under the run root."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()

    def path(self, *parts: str) -> Path:
        target = self.root.joinpath(*parts).resolve()
        try:
            target.relative_to(self.root)
        except ValueError:
            raise NewWorkError(
                "SCOPE_VIOLATION",
                f"refusing to write outside the run dir: {target} (root {self.root})",
            ) from None
        return target

    def ensure_dir(self, *parts: str) -> Path:
        target = self.path(*parts)
        target.mkdir(parents=True, exist_ok=True)
        return target

    def write_json(self, relative: str, payload: Any) -> Path:
        target = self.path(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        os.replace(temporary, target)
        return target

    def write_text(self, relative: str, text: str) -> Path:
        target = self.path(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, target)
        return target


# ---------------------------------------------------------------------------
# Story input (development-time creative input, not production autonomy)
# ---------------------------------------------------------------------------

def _require(condition: bool, message: str, code: str = "STORY_INVALID") -> None:
    if not condition:
        raise NewWorkError(code, message)


def _story_lines(spec: dict[str, Any]) -> list[dict[str, Any]]:
    from production.skill_rules import validate_subtitle_cue

    shots = spec.get("shots")
    dialogue = spec.get("dialogue")
    _require(isinstance(shots, list) and STORY_SHOTS_MIN <= len(shots) <= STORY_SHOTS_MAX,
             f"story needs {STORY_SHOTS_MIN}-{STORY_SHOTS_MAX} shots, got "
             f"{len(shots) if isinstance(shots, list) else 'none'}")
    shot_numbers = []
    for index, shot in enumerate(shots, start=1):
        _require(isinstance(shot, dict), f"shot {index} must be an object")
        number = shot.get("shot", index)
        _require(isinstance(number, int) and not isinstance(number, bool) and number == index,
                 f"shot entries must be numbered 1..{len(shots)} in order")
        shot_numbers.append(number)
    _require(isinstance(dialogue, list) and bool(dialogue),
             "story needs at least one dialogue line")
    lines: list[dict[str, Any]] = []
    for index, cue in enumerate(dialogue):
        _require(isinstance(cue, dict), f"dialogue line {index} must be an object")
        text = str(cue.get("text") or "").strip()
        english = str(cue.get("text_en") or "").strip()
        compact = str(cue.get("text_zh_compact") or "").strip() or text
        _require(bool(text), f"dialogue line {index} has no text")
        _require(bool(english), f"dialogue line {index} has no text_en")
        _require(isinstance(cue.get("shot"), int) and cue["shot"] in shot_numbers,
                 f"dialogue line {index} references unknown shot {cue.get('shot')!r}")
        ok, reason = validate_subtitle_cue(compact, english)
        _require(ok, f"dialogue line {index} subtitle contract: {reason}")
        speaker = str(cue.get("speaker") or "C01").strip() or "C01"
        line = dict(cue)
        line.update({"speaker": speaker, "text": text, "text_en": english,
                     "text_zh_compact": compact})
        lines.append(line)
    return lines


def _require_provider_source(source: dict[str, Any]) -> None:
    """A provider story must carry the real writing-assistance provenance, not a claim."""
    def invalid(detail: str) -> NewWorkError:
        return NewWorkError("STORY_INVALID", "provider story source " + detail)

    if source.get("provider") not in PROVIDER_CHOICES:
        raise invalid(f"provider must be one of {PROVIDER_CHOICES}")
    if not isinstance(source.get("model"), str) or not source["model"].strip():
        raise invalid("needs the provider model id")
    operation = source.get("operation_id")
    try:
        parsed_operation = uuid.UUID(str(operation))
    except (AttributeError, TypeError, ValueError):
        raise invalid("needs a UUID operation_id from the writing-assistance receipt") from None
    if parsed_operation.version != 4:
        raise invalid("operation_id must be the UUID4 used for the provider submission")
    usage = source.get("usage")
    if not isinstance(usage, dict) or not usage:
        raise invalid("needs the provider usage/token receipt")
    for key, value in usage.items():
        if not isinstance(key, str) or not isinstance(value, int) or isinstance(value, bool)                 or value < 0:
            raise invalid(f"usage[{key!r}] must be a non-negative integer token count")
    cost = source.get("estimated_cost_cents")
    if not isinstance(cost, int) or isinstance(cost, bool) or cost < 0:
        raise invalid("needs a non-negative integer estimated_cost_cents")
    for key in ("response_id", "request_id"):
        value = source.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise invalid(f"{key} must be a non-empty string or null")
    attempts = source.get("attempts")
    if attempts is not None and (not isinstance(attempts, int) or isinstance(attempts, bool)
                                 or attempts < 0):
        raise invalid("attempts must be a non-negative integer when present")


def _validate_story_series_fields(spec: dict[str, Any]) -> None:
    """Optional series-continuity fields: declared props, voice settings, intentional cast."""
    props = spec.get("props")
    if props is not None:
        _require(isinstance(props, list), "story props must be a list")
        for index, item in enumerate(props):
            name = item if isinstance(item, str) else (
                item.get("name") if isinstance(item, dict) else None)
            _require(isinstance(name, str) and bool(name.strip()),
                     f"story prop {index} needs a name")
    voice = spec.get("voice")
    if voice is not None:
        _require(isinstance(voice, dict), "story voice must be an object")
        unknown = set(voice) - {"device", "timesteps"}
        _require(not unknown, f"story voice has unsupported keys: {sorted(unknown)}")
        if "device" in voice:
            _require(voice["device"] in ("cuda", "cpu"),
                     "story voice device must be cuda or cpu")
        if "timesteps" in voice:
            _require(isinstance(voice["timesteps"], int)
                     and not isinstance(voice["timesteps"], bool)
                     and 1 <= voice["timesteps"] <= 50,
                     "story voice timesteps must be an integer 1..50")
    series_block = spec.get("series")
    if series_block is not None:
        _require(isinstance(series_block, dict), "story series block must be an object")
        unknown = set(series_block) - {"intentional_new_characters"}
        _require(not unknown,
                 f"story series block has unsupported keys: {sorted(unknown)}")
        names = series_block.get("intentional_new_characters")
        if names is not None:
            _require(isinstance(names, list)
                     and all(isinstance(name, str) and name.strip() for name in names),
                     "story series.intentional_new_characters must be character names")


def validate_story_spec(raw: Any) -> dict[str, Any]:
    """Validate one story spec dict; fail closed on anything the pipeline cannot use."""
    _require(isinstance(raw, dict), "story spec must be a JSON object")
    spec = dict(raw)
    _require(spec.get("schema") == STORY_SCHEMA,
             f"story schema must be {STORY_SCHEMA}")
    _require(isinstance(spec.get("title"), str) and bool(spec["title"].strip()),
             "story title is required")
    _require(spec.get("mode") == "custom_story",
             "story mode must be custom_story (the only dialogue-driven custom path)")
    source = spec.get("source")
    _require(isinstance(source, dict), "story source provenance is required")
    _require(source.get("kind") in STORY_SOURCE_KINDS,
             'story source.kind must be "dev-cli-generated" (development-time input) or '
             '"provider" or "local-llama-cpp" (production creative text)')
    if source.get("kind") in (PROVIDER_SOURCE_KIND, LOCAL_SOURCE_KIND):
        _require_provider_source(source)
        _require((source.get("provider") == LOCAL_PROVIDER) ==
                 (source.get("kind") == LOCAL_SOURCE_KIND),
                 "local provider and local source kind must agree")
    _require(isinstance(spec.get("characters"), dict) and bool(spec["characters"]),
             "story characters are required")
    _require(isinstance(spec.get("settings"), dict) and bool(spec["settings"]),
             "story settings are required")
    _validate_story_series_fields(spec)
    spec["dialogue"] = _story_lines(spec)
    for index, shot in enumerate(spec["shots"], start=1):
        _require(bool(str(shot.get("beat") or shot.get("purpose") or "").strip()),
                 f"shot {index} needs a beat or purpose")
        explicit = shot.get("duration_ms")
        if explicit is not None:
            _require(isinstance(explicit, int) and not isinstance(explicit, bool)
                     and explicit > 0,
                     f"shot {index} duration_ms must be a positive integer")
    return spec


def load_story_file(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise NewWorkError("STORY_INVALID", f"cannot read story spec {path}: {exc}") from exc
    return validate_story_spec(raw)


# ---------------------------------------------------------------------------
# L0/L1 content pack content (style role) — read-only, explicit style always wins
# ---------------------------------------------------------------------------

def content_data_dir(run_dir: Path | str, *, source: Path | None = None) -> Path | None:
    """Data dir whose <data>/plugins registry supplies content packs, or None.

    An isolated run dir uses its own bootstrapped registry. Before the bootstrap (or for
    the formal `story` command) the read-only default plugin source stands in, because
    bootstrap copies that same registry byte for byte into the run dir afterwards. A
    caller-supplied source may be either a data dir (contains plugins/) or a plugins root;
    an unreadable explicit source fails closed instead of silently disabling content.
    """
    from production import plugin_registry

    if source is not None:
        path = Path(source)
        if (plugin_registry.plugins_root(path) / "state.json").is_file():
            return path
        if path.name == "plugins" and (path / "state.json").is_file():
            return path.parent
        raise NewWorkError("CONTENT_SOURCE_INVALID",
                           f"content source has no plugin registry state: {path}")
    root = Path(run_dir)
    if (plugin_registry.plugins_root(root) / "state.json").is_file():
        return root
    default_root = Path(DEFAULT_PLUGINS_FROM)
    if (default_root / "state.json").is_file():
        return default_root.parent
    return None


def resolve_content_style(run_dir: Path | str, *, content_from: Path | None = None,
                          selector: str | None = None) -> dict[str, Any] | None:
    """Resolve the style_profile role through production.plugin_registry (read-only).

    Returns None when no plugin data root exists at all. An installed but corrupt pack
    fails closed: silently falling back to built-in defaults would hide tampering.
    """
    data_dir = content_data_dir(run_dir, source=content_from)
    if data_dir is None:
        return None
    try:
        return plugin_registry.resolve_content(data_dir, CONTENT_CAPABILITY,
                                               CONTENT_ROLE_STYLE, selector=selector)
    except plugin_registry.PluginError as exc:
        raise NewWorkError("CONTENT_PACK_INVALID",
                           f"installed content pack rejected: {exc}") from exc


def shot_duration_evidence(shot_plan: list[dict[str, Any]]) -> dict[str, Any]:
    """Constraint provenance for the planned shot lengths (bounded style cut_ms)."""
    ranges = sorted({(int(row["bounds_ms"][0]), int(row["bounds_ms"][1]))
                     for row in shot_plan})
    sources = sorted({str(row.get("bounds_source") or "unknown") for row in shot_plan})
    return {
        "schema": "ls5-shot-duration-evidence/1",
        "constraint_source": sources[0] if len(sources) == 1 else "mixed",
        "cut_ms": [list(pair) for pair in ranges],
        "clamped": [{"shot": row["shot"], "requested_ms": row["requested_ms"],
                     "applied_ms": row["duration_ms"], "reason": row["clamp_reason"]}
                    for row in shot_plan if row.get("clamped")],
    }


def content_source_block(resolution: dict[str, Any] | None, *,
                         explicit_style: bool,
                         shot_plan: list[dict[str, Any]] | None = None
                         ) -> dict[str, Any]:
    """Receipt/inputs evidence for the director style source (ls5-content-source/1).

    When a content pack supplied the style, the block also records which planned shot
    lengths its cut_ms range clamped and why; the applied DirectorPlan value is the
    clamped one, so the constraint is applied and reported instead of being dropped.
    """
    header = {"schema": CONTENT_SOURCE_SCHEMA, "role": CONTENT_ROLE_STYLE,
              "capability": CONTENT_CAPABILITY}
    if explicit_style:
        return {**header, "source": "story_spec",
                "reasons": ["story spec declares style; explicit user/story style always wins"]}
    if resolution is not None and resolution.get("status") == "resolved":
        block = {
            **header, "source": "plugin",
            "plugin": resolution.get("plugin"), "version": resolution.get("version"),
            "kind": resolution.get("kind"), "license": resolution.get("license"),
            "asset": resolution.get("asset"),
            "asset_schema": resolution.get("asset_schema"),
            "media_type": resolution.get("media_type"),
            "sha256": resolution.get("sha256"), "digest": resolution.get("digest"),
            "bytes": resolution.get("bytes"),
            "manifest_sha256": resolution.get("manifest_sha256"),
            "selector": resolution.get("selector"),
        }
        if shot_plan is not None:
            block["shot_duration"] = shot_duration_evidence(shot_plan)
        return block
    return {**header, "source": "none",
            "reasons": list((resolution or {}).get("reasons")
                            or ["no installed content pack provides a style profile"]),
            "skipped": list((resolution or {}).get("skipped") or [])}


def planning_style(spec: dict[str, Any],
                   content_style: dict[str, Any] | None = None
                   ) -> tuple[dict[str, Any], str]:
    """The style that planning and DirectorPlan validation will use, and its source.

    An explicit user/story style always wins; otherwise a resolved content-pack style is
    used; otherwise the built-in defaults. The source label travels with the shot-duration
    evidence so a clamped length always names the constraint that clamped it.
    """
    style = spec.get("style") if isinstance(spec.get("style"), dict) else {}
    if style:
        return style, "story_spec"
    if isinstance(content_style, dict) and content_style:
        return content_style, "content_pack"
    return {}, "style_default"


def shot_duration_plan(spec: dict[str, Any],
                       *, content_style: dict[str, Any] | None = None
                       ) -> list[dict[str, Any]]:
    """Derive one shot duration target per shot from the story content, not a constant.

    Inputs are the story's own data: the spoken dialogue length (character count at a
    documented planning rate) and the physical action beats in the blocking (clauses).
    The bounds are the effective style cut range (explicit story style, else resolved
    content-pack style, else the built-in default). A story may still pin a shot duration
    explicitly; it is bounded by the effective style range either way, and every clamp
    records the requested/applied length, the range and the constraint source, so the
    DirectorPlan style contract can never be violated by unlisted planning defaults.
    The result is persisted in the director plan (shots[].duration_ms) and becomes the
    plan side of the timeline's max(plan, dialogue-window) shot rule.
    """
    from production import skill_rules

    style, bounds_source = planning_style(spec, content_style)
    cut_range = style.get("cut_ms") or [2300, 8000]
    cut_low, cut_high = int(cut_range[0]), int(cut_range[1])
    _require(0 < cut_low <= cut_high, "story style cut_ms range is invalid")
    lines_by_shot: dict[int, list[dict[str, Any]]] = {}
    for cue in spec["dialogue"]:
        lines_by_shot.setdefault(int(cue["shot"]), []).append(cue)
    plan: list[dict[str, Any]] = []
    for index, shot in enumerate(spec["shots"], start=1):
        lines = lines_by_shot.get(index, [])
        spoken_chars = sum(len(str(line.get("text") or "").strip()) for line in lines)
        beats = skill_rules.action_beats(shot.get("blocking") or shot.get("beat") or "")
        speech_ms = spoken_chars * SPEECH_MS_PER_CHAR
        action_ms = beats * ACTION_BEAT_MS
        explicit = shot.get("duration_ms")
        requested = int(explicit) if explicit is not None else speech_ms + action_ms
        duration = min(max(requested, cut_low), cut_high)
        clamp_reason = None
        if duration > requested:
            clamp_reason = (f"planned {requested} ms is below the style cut_ms minimum "
                            f"{cut_low}")
        elif duration < requested:
            clamp_reason = (f"planned {requested} ms is above the style cut_ms maximum "
                            f"{cut_high}")
        plan.append({
            "shot": index,
            "duration_ms": duration,
            "requested_ms": requested,
            "dialogue_chars": spoken_chars,
            "action_beats": beats,
            "speech_estimate_ms": speech_ms,
            "action_estimate_ms": action_ms,
            "bounds_ms": [cut_low, cut_high],
            "bounds_source": bounds_source,
            "source": "story_spec" if explicit is not None else "dialogue+action",
            "clamped": duration != requested,
            "clamp_reason": clamp_reason,
        })
    return plan


def build_director_plan(spec: dict[str, Any],
                         *, content_style: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compile the story into a validated director card for creative_binding/KEYFRAMES.

    The card is creative direction, not generated media: production.creative_binding
    validates it through production.director_bridge.DirectorPlan and the whitelisted
    look reaches the npr.illustration request under params.creative.

    content_style is the already-validated style_profile payload of an installed L0/L1
    content pack. It is used only when the story spec has no style of its own: an
    explicit user/story style (including a series-reused one) always wins, and the same
    DirectorPlan/creative_binding path then carries either style to KEYFRAMES and CLIPS.
    Shot lengths are planned inside the effective style's cut_ms range, so a pack range
    tighter than the built-in default clamps the plan instead of failing validation.
    """
    from production import director_bridge

    style_raw, _ = planning_style(spec, content_style)
    lens = [int(value) for value in style_raw.get("lens_mm") or [35, 50]]
    moves = [str(value) for value in style_raw.get("moves") or ["locked", "slow-push"]]
    kelvin_range = style_raw.get("light_kelvin") or [3800, 4800]
    cut_range = style_raw.get("cut_ms") or [2300, 8000]
    kelvin_low, kelvin_high = int(kelvin_range[0]), int(kelvin_range[1])
    cut_low, cut_high = int(cut_range[0]), int(cut_range[1])
    _require(len(lens) >= 1 and len(moves) >= 1 and kelvin_low <= kelvin_high
             and 0 < cut_low <= cut_high, "story style ranges are invalid")

    characters = spec["characters"]
    assets = []
    for index, (character_id, character) in enumerate(sorted(characters.items()), start=1):
        _require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", str(character_id)) is not None,
                 f"character id {character_id!r} is not a director_bridge ID")
        info = character if isinstance(character, dict) else {}
        name = str(info.get("name") or character_id)
        assets.append({
            "asset_id": str(character_id),
            "candidate_id": str(info.get("candidate_id") or f"cand-{index:02d}"),
            "binding_version": 1,
            "sha256": hashlib.sha256(name.encode("utf-8")).hexdigest(),
        })
    asset_ids = [asset["asset_id"] for asset in assets]

    lines_by_shot: dict[int, list[dict[str, str]]] = {}
    for cue in spec["dialogue"]:
        lines_by_shot.setdefault(int(cue["shot"]), []).append(
            {"speaker": cue["speaker"], "text": cue["text"]})

    cut_high = max(cut_high, 4000)
    kelvin_default = min(max(4400, kelvin_low), kelvin_high)
    # Plan with the effective style range (explicit style, else pack style, else the
    # built-in default) so the plan's shot lengths satisfy the style the plan declares.
    durations = shot_duration_plan(spec, content_style=content_style)
    shots = []
    for index, shot in enumerate(spec["shots"], start=1):
        movement = str(shot.get("move") or moves[0])
        if movement not in moves:
            movement = moves[0]
        lens_mm = int(shot.get("lens_mm") or lens[0])
        if lens_mm not in lens:
            lens_mm = lens[0]
        kelvin = min(max(int(shot.get("kelvin") or kelvin_default), kelvin_low), kelvin_high)
        duration_ms = int(durations[index - 1]["duration_ms"])
        shots.append({
            "shot_id": f"S{index:02d}",
            "beat": str(shot.get("beat") or "推進"),
            "purpose": str(shot.get("purpose") or shot.get("beat") or "推進"),
            "blocking": str(shot.get("blocking") or "角色在現場完成動作。"),
            "framing": str(shot.get("framing") or style_raw.get("framing") or "35mm 中景"),
            "lens_mm": lens_mm,
            "move": movement,
            "lighting": str(shot.get("lighting") or style_raw.get("light_direction") or "暖光"),
            "kelvin": kelvin,
            "duration_ms": duration_ms,
            "cut_reason": str(shot.get("cut_reason") or "動作完成後切鏡。"),
            "entry": str(shot.get("entry") or "承接前鏡。"),
            "exit": str(shot.get("exit") or "動作收尾。"),
            "dialogue": lines_by_shot.get(index, []),
            "asset_ids": asset_ids[:1] if asset_ids else [],
        })
    _require(all(shot["asset_ids"] for shot in shots),
             "story needs at least one character asset")
    plan = {
        "schema_version": 1,
        "project_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"ls5-new-work:{spec['title']}")),
        "episode_id": str(style_raw.get("episode_id") or "NW01"),
        "scene_id": "S01",
        "version": 1,
        "script": {"path": "inputs/story_spec.json",
                   "sha256": _digest({key: spec[key] for key in
                                       ("title", "characters", "dialogue", "shots")})},
        "screenplay_scene": "1-1",
        "conflict": str(spec.get("conflict") or spec["shots"][0].get("beat") or spec["title"]),
        "style": {
            "id": str(style_raw.get("id") or "new-work-warm-real"),
            "version": 1,
            "title": str(style_raw.get("title") or "新作寫實短劇"),
            "lens_mm": sorted({int(value) for value in lens}),
            "moves": moves,
            "light_kelvin": [kelvin_low, kelvin_high],
            "cut_ms": [cut_low, cut_high],
            "framing": str(style_raw.get("framing") or "35mm 中景交代關係"),
            "light_direction": str(style_raw.get("light_direction") or "暖黃主光"),
            "palette": str(style_raw.get("palette") or "低飽和木色、暖灰、自然膚色"),
            "edit": str(style_raw.get("edit") or "反應完成後切鏡"),
            "performance": str(style_raw.get("performance") or "自然音量，手勢與停頓"),
            "sound": str(style_raw.get("sound") or "保留室內環境底聲"),
        },
        "assets": assets,
        "shots": shots,
    }
    try:
        director_bridge.DirectorPlan.model_validate(plan)
    except Exception as exc:  # pydantic ValidationError and friends
        raise NewWorkError("STORY_INVALID", f"director card rejected: {exc}") from exc
    return plan


def verify_local_story_receipt(run_dir: Path, spec: dict[str, Any]) -> None:
    """Bind a local creative input to its persisted writing and GPU receipts."""
    source = spec["source"]
    if source.get("kind") != LOCAL_SOURCE_KIND:
        return
    import local_writing
    import shot_assist
    try:
        scope = RunScope(run_dir)
        evidence = json.loads(scope.path("evidence/provider-generation.json").read_text(encoding="utf-8"))
        instruction = build_provider_story_instruction(evidence["brief"], evidence["shots"])
        instruction_hash = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
        request = shot_assist.WritingQuote(provider=LOCAL_PROVIDER, target="story", text=instruction)
        model, payload, _ = shot_assist.writing_parameters(request)
        digest = shot_assist.writing_digest(LOCAL_PROVIDER, model, payload)
        db_path = scope.path("provider/provider-settings.sqlite3")
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT payload_sha256,receipt FROM writing_assistance_v1 WHERE operation_id=?",
                             (source["operation_id"],)).fetchone()
            _require(row is not None and row[0] == digest, "local writing request receipt mismatch")
            receipt = json.loads(row[1])
            local = receipt["local_receipt"]
            lease = local["lease_operation_id"]
            gpu = db.execute("SELECT is_active,outcome,provider_job_id FROM gpu_operations_v1 WHERE operation_id=?",
                             (lease,)).fetchone()
            parent = db.execute("SELECT parent_operation_id FROM gpu_reservation_parents_v1 WHERE operation_id=?",
                                (lease,)).fetchone()
        profile = next(p for p in local_writing.PROFILES if p["alias"] == receipt["model"])
        _require(instruction_hash == source["instruction_sha256"] == evidence["instruction_sha256"],
                 "local writing instruction receipt mismatch")
        _require(receipt.get("status") == "DRAFT" and receipt.get("operation_id") == source["operation_id"]
                 and receipt.get("model") == source["model"] and receipt.get("usage") == source["usage"]
                 and receipt.get("response_id") == source["response_id"]
                 and receipt.get("estimated_cost_cents") == source["estimated_cost_cents"] == 0,
                 "local writing result receipt mismatch")
        _require(local.get("transport") == "loopback" and local.get("host_admission") == "CLAIMED"
                 and local.get("model_sha256") == profile["model_sha256"]
                 and local.get("runtime_sha256") == profile["binary_sha256"]
                 and local.get("runtime_dll_sha256") == profile["dll_sha256"]
                 and gpu == (0, "COMPLETED", lease) and parent == (source["operation_id"],),
                 "local execution or GPU receipt mismatch")
        raw = _extract_json_object(receipt["text"])
        raw.update(schema=STORY_SCHEMA, mode="custom_story", source=source)
        _require(validate_story_spec(raw) == spec, "local story differs from writing receipt")
    except (OSError, ValueError, KeyError, TypeError, StopIteration, sqlite3.Error) as exc:
        raise NewWorkError("LOCAL_RECEIPT_INVALID", "local writing receipt unavailable or invalid") from exc


def stage_story(run_dir: Path, *, spec_path: Path | None = None,
                spec: dict[str, Any] | None = None,
                content_from: Path | None = None,
                require_content: bool = False) -> dict[str, Any]:
    """Stage a validated story spec plus its director card under <run>/inputs/.

    With no style declared by the story, an installed data-only content pack may supply
    the style_profile role (L0/L1). The payload enters the same DirectorPlan as an
    authored style, so creative_binding compiles KEYFRAMES/CLIPS from it unchanged.
    Provenance is written to inputs/content_source.json only when a pack was applied;
    requiring content fails closed when no pack resolves. An explicit style always wins.
    """
    from production.director_bridge import DirectorPlan

    scope = RunScope(run_dir)
    scope.ensure_dir("inputs")
    if spec is None:
        _require(spec_path is not None, "stage_story needs a spec path or dict")
        spec = load_story_file(Path(spec_path))
    else:
        spec = validate_story_spec(spec)
    verify_local_story_receipt(run_dir, spec)
    explicit_style = isinstance(spec.get("style"), dict) and bool(spec["style"])
    resolution: dict[str, Any] | None = None
    if not explicit_style:
        resolution = resolve_content_style(run_dir, content_from=content_from)
        if require_content and (resolution is None
                                or resolution.get("status") != "resolved"):
            raise NewWorkError(
                "CONTENT_REQUIRED",
                f"require_content is set but no installed content pack provides the "
                f"{CONTENT_ROLE_STYLE} role (capability {CONTENT_CAPABILITY})")
    style_payload = (resolution.get("data")
                     if resolution is not None and resolution.get("status") == "resolved"
                     else None)
    plan = build_director_plan(spec, content_style=style_payload)
    spec_path_out = scope.write_json("inputs/story_spec.json", spec)
    plan_path_out = scope.write_json("inputs/director_plan.json", plan)
    shot_plan = shot_duration_plan(spec, content_style=style_payload)
    content_source = content_source_block(resolution, explicit_style=explicit_style,
                                          shot_plan=shot_plan)
    marker = scope.path(CONTENT_SOURCE_RELATIVE)
    if content_source["source"] == "plugin":
        scope.write_json(CONTENT_SOURCE_RELATIVE, content_source)
    elif marker.is_file():
        marker.unlink()  # a re-stage without pack content owns the inputs dir, not a stale block
    creative = creative_binding.block_for_plan(
        DirectorPlan.model_validate(plan), "KEYFRAMES",
        [shot["shot"] for shot in spec["shots"]])
    return {
        "story_spec": str(spec_path_out),
        "story_sha256": _sha256_file(spec_path_out),
        "director_plan": str(plan_path_out),
        "director_plan_sha256": _sha256_file(plan_path_out),
        "creative_sha256": creative_binding.digest(creative) if creative else None,
        "creative_shots": [row["shot"] for row in (creative or {}).get("shots", [])],
        "content_source": content_source,
        "shot_plan": shot_plan,
        "title": spec["title"],
        "shots": len(spec["shots"]),
        "dialogue_lines": len(spec["dialogue"]),
        "source": spec["source"],
    }


# ---------------------------------------------------------------------------
# Series continuity + reuse pre-generation gate (tools/series_state.py)
# ---------------------------------------------------------------------------

def series_preflight(spec: dict[str, Any], *, series: str | None,
                     state_root: Path | None = None,
                     reuse_from: str | None = None,
                     allow_similar: bool = False,
                     similarity_threshold: float | None = None,
                     intentional_new_characters: Sequence[str] = ()
                     ) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Apply reuse to a validated story, then run the anti-formula/continuity gate.

    The returned spec is the story the caller must stage.  A blocked story raises before
    any story/director card exists, so no job or media generation can start.
    """
    if not series:
        if reuse_from or allow_similar:
            raise NewWorkError("SERIES_REQUIRED",
                               "--reuse-from and --allow-similar need --series")
        return spec, None
    state = series_state.SeriesState(state_root, series)
    reuse = None
    if reuse_from:
        prior = state.work(reuse_from)
        if prior is None:
            raise NewWorkError(
                "SERIES_REUSE_MISSING",
                f"series {series!r} has no accepted work {reuse_from!r} to reuse",
                details={"series": series, "work": reuse_from,
                         "works": [work["work_id"] for work in state.works]})
        spec, reuse = series_state.apply_reuse(spec, prior)
    story_series = spec.get("series") if isinstance(spec.get("series"), dict) else {}
    intentional = list(intentional_new_characters)
    intentional.extend(story_series.get("intentional_new_characters") or [])
    check = series_state.check_story(
        state, spec, allow_similar=allow_similar,
        similarity_threshold=similarity_threshold,
        intentional_new_characters=intentional)
    if reuse is not None:
        check["reuse"] = reuse
        check["reuse_source"] = reuse.get("source_work_id")
        check["reuse_style_sha256"] = reuse.get("source_style_sha256")
        check["reuse_story_sha256"] = reuse.get("source_story_sha256")
    if not check["ok"]:
        anti = [issue for issue in check["errors"] if issue.get("kind") == "anti_formula"]
        raise NewWorkError(
            "SERIES_SIMILAR" if anti else "SERIES_CONTINUITY",
            "; ".join(str(issue.get("message")) for issue in check["errors"]),
            details={"series_check": check})
    return spec, check


def series_receipt_block(check: dict[str, Any],
                         recorded: dict[str, Any] | None) -> dict[str, Any]:
    """Receipt block: anti-formula, continuity, reuse provenance and state record result."""
    block = dict(check)
    block["record"] = recorded
    reuse = block.get("reuse") or {}
    if reuse:
        block["reuse_source"] = reuse.get("source_work_id")
        block["reuse_style_sha256"] = reuse.get("source_style_sha256")
        block["reuse_story_sha256"] = reuse.get("source_story_sha256")
    return block


def record_series_work(check: dict[str, Any], spec: dict[str, Any], scope: RunScope,
                       receipt: dict[str, Any], plan: dict[str, Any],
                       plan_file: Path) -> dict[str, Any]:
    """Record an accepted run in the series state; failure is reported, not fatal."""
    try:
        state = series_state.SeriesState(check["state_root"], check["series"])
        record = series_state.build_work_record(
            check["series"], spec, run_dir=scope.root, work_id=scope.root.name,
            date=series_state.local_date(receipt.get("generated_at")),
            story_sha256=_sha256_file(scope.path("inputs", "story_spec.json")),
            director_plan=plan, director_plan_sha256=_sha256_file(plan_file),
            receipt=receipt, admission=check)
        state.record(record)
        return {"work_id": record["work_id"], "date": record["date"],
                "state_path": str(state.path),
                "state_sha256": series_state.sha256_file(state.path)}
    except (OSError, ValueError, series_state.SeriesStateError) as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


# ---------------------------------------------------------------------------
# Optional series music bed (locally generated asset; production.series_music)
# ---------------------------------------------------------------------------

def _music_error(exc: series_music.MusicBedError) -> NewWorkError:
    return NewWorkError(exc.code, str(exc))


def resolve_music_bed(*, bed_path: Path | None, gain_db: float | None,
                      from_series: bool, series: str | None,
                      state_root: Path | None) -> dict[str, Any] | None:
    """Resolve --music-bed / --music-from-series into one verified music spec.

    The bed is verified before any job exists (readable audio, sidecar manifest sha256
    matches the file when present); a bed recorded in the series state is re-verified
    against the sha256 the accepted work was recorded with.  Absent options return None,
    which keeps the dialogue-only ASSEMBLE path untouched.
    """
    if bed_path is None and not from_series:
        if gain_db is not None:
            raise NewWorkError(
                "MUSIC_OPTION_INVALID",
                "--music-gain-db needs --music-bed or --music-from-series")
        return None
    if bed_path is not None and from_series:
        raise NewWorkError("MUSIC_OPTION_INVALID",
                           "--music-bed and --music-from-series are mutually exclusive")
    source, source_work_id = "cli", None
    if from_series:
        if not series:
            raise NewWorkError("SERIES_REQUIRED", "--music-from-series needs --series")
        state = series_state.SeriesState(state_root, series)
        prior = state.last_work()
        block = (prior or {}).get("music")
        asset = block.get("asset") if isinstance(block, dict) else None
        if not isinstance(asset, dict) or not asset.get("path") or not asset.get("sha256"):
            raise NewWorkError(
                "MUSIC_REUSE_UNAVAILABLE",
                f"series {series!r} has no accepted work with a recorded music bed"
                + (f" (last work: {prior.get('work_id')!r})" if prior else ""))
        bed_path = Path(str(asset["path"]))
        recorded_sha = str(asset["sha256"])
        if not bed_path.is_file():
            raise NewWorkError(
                "MUSIC_REUSE_UNAVAILABLE",
                f"recorded series music asset is missing: {bed_path}")
        actual = _sha256_file(bed_path)
        if actual != recorded_sha:
            raise NewWorkError(
                "MUSIC_REUSE_SHA256_MISMATCH",
                f"recorded series music asset {bed_path} is {actual}, accepted work "
                f"{prior.get('work_id')!r} recorded {recorded_sha}; refusing to reuse it")
        gain_db = gain_db if gain_db is not None else block.get("gain_db")
        source_work_id = prior.get("work_id")
        source = "series"
    try:
        resolved_gain = (series_music.DEFAULT_MUSIC_GAIN_DB if gain_db is None
                         else series_music.validate_gain_db(gain_db))
        asset = series_music.load_asset(Path(str(bed_path)))
    except series_music.MusicBedError as exc:
        raise _music_error(exc) from exc
    return {"schema": series_music.SCHEMA, "source": source,
            "source_work_id": source_work_id, "gain_db": resolved_gain,
            "asset": asset}


def stage_music_bed(workspace: Path, music: dict[str, Any]) -> dict[str, Any]:
    """Copy the verified bed into the job workspace and record what was staged."""
    try:
        staged = series_music.stage_bed(workspace, music["asset"])
    except series_music.MusicBedError as exc:
        raise _music_error(exc) from exc
    music["staged_bed"] = staged
    music["staged_bed_path"] = staged["path"]
    return staged


def music_assemble_executor(recorder: StageRecorder, music: dict[str, Any]):
    """ASSEMBLE through the deterministic music-bed mix; QC/verdict stay formal core."""

    def run(job: dict[str, Any], data_dir: Path) -> dict[str, Any]:
        started = time.monotonic()
        try:
            result = auto_producer.assemble_music_bed(job, data_dir, {
                "staged_bed_path": music["staged_bed_path"],
                "gain_db": music["gain_db"]})
        except series_music.MusicBedError as exc:
            raise auto_producer.AutoStageError(
                "ASSET_QA_FAILED", f"ASSEMBLE music mix failed: {exc}") from exc
        mix = result.get("music_mix") or {}
        recorder.record("ASSEMBLE", {
            "executor": "production.auto_producer.assemble_music_bed "
                        "(ffmpeg filter_complex, voice-keyed sidechain ducking)",
            "music_asset_sha256": music["asset"]["sha256"],
            "music_gain_db": music["gain_db"],
            "music_license": music["asset"]["license"],
            "dialogue_lines": mix.get("dialogue_lines"),
            "premix_sha256": (mix.get("premix") or {}).get("sha256"),
            "graph_sha256": series_music.graph_sha256(mix.get("graph") or {}),
            "elapsed_s": round(time.monotonic() - started, 3),
        })
        return result

    return run


def _effective_voice(spec: dict[str, Any], check: dict[str, Any] | None,
                     voice_device: str | None,
                     voice_timesteps: int | None) -> dict[str, Any]:
    """CLI explicit > story override > reused prior voice > tool default."""
    reuse = ((check or {}).get("reuse") or {}).get("voice") or {}
    story_voice = spec.get("voice") if isinstance(spec.get("voice"), dict) else {}
    if voice_device is not None or voice_timesteps is not None:
        source = "cli"
    elif reuse.get("source") == "story":
        source = "story"
    elif reuse:
        source = "reuse"
    elif story_voice:
        source = "story"
    else:
        source = "default"
    return {
        "device": str(voice_device or story_voice.get("device")
                      or reuse.get("settings", {}).get("device") or "cuda"),
        "timesteps": int(voice_timesteps or story_voice.get("timesteps")
                         or reuse.get("settings", {}).get("timesteps") or 10),
        "source": source,
    }


# ---------------------------------------------------------------------------
# Plugin registry bootstrap + fail-closed availability
# ---------------------------------------------------------------------------

def _plugin_version_files(version_dir: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for path in sorted(version_dir.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            files[path.relative_to(version_dir).as_posix()] = _sha256_file(path)
    return files


def _stage_for_capability(capability: str) -> str | None:
    for stage, definition in capability_catalog.STAGE_CAPABILITIES.items():
        if capability in definition["capabilities"]:
            return stage
    return None


def _stage_discovery(data_dir: Path, stage: str) -> dict[str, Any]:
    """Deterministic ordered candidate discovery for one formal stage (discovery v1).

    Read-only; a registry failure degrades to a structured reason so the caller can record
    it and fail closed instead of crashing before a job exists.
    """
    try:
        return capability_catalog.discover(Path(data_dir), stage=str(stage))
    except (plugin_registry.PluginError, OSError) as exc:
        return {"schema": capability_catalog.DISCOVERY_SCHEMA, "stage": str(stage),
                "role": None, "requested": [], "expected_plugin": None,
                "matches_expected": None, "selected": None, "capability": None,
                "fallback_chain": [], "considered": [], "skipped": [], "retired": [],
                "alternatives": {"declared": [], "used": [], "skipped": []},
                "reasons": [f"plugin registry unavailable: {type(exc).__name__}: {exc}"]}


def stage_capability_resolution(data_dir: Path) -> dict[str, Any]:
    """Per-stage deterministic resolution record for the run receipt and evidence file.

    The record is ls5-capability-resolution-v1 (P1) plus the discovery decision: the ordered
    fallback chain, considered/skipped candidates with reasons, and the selected plugin and
    version. It is produced before any stage runs, so a failed run still shows what the core
    intended; the per-stage execution record later adds the fallback actually used.
    """
    stages: dict[str, Any] = {}
    for stage in capability_catalog.STAGE_CAPABILITIES:
        stages[stage] = capability_catalog.capability_resolution_record(
            _stage_discovery(data_dir, stage))
    return {"schema": capability_catalog.RESOLUTION_SCHEMA,
            "discovery_schema": capability_catalog.DISCOVERY_SCHEMA,
            "at": _now(), "stages": stages}


def plugin_evidence(data_dir: Path) -> dict[str, Any]:
    """Describe the installed plugins this run must use, with file SHAs and resolution evidence.

    Every required row carries the deterministic discovery decision (ordered fallback chain,
    considered candidates with skip reasons, selected plugin and version) so the receipt
    records *why* a plugin was chosen, not only which one ran. A row is ok when at least one
    eligible candidate exists; matches_expected records whether that candidate is still the
    P0 identity plugin, and a compatible alternative keeps the stage runnable instead of
    failing closed (the run records that identity deviation).
    """
    versions = plugin_registry.installed_versions(data_dir)
    evidence: dict[str, Any] = {"installed_versions": versions, "required": {},
                                 "resolver_schema": capability_catalog.RESOLUTION_SCHEMA,
                                 "discovery_schema": capability_catalog.DISCOVERY_SCHEMA}
    for capability, expected_id in REQUIRED_PLUGINS:
        row: dict[str, Any] = {"capability": capability, "plugin": expected_id,
                                "expected_plugin": expected_id}
        stage = _stage_for_capability(capability)
        try:
            resolution = (capability_catalog.resolve_stage(data_dir, stage, expected_plugin=expected_id)
                          if stage is not None else
                          capability_catalog.resolve_capability(data_dir, capability))
        except (plugin_registry.PluginError, OSError) as exc:
            row.update({"ok": False, "error": f"resolver: {type(exc).__name__}: {exc}"})
            evidence["required"][expected_id] = row
            continue
        resolved = resolution.get("resolved")
        row["stage"] = stage
        row["resolver"] = {
            "schema": resolution.get("schema"),
            "stage": stage,
            "capability": resolution.get("capability"),
            "expected_plugin": expected_id,
            "matches_expected": resolution.get("matches_expected"),
            "resolved": resolved,
            "considered": resolution.get("considered") or [],
            "skipped": resolution.get("skipped") or [],
            "retired": resolution.get("retired") or [],
            "reasons": resolution.get("reasons") or [],
        }
        if stage is not None:
            discovery = _stage_discovery(data_dir, stage)
        else:
            discovery = capability_catalog.discover(
                data_dir, capability_ids=[capability], include_alternatives=False)
        row["discovery"] = {
            "schema": discovery.get("schema"),
            "stage": stage,
            "requested": discovery.get("requested") or [],
            "expected_plugin": expected_id,
            "matches_expected": discovery.get("matches_expected"),
            "selected": discovery.get("selected"),
            "fallback_chain": discovery.get("fallback_chain") or [],
            "considered": discovery.get("considered") or [],
            "skipped": discovery.get("skipped") or [],
            "retired": discovery.get("retired") or [],
            "alternatives": discovery.get("alternatives") or {},
            "reasons": discovery.get("reasons") or [],
        }
        row["capability_resolution"] = capability_catalog.capability_resolution_record(discovery)
        selected = discovery.get("selected")
        if not isinstance(selected, dict):
            selected = resolved if isinstance(resolved, dict) else None
        if not isinstance(selected, dict):
            row.update({"ok": False, "error": "no eligible plugin offers the capability",
                        "resolver_reasons": resolution.get("reasons") or [],
                        "discovery_reasons": discovery.get("reasons") or []})
            evidence["required"][expected_id] = row
            continue
        selected_id = str(selected.get("plugin"))
        row["selected"] = selected_id
        row["matches_expected"] = selected_id == expected_id
        try:
            manifest = plugin_registry.installed_manifest(data_dir, selected_id)
        except (plugin_registry.PluginError, OSError) as exc:
            row.update({"ok": False, "error": f"manifest: {exc}"})
            evidence["required"][expected_id] = row
            continue
        # Resource contract (G13): the required stage's selected plugin must carry a
        # declared contract or be a measured local engine. A plugin with neither is not
        # started in a formal run; the concrete gap is recorded instead of guessing a
        # memory footprint. Plugins run from the isolated host are additionally checked
        # against live free VRAM by plugin_registry.run before the adapter starts.
        contract = plugin_resources.requirement(selected_id, manifest)
        row["resources"] = contract
        if contract["source"] == "missing":
            row.update({
                "ok": False,
                "error": ("RESOURCE_DECLARATION_MISSING: plugin declares no "
                          "requires.vram_gib/resources.max_mem_mb and has no measured "
                          "default; add a resource contract or install a measured engine"),
            })
            evidence["required"][expected_id] = row
            continue
        version = str(selected.get("version") or "")
        version_dir = plugin_registry.plugins_root(data_dir) / selected_id / "versions" / version
        entry = manifest.get("entry")
        declared = {capability_catalog.canonical_id(str(item))
                    for item in manifest.get("capabilities") or []}
        ok = (manifest.get("kind") == "capability-adapter"
              and str(selected.get("capability") or capability) in declared
              and isinstance(entry, str) and bool(entry.strip()) and version_dir.is_dir())
        compat: dict[str, Any] = {"ok": False, "reason": "manifest rejected"}
        if ok:
            try:
                compat = plugin_registry.check_compatibility(manifest, installed=versions)
            except Exception as exc:  # a registry validation failure is unavailability
                compat = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
            entry_file = version_dir / str(entry)
            ok = bool(compat.get("ok")) and entry_file.is_file()
        row.update({
            "ok": ok,
            "version": version,
            "entry": entry,
            "manifest_sha256": (_sha256_file(version_dir / "manifest.json")
                                if (version_dir / "manifest.json").is_file() else None),
            "entry_sha256": (_sha256_file(version_dir / str(entry))
                             if isinstance(entry, str) and (version_dir / entry).is_file()
                             else None),
            "files": _plugin_version_files(version_dir) if version_dir.is_dir() else {},
            "compatibility": compat,
            "formal_stage_capability": (
                discovery.get("selected", {}).get("capability")
                if stage in auto_producer.PLUGIN_STAGE_CAPABILITIES else None),
        })
        evidence["required"][expected_id] = row
    evidence["ok"] = all(row.get("ok") for row in evidence["required"].values())
    evidence["unavailable"] = sorted(plugin for plugin, row in evidence["required"].items()
                                     if not row.get("ok"))
    evidence["identity"] = {
        expected: bool(evidence["required"][expected].get("matches_expected"))
        for expected in evidence["required"]}
    return evidence


def require_plugins(data_dir: Path) -> dict[str, Any]:
    """Fail closed before a job exists when a required stage has no compatible plugin.

    The P0 expected plugin identity is evidence, not a hard gate: a user lock, configured
    priority or a compatible alternative may legitimately select a different plugin, and the
    stage record and receipt carry that identity deviation. What stays fail-closed is the
    absence of any eligible candidate for a required stage.
    """
    evidence = plugin_evidence(data_dir)
    if not evidence["ok"]:
        reasons = []
        for expected in evidence["unavailable"]:
            row = evidence["required"].get(expected) or {}
            selected = row.get("selected")
            label = (f"{expected} (selected {selected})" if selected else expected)
            reasons.append(f"{label}: {row.get('error') or 'unavailable'}")
        raise NewWorkError(
            "PLUGIN_UNAVAILABLE",
            "required installed plugin unavailable: " + "; ".join(reasons),
            details={"plugins": evidence},
        )
    missing_stages = [stage for stage, (_capability, expected) in STAGE_PLUGINS.items()
                      if not isinstance((evidence["required"].get(expected) or {}).get("selected"),
                                        str)]
    if missing_stages:
        raise NewWorkError(
            "PLUGIN_UNAVAILABLE",
            "required stage(s) have no compatible installed plugin: "
            + ", ".join(missing_stages),
            details={"plugins": evidence},
        )
    return evidence


def bootstrap_plugins(run_dir: Path, source_root: Path = DEFAULT_PLUGINS_FROM) -> dict[str, Any]:
    """Copy an installed plugin registry into the run data dir, read-only at source.

    The formal runner selects plugins from <data>/plugins; the formal data dir must not
    be written, so the same registry state and version directories are copied byte for
    byte into the run dir. Nothing under source_root is modified.
    """
    scope = RunScope(run_dir)
    source = Path(source_root).resolve()
    state = source / "state.json"
    if not state.is_file():
        raise NewWorkError("PLUGIN_SOURCE_MISSING",
                           f"plugin registry state not found: {state}")
    target = scope.path("plugins")
    if target.exists():
        if (target / "state.json").is_file() and (
                _sha256_file(target / "state.json") == _sha256_file(state)):
            return {"source": "already-bootstrapped", "source_root": str(source),
                    "state_sha256": _sha256_file(state)}
        raise NewWorkError("PLUGIN_TARGET_CONFLICT",
                           f"run dir already has a different plugin registry: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    shutil.copytree(source, temporary,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    os.replace(temporary, target)
    copied_state = target / "state.json"
    if _sha256_file(copied_state) != _sha256_file(state):
        raise NewWorkError("PLUGIN_COPY_MISMATCH", "plugin registry copy is not byte-identical")
    revision = json.loads(copied_state.read_text(encoding="utf-8")).get("revision")
    evidence = {
        "schema": BOOTSTRAP_SCHEMA,
        "at": _now(),
        "source": "copied-read-only",
        "source_root": str(source),
        "source_state_sha256": _sha256_file(state),
        "copied_state_sha256": _sha256_file(copied_state),
        "state_revision": revision,
        "files": sum(1 for path in target.rglob("*") if path.is_file()),
    }
    scope.write_json("plugins-bootstrap.json", evidence)
    return evidence


# ---------------------------------------------------------------------------
# Formal stage executors
# ---------------------------------------------------------------------------

class StageRecorder:
    """Ordered, runner-side evidence of which formal executor ran each stage."""

    def __init__(self, scope: RunScope, *, relative: str = "evidence/stages.json") -> None:
        self.scope = scope
        self.relative = relative
        self.stages: list[dict[str, Any]] = []

    def record(self, stage: str, payload: dict[str, Any]) -> None:
        self.stages.append({"stage": stage, "at": _now(), **payload})
        self.flush()

    def flush(self) -> None:
        self.scope.write_json(self.relative,
                              {"schema": STAGES_SCHEMA, "stages": self.stages})


def _fallback_forbidden(stage: str, detail: str):
    # Stage callers pass (job, data_dir); capability dispatch calls its fallback with no
    # arguments. Both must reach the same explicit refusal: a plugin reply rejected by the
    # manifest output contract falls back here, and a signature error would mask that as a
    # generic timeout instead of the real reason.
    def core(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise auto_producer.AutoStageError(
            "COMFY_SUBMIT_REJECTED",
            f"{stage} must run through its installed plugin; core/ComfyUI fallback is "
            f"disabled in new-work production ({detail})",
        )
    return core


def plugin_stage_executor(stage: str, recorder: StageRecorder, *,
                          only_shots: list[int] | None = None):
    """Formal _plugin_capable stage with a compatible installed plugin as the only vendor.

    The core fallback stays forbidden, but the deterministic discovery chain makes the
    fallback real inside the plugin layer: when the first candidate is missing or disabled
    at dispatch, the next compatible candidate serves the stage and the deviation is
    recorded. A stage that would need the core fails closed, and every recorded candidate
    must be in the chain discovery produced for the stage.

    only_shots narrows one local repair to the affected shot (see auto_producer); the
    normal pipeline calls this without it and the stage request is unchanged.
    """
    capability, expected_plugin = STAGE_PLUGINS[stage]
    inner = auto_producer._plugin_capable(stage, _fallback_forbidden(stage, expected_plugin),
                                          only_shots=only_shots)

    def run(job: dict[str, Any], data_dir: Path) -> dict[str, Any]:
        started = time.monotonic()
        discovery = _stage_discovery(data_dir, stage)
        result = inner(job, data_dir)
        stage_plugin = result.get("stage_plugin") if isinstance(result, dict) else None
        if not isinstance(stage_plugin, dict) or stage_plugin.get("fallback"):
            raise auto_producer.AutoStageError(
                "COMFY_SUBMIT_REJECTED",
                f"{stage} did not complete through a compatible installed plugin: "
                f"{stage_plugin!r}")
        plugin_id = stage_plugin.get("plugin")
        chain = [row for row in discovery.get("fallback_chain") or []
                 if isinstance(row, dict) and row.get("plugin")]
        chain_plugins = {str(row.get("plugin")) for row in chain}
        if chain_plugins and plugin_id not in chain_plugins:
            raise auto_producer.AutoStageError(
                "COMFY_SUBMIT_REJECTED",
                f"{stage} ran plugin {plugin_id!r}, which is not in the deterministic "
                f"discovery chain {sorted(chain_plugins)}")
        stage_discovery = stage_plugin.get("discovery")
        if not isinstance(stage_discovery, dict):
            stage_discovery = discovery
        fallback_used = stage_plugin.get("fallback_used")
        if fallback_used is None and isinstance(stage_discovery, dict):
            fallback_used = stage_discovery.get("fallback_used")
        capability_resolution = stage_plugin.get("capability_resolution")
        if not isinstance(capability_resolution, dict):
            capability_resolution = capability_catalog.capability_resolution_record(
                stage_discovery, fallback_used=fallback_used)
        artifacts = {key: result[key] for key in
                     ("clips", "keyframes", "reused_clips", "reused_keyframes") if key in result}
        recorder.record(stage, {
            "executor": "production.auto_producer._plugin_capable",
            "capability": stage_plugin.get("capability"),
            "plugin": plugin_id,
            "expected_plugin": expected_plugin,
            "matches_expected": plugin_id == expected_plugin,
            "plugin_version": plugin_registry.installed_versions(data_dir).get(plugin_id),
            "creative_sha256": stage_plugin.get("creative_sha256"),
            "creative_reply": stage_plugin.get("creative_reply"),
            "resolver": stage_plugin.get("resolver"),
            "discovery": stage_discovery,
            "capability_resolution": capability_resolution,
            "fallback_used": fallback_used,
            "invocations": 1,
            "out_dir": stage_plugin.get("out_dir"),
            "artifacts": artifacts,
            "elapsed_s": round(time.monotonic() - started, 3),
        })
        return result

    return run


def _speech_extent_ms(wav: Path) -> dict[str, int]:
    """Measure the spoken extent of one TTS line (trailing silence is padding).

    The implementation lives in production.output_sanity so the output-sanity gate
    measures exactly the same samples as the timeline's dialogue window.
    """
    return output_sanity.measure_speech_extent(wav)


def _plan_shot_ms(workspace: Path) -> dict[int, int]:
    """Per-shot director-plan durations (ms) for the dialogue-window budget check."""
    return output_sanity.load_plan_ms_by_shot(workspace / "inputs" / "director_plan.json")


def dialogue_seed(story_spec_sha256: str, index: int, text: str) -> int:
    """Stable per-line TTS seed: sha256(story sha + NUL + index + NUL + text) mod 2**31."""
    material = f"{story_spec_sha256}\x00{index}\x00{text}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(material).digest(), "big") % VOICE_SEED_MODULUS


def voice_seed_supported(data_dir: Path, plugin_id: str) -> bool:
    """True when the installed manifest declares the optional seed setting (1.1.0+)."""
    try:
        manifest = plugin_registry.installed_manifest(data_dir, plugin_id)
    except (plugin_registry.PluginError, OSError):
        return False
    properties = (((manifest.get("settings") or {}).get("schema") or {})
                  .get("properties") or {})
    return "seed" in properties


def voice_audio_prep_executor(recorder: StageRecorder, *, device: str = "cuda",
                              timesteps: int = 10):
    """AUDIO_PREP: per-line TTS through the plugin host, then the formal core retiming.

    Each request carries the stable per-line seed and the seed is verified against the
    plugin reply when the installed plugin declares seed support; the same takes are
    recorded in the stage artifact and the acceptance receipt.
    """
    capability, plugin_id = VOICE_CAPABILITY, VOICE_PLUGIN

    def run(job: dict[str, Any], data_dir: Path) -> dict[str, Any]:
        started = time.monotonic()
        workspace = Path(job["workspace_dir"])
        if (workspace / "inputs" / "timeline.json").is_file():
            result = auto_producer._default_audio_prep(job, data_dir)
            recorder.record("AUDIO_PREP", {
                "executor": "production.auto_producer._default_audio_prep",
                "voice_plugin": None, "reused_timeline": True})
            return result
        spec_path = workspace / "inputs" / "story_spec.json"
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        # Same story spec -> same per-line seed -> same TTS request. The seed is stable
        # across takes: the staged story spec sha256 is a function of the story data only.
        story_spec_sha256 = _sha256_file(spec_path)
        # Deterministic selection before any line runs: the P0 expected plugin stays the
        # first candidate, and a compatible alternative may serve the line if the selected
        # one is missing/disabled at dispatch (recorded, never silent).
        discovery = _stage_discovery(data_dir, "AUDIO_PREP")
        selected = discovery.get("selected") if isinstance(discovery.get("selected"), dict) else None
        selected_plugin = str((selected or {}).get("plugin") or plugin_id)
        dispatch_capability = str((selected or {}).get("capability") or capability)
        fallback_chain = [row for row in discovery.get("fallback_chain") or []
                          if isinstance(row, dict) and row.get("plugin")]
        seed_supported = voice_seed_supported(data_dir, selected_plugin)
        used_plugins: list[str] = []
        fallback_used: list[dict[str, Any]] = []
        lines: list[dict[str, Any]] = []
        line_texts: dict[int, str] = {}
        # Per-invocation dispatch evidence for the effect ledger (P3): the declared
        # production calls are one dispatch per dialogue line. This is evidence only; the
        # ledger decides the effect state.
        dispatch_loaded = False
        dispatch_elapsed_s = 0.0
        dispatch_settings_sha256: str | None = None
        for index, cue in enumerate(spec.get("dialogue") or []):
            text = str(cue.get("text") or "").strip()
            if not text:
                continue
            out_wav = workspace / "inputs" / "dialogue" / f"line-{index:04d}.wav"
            out_wav.parent.mkdir(parents=True, exist_ok=True)
            seed = dialogue_seed(story_spec_sha256, index, text)
            line_texts[index] = text
            request = {"text": text, "out_wav": str(out_wav), "device": device,
                       "timesteps": int(timesteps), "seed": seed,
                       "line_id": f"line-{index:04d}"}
            outcome = plugin_dispatch.dispatch(
                data_dir, dispatch_capability, request,
                _fallback_forbidden("AUDIO_PREP", f"{selected_plugin} TTS unavailable"),
                candidates=fallback_chain or None)
            reply = outcome.get("result") if isinstance(outcome.get("result"), dict) else {}
            if outcome.get("via") != "plugin":
                raise auto_producer.AutoStageError(
                    "COMFY_SUBMIT_REJECTED",
                    f"AUDIO_PREP TTS fell back to the core: "
                    f"{outcome.get('fallback_reason')!r}")
            actual_plugin = str(outcome.get("plugin") or selected_plugin)
            dispatch_loaded = dispatch_loaded or outcome.get("loaded") is True
            try:
                dispatch_elapsed_s += float(outcome.get("elapsed_s") or 0.0)
            except (TypeError, ValueError):
                pass
            if isinstance(outcome.get("settings_sha256"), str):
                dispatch_settings_sha256 = outcome["settings_sha256"]
            if actual_plugin not in used_plugins:
                used_plugins.append(actual_plugin)
            for change in outcome.get("fallback_used") or []:
                if change not in fallback_used:
                    fallback_used.append(change)
            if actual_plugin != selected_plugin:
                # A different compatible candidate served this line; its own declared seed
                # support (not the selected plugin's) governs the seed contract below.
                seed_supported = voice_seed_supported(data_dir, actual_plugin)
            if reply.get("ok") is not True:
                raise auto_producer.AutoStageError(
                    "COMFY_SUBMIT_REJECTED",
                    f"AUDIO_PREP TTS rejected line {index}: {reply.get('error') or reply}")
            if not out_wav.is_file() or out_wav.stat().st_size <= 44:
                raise auto_producer.AutoStageError(
                    "COMFY_SUBMIT_REJECTED",
                    f"AUDIO_PREP TTS produced no usable wav for line {index}")
            sha = _sha256_file(out_wav)
            if isinstance(reply.get("sha256"), str) and reply["sha256"] != sha:
                raise auto_producer.AutoStageError(
                    "COMFY_SUBMIT_REJECTED",
                    f"AUDIO_PREP TTS wav sha256 mismatch for line {index}")
            reply_seed = reply.get("seed")
            seed_applied = (isinstance(reply_seed, int) and not isinstance(reply_seed, bool)
                            and reply_seed == seed)
            if reply_seed is not None and reply_seed != seed:
                raise auto_producer.AutoStageError(
                    "COMFY_SUBMIT_REJECTED",
                    f"AUDIO_PREP TTS applied seed {reply_seed!r}, expected {seed} "
                    f"for line {index}")
            if seed_supported and not seed_applied:
                raise auto_producer.AutoStageError(
                    "COMFY_SUBMIT_REJECTED",
                    f"AUDIO_PREP TTS ignored the stable seed for line {index}: "
                    f"{plugin_id} declares settings.seed but the reply carried none")
            lines.append({
                "index": index, "shot": cue.get("shot"), "speaker": cue.get("speaker"),
                "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "wav": str(out_wav), "wav_sha256": sha, "wav_bytes": out_wav.stat().st_size,
                "rate": reply.get("rate"), "samples": reply.get("samples"),
                "sample_rate": reply.get("sample_rate"),
                "sample_rate_source": reply.get("sample_rate_source"),
                "seed": seed, "seed_source": reply.get("seed_source"),
                "seed_applied": seed_applied,
                "generate_s": reply.get("generate_s"), "load_s": reply.get("load_s"),
                "elapsed_s": reply.get("elapsed_s"),
            })
        window_lines: list[dict[str, Any]] = []
        shot_windows: dict[int, dict[str, int]] = {}
        for line in lines:
            measured = _speech_extent_ms(Path(line["wav"]))
            raw_ms = int(measured.get("raw_ms") or 0)
            speech_ms = int(measured.get("speech_ms") or raw_ms)
            line["raw_ms"] = raw_ms
            line["speech_ms"] = speech_ms
            line["tail_trim_ms"] = max(0, raw_ms - speech_ms)
            window_lines.append({"index": line["index"], "raw_ms": raw_ms,
                                 "speech_ms": speech_ms})
            shot = int(line.get("shot") or 1)
            bucket = shot_windows.setdefault(shot, {"raw_ms": 0, "speech_ms": 0})
            bucket["raw_ms"] += raw_ms
            bucket["speech_ms"] += speech_ms
        dialogue_window = {
            "schema": DIALOGUE_WINDOW_SCHEMA,
            "fps": 24,
            "margin_ms": TTS_LEAD_GAP_MS,
            "threshold_dbfs": -45.0,
            "pad_ms": SPEECH_EDGE_PAD_MS,
            "lines": window_lines,
            "shots": {str(shot): values
                      for shot, values in sorted(shot_windows.items())},
        }
        workspace_relative = Path(job["workspace_dir"]).resolve().relative_to(
            recorder.scope.root)
        recorder.scope.write_json(
            (workspace_relative / "inputs" / "dialogue_window.json").as_posix(),
            dialogue_window)
        # Output-sanity gate: deterministic WAV/reply/text/plan cross-checks run before
        # any timeline or assembly exists, plus the installed local ASR recognition
        # check when available. Hard findings fail closed here (no timeline, no master);
        # soft deviations are recorded as advisories. A missing ASR plugin is "skipped",
        # not a pass and not a failure.
        asr_transcriber, asr_skip_reason = output_sanity.resolve_transcriber(
            data_dir, enabled=output_sanity.asr_gate_enabled())
        primary_plugin = used_plugins[0] if used_plugins else selected_plugin
        try:
            voice_manifest = plugin_registry.installed_manifest(data_dir, primary_plugin)
        except (plugin_registry.PluginError, OSError):
            voice_manifest = None
        sanity = output_sanity.evaluate_voice_prep(
            lines=[{
                "index": line["index"], "shot": line["shot"], "wav": line["wav"],
                "text": line_texts.get(line["index"], ""),
                "reply": {
                    "ok": True,
                    "wav": line.get("wav"),
                    "sample_rate": line.get("sample_rate"),
                    "rate": line.get("rate"),
                    "samples": line.get("samples"),
                    "sha256": line.get("wav_sha256"),
                },
            } for line in lines],
            plan_ms_by_shot=_plan_shot_ms(workspace),
            voice_manifest=voice_manifest,
            transcriber=asr_transcriber,
            language=output_sanity.ASR_LANGUAGE,
            ms_per_char=output_sanity.DEFAULT_SPEECH_MS_PER_CHAR,
            asr_skip_reason=asr_skip_reason,
        )
        recognized = {row["index"]: row
                      for row in sanity["recognition"].get("per_line") or []}
        for line in lines:
            score = recognized.get(line["index"])
            if score is not None:
                line["recognition"] = {"similarity": score["similarity"],
                                       "transcript": score["transcript"]}
        recorder.scope.write_json("evidence/voice-sanity.json", sanity)
        # Optional plugin invoked by this stage: the local ASR recognition gate. It is an
        # installed plugin with a real dispatch call, so the effect ledger lists it, but its
        # recognition measurement has no output counterfactual and is never called effective.
        optional_plugins: list[dict[str, Any]] = []
        recognition = sanity.get("recognition") or {}
        if recognition.get("status") not in (None, "skipped"):
            try:
                asr_plugin = plugin_registry.select_plugin(data_dir,
                                                           output_sanity.ASR_CAPABILITY)
            except (plugin_registry.PluginError, OSError):
                asr_plugin = None
            if asr_plugin is not None:
                optional_plugins.append({
                    "capability": output_sanity.ASR_CAPABILITY,
                    "plugin": asr_plugin.get("id"),
                    "version": asr_plugin.get("version"),
                    "invocations": len(lines),
                    "role": "output-sanity recognition check (gate input, advisory/fail)",
                })
        if not sanity["ok"]:
            raise auto_producer.AutoStageError(
                output_sanity.failure_reason(sanity),
                output_sanity.failure_message(
                    sanity, evidence="evidence/voice-sanity.json"))
        result = auto_producer._default_audio_prep(job, data_dir)
        result["voice_tts"] = {
            "schema": "ls5-new-work-voice-tts/1",
            "capability": dispatch_capability,
            "plugin": primary_plugin,
            "expected_plugin": plugin_id,
            "plugins_used": used_plugins,
            "fallback_used": fallback_used or None,
            "capability_resolution": capability_catalog.capability_resolution_record(
                discovery, fallback_used=fallback_used or None),
            "plugin_version": plugin_registry.installed_versions(data_dir).get(primary_plugin),
            "device": device,
            "timesteps": int(timesteps),
            "seed_algorithm": VOICE_SEED_ALGORITHM,
            "story_spec_sha256": story_spec_sha256,
            "seed_supported": seed_supported,
            "seeds_applied": sum(1 for line in lines if line.get("seed_applied")),
            "recognition": output_sanity.recognition_summary(sanity),
            "invocations": len(lines),
            "dispatch_evidence": {
                "loaded": dispatch_loaded,
                "elapsed_s": round(dispatch_elapsed_s, 3),
                "settings_sha256": dispatch_settings_sha256,
                "fallback_used": fallback_used or None,
            },
            "optional_plugins": optional_plugins,
            "lines": lines,
            "window": {
                "schema": DIALOGUE_WINDOW_SCHEMA,
                "margin_ms": TTS_LEAD_GAP_MS,
                "threshold_dbfs": -45.0,
                "pad_ms": SPEECH_EDGE_PAD_MS,
                "raw_ms": sum(line["raw_ms"] for line in lines),
                "speech_ms": sum(line["speech_ms"] for line in lines),
                "shots": dialogue_window["shots"],
            },
        }
        result["voice_sanity"] = sanity
        recorder.record("AUDIO_PREP", {
            "executor": "production.auto_producer._default_audio_prep",
            "voice_plugin": primary_plugin,
            "voice_plugin_expected": plugin_id,
            "voice_plugin_version": plugin_registry.installed_versions(data_dir).get(primary_plugin),
            "capability_resolution": capability_catalog.capability_resolution_record(
                discovery, fallback_used=fallback_used or None),
            "fallback_used": fallback_used or None,
            "voice_timesteps": int(timesteps),
            "voice_seed_algorithm": VOICE_SEED_ALGORITHM,
            "voice_seed_supported": seed_supported,
            "voice_seeds": [line.get("seed") for line in lines],
            "voice_seeds_applied": sum(1 for line in lines if line.get("seed_applied")),
            "lines": len(lines),
            "invocations": len(lines),
            "dispatch_evidence": {
                "loaded": dispatch_loaded,
                "elapsed_s": round(dispatch_elapsed_s, 3),
                "settings_sha256": dispatch_settings_sha256,
                "fallback_used": fallback_used or None,
            },
            "optional_plugins": optional_plugins,
            "voice_sanity": {
                "ok": sanity["ok"],
                "status": sanity["status"],
                "hard_failures": sanity["hard_failures"],
                "advisories": sanity["advisories"],
                "recognition": output_sanity.recognition_summary(sanity),
            },
            "timeline_total_frames": result.get("total_frames"),
            "elapsed_s": round(time.monotonic() - started, 3),
        })
        return result

    return run


# ---------------------------------------------------------------------------
# Engine evidence (informational; a missing engine is reported by its stage)
# ---------------------------------------------------------------------------

def _first_line(command: list[str]) -> str | None:
    try:
        proc = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (proc.stdout or proc.stderr or "").strip()
    return text.splitlines()[0].strip()[:200] if text else None


def engine_evidence() -> dict[str, Any]:
    blender_candidates = [os.environ.get("LS5_BLENDER", ""),
                          r"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe"]
    blender = next((Path(value) for value in blender_candidates
                    if value and Path(value).is_file()), None)
    ffmpeg = Path(auto_producer.FFMPEG_DEFAULT)
    ffprobe = ffmpeg.with_name("ffprobe.exe")
    return {
        "blender": {"path": str(blender) if blender else None,
                    "version": _first_line([str(blender), "--version"]) if blender else None},
        "ffmpeg": {"path": str(ffmpeg), "exists": ffmpeg.is_file(),
                   "version": _first_line([str(ffmpeg), "-version"]) if ffmpeg.is_file() else None},
        "ffprobe": {"path": str(ffprobe), "exists": ffprobe.is_file()},
        "vox_runtime": {"python": r"%LS5_ROOT%\.tools\vox-native-tts\Scripts\python.exe",
                        "model": r"%MODEL_ROOT%\VoxCPM2"},
    }


def _git_evidence() -> dict[str, Any]:
    def git(*args: str) -> str | None:
        try:
            proc = subprocess.run(["git", "-C", str(REPO_ROOT), *args], capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
        return proc.stdout.strip() if proc.returncode == 0 else None
    return {"head": git("rev-parse", "HEAD"), "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": bool(git("status", "--porcelain")), "worktree": str(REPO_ROOT)}


# ---------------------------------------------------------------------------
# Formal pipeline
# ---------------------------------------------------------------------------

def _checkpoint_job_db(data_dir: Path) -> None:
    """Flush the job DB WAL into the main file before the run reports completion.

    production.auto_producer keeps the durable row in SQLite WAL mode; the main file is
    only brought up to date at checkpoints, so an external read-only inspection that
    copies auto_production.sqlite3 without its -wal sidecar can lag at the last checkpoint
    (observed as status=RUNNING/stage=AUDIO_PREP on an already completed take). This is a
    read of formal state only: one TRUNCATE checkpoint after run_job returns.
    """
    try:
        with sqlite3.connect(Path(data_dir) / "auto_production.sqlite3", timeout=5.0) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        pass


def _formal_core_evidence(workspace: Path, job: dict[str, Any]) -> list[dict[str, Any]]:
    """Evidence for the stages that ran as formal core functions (no plugin stage)."""
    receipt_path = workspace / "delivery" / "delivery-receipt.json"
    if not receipt_path.is_file():
        return []
    verdict = (job.get("artifacts") or {}).get("delivery_verdict") or {}
    music_mix = (job.get("artifacts") or {}).get("music_mix")
    assemble_executor = (
        "production.auto_producer.assemble_music_bed + production.series_music "
        "(ffmpeg filter_complex, voice-keyed sidechain ducking)"
        if music_mix else
        "production.auto_producer._default_assemble (ffmpeg core)")
    return [
        {"stage": "ASSEMBLE",
         "executor": assemble_executor,
         "delivery_receipt": str(receipt_path),
         "delivery_receipt_sha256": _sha256_file(receipt_path)},
        {"stage": "QC",
         "executor": "production.auto_producer._default_qc (ffprobe + full decode)",
         "receipt_schema": review_video_qc.DELIVERY_RECEIPT_SCHEMA,
         "verdict_schema": verdict.get("schema"),
         "verdict_ok": verdict.get("ok")},
    ]


def _master_evidence(workspace: Path, job: dict[str, Any]) -> dict[str, Any]:
    timeline = json.loads((workspace / "inputs" / "timeline.json").read_text(encoding="utf-8"))
    frames = int(timeline["total_frames"])
    master = Path(job.get("output_mp4") or workspace / "delivery" / f"{job['job_id']}.mp4")
    review_video_qc.BIN = Path(auto_producer.FFMPEG_DEFAULT).parent
    evidence = review_video_qc.delivery_evidence(master, frames=frames, fps=24)
    verdict = review_video_qc.verify_delivery(
        master, frames=frames, fps=24, expect_color=assemble_comfy.delivery_color_enabled(),
        evidence=evidence)
    probe = evidence.get("probe") or {}
    video = review_video_qc.stream_of(probe, "video") or {}
    audio = review_video_qc.stream_of(probe, "audio") or {}
    return {
        "path": str(master),
        "sha256": evidence["sha256"],
        "bytes": evidence["bytes"],
        "frames": frames,
        "fps": 24,
        "duration_s": evidence.get("duration"),
        "ffprobe": {
            "format": (probe.get("format") or {}).get("format_name"),
            "video": {"codec": video.get("codec_name"), "width": video.get("width"),
                      "height": video.get("height"), "pix_fmt": video.get("pix_fmt"),
                      "color_primaries": video.get("color_primaries"),
                      "color_transfer": video.get("color_transfer"),
                      "color_space": video.get("color_space")},
            "audio": {"codec": audio.get("codec_name"), "sample_rate": audio.get("sample_rate"),
                      "channels": audio.get("channels")},
        },
        "decode": {"ok": True, "frames_decoded": frames,
                   "audio_samples": evidence.get("samples"),
                   "black_intervals_ms": evidence.get("black"),
                   "quiet_intervals_ms": evidence.get("quiet"),
                   "suspected_freeze_intervals_ms": evidence.get("freeze")},
        "delivery_verdict": verdict,
    }



# ---------------------------------------------------------------------------
# Anti-slop 81-110 film-quality audit + creative-card A/B (new-work acceptance)
# ---------------------------------------------------------------------------
# The 30 items are integrated here as the new-work master-quality acceptance layer:
# deterministic measurements where they exist, honest "judgment_required" /
# "blocked_by_assets" / "not_applicable" otherwise. No scoring engine, no second
# pipeline: everything runs inside the same runner and is written into receipt.json.

ANTI_SLOP_SCHEMA = "ls5-anti-slop-110/1"
QUALITY_SCHEMA = "ls5-new-work-quality/1"
CREATIVE_AB_SCHEMA = "ls5-creative-ab/1"
FOUR_TRACK_SCHEMA = "ls5-four-track/1"
FRAME_SAMPLE_PIXELS = 64
# AUDIO_PREP rhythm contract from production.auto_producer._default_audio_prep:
# 250 ms lead-in, 250 ms between cues inside a shot, 250 ms tail margin.
TTS_LEAD_GAP_MS = 250


def _ffmpeg() -> str:
    return str(Path(auto_producer.FFMPEG_DEFAULT))


def _ffprobe() -> str:
    return str(Path(auto_producer.FFMPEG_DEFAULT).with_name("ffprobe.exe"))


def _media_duration(path: Path) -> float | None:
    try:
        proc = subprocess.run(
            [_ffprobe(), "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        return round(float(proc.stdout.strip()), 3) if proc.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _frame_rgb(path: Path, at_s: float) -> list[float] | None:
    """Mean RGB of one downscaled frame, deterministic enough for A/B comparison."""
    pixels = FRAME_SAMPLE_PIXELS * FRAME_SAMPLE_PIXELS
    try:
        proc = subprocess.run(
            [_ffmpeg(), "-v", "error", "-ss", f"{max(0.0, at_s):.3f}", "-i", str(path),
             "-frames:v", "1", "-vf", f"scale={FRAME_SAMPLE_PIXELS}:{FRAME_SAMPLE_PIXELS}:flags=bilinear",
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    data = proc.stdout or b""
    if proc.returncode != 0 or len(data) < pixels * 3:
        return None
    return [round(sum(data[channel::3][:pixels]) / pixels, 2) for channel in range(3)]


def _clip_metrics(reply: dict[str, Any], root: Path) -> list[dict[str, Any]]:
    rows = reply.get("clips") if isinstance(reply.get("clips"), list) else reply.get("encoded")
    metrics: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        value = row.get("mp4") or row.get("path")
        target = Path(str(value)) if value else None
        if target is None or not target.is_file():
            continue
        try:
            target.resolve().relative_to(root.resolve())
        except ValueError:
            continue
        duration = _media_duration(target)
        metrics.append({
            "shot": row.get("shot"),
            "mp4": str(target),
            "bytes": target.stat().st_size,
            "sha256": _sha256_file(target),
            "frames": row.get("frames"),
            "duration_s": duration,
            "rgb_mid": _frame_rgb(target, (duration or 0.0) * 0.5),
        })
    return metrics


def _creative_ab_request(job: dict[str, Any], run_dir: Path, stage: str,
                         root: Path, *, with_creative: bool) -> dict[str, Any]:
    ab_workspace = root / "ws"
    inputs = ab_workspace / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(job["workspace_dir"]) / "inputs" / "timeline.json",
                 inputs / "timeline.json")
    plan = Path(job["workspace_dir"]) / "inputs" / "director_plan.json"
    if with_creative and plan.is_file():
        shutil.copy2(plan, inputs / "director_plan.json")
    ab_job = {
        "job_id": f"creative-ab-{stage.lower()}-{'with' if with_creative else 'without'}",
        "title": job.get("title"),
        "workspace_dir": str(ab_workspace),
        "stage": stage,
    }
    return auto_producer._plugin_stage_request(ab_job, run_dir, stage)


def creative_card_ab(run_dir: Path, job: dict[str, Any], data_dir: Path,
                     stage: str) -> dict[str, Any]:
    """Controlled A/B: same timeline, director card present vs absent.

    Proves whether a stored creative card actually changes the stage output (rule 03:
    creative cards must really affect generation; ineffective capabilities must be
    visible, not assumed). Runs the same installed plugin through the registry the
    formal stage uses, with the same documented stage request builder.
    """
    capability, plugin_id = STAGE_PLUGINS[stage]
    base = RunScope(run_dir).ensure_dir("evidence", "creative-ab", stage.lower())
    result: dict[str, Any] = {"schema": CREATIVE_AB_SCHEMA, "stage": stage,
                              "capability": capability, "plugin": plugin_id}
    try:
        selected = plugin_registry.select_plugin(data_dir, capability)
        if selected is None or selected["id"] != plugin_id:
            return {**result, "ok": False, "error": "plugin not selected"}
        variants: dict[str, dict[str, Any]] = {}
        for name, flag in (("with_creative", True), ("without_creative", False)):
            variant_root = base / name
            request = _creative_ab_request(job, run_dir, stage, variant_root,
                                           with_creative=flag)
            creative = (request.get("params") or {}).get("creative")
            started = time.monotonic()
            reply = plugin_registry.run(data_dir, plugin_id, request)
            metrics = _clip_metrics(reply, variant_root)
            if reply.get("ok") is not True or not metrics:
                return {**result, "ok": False,
                        "error": f"{name} variant produced no usable clip: "
                                 f"{reply.get('error') or reply.get('failure')}"}
            reply_creative = reply.get("creative")
            variants[name] = {
                "creative_present": bool(creative),
                "creative_sha256": creative_binding.digest(creative) if creative else None,
                "creative_reply": (reply_creative if isinstance(reply_creative, dict)
                                    else None),
                "elapsed_s": round(time.monotonic() - started, 3),
                "clips": metrics,
            }
    except (plugin_registry.PluginError, OSError, ValueError, subprocess.SubprocessError) as exc:
        return {**result, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    with_card = variants["with_creative"]["clips"]
    without_card = variants["without_creative"]["clips"]
    deltas: list[float] = []
    for left, right in zip(with_card, without_card):
        if left.get("rgb_mid") is None or right.get("rgb_mid") is None:
            continue
        deltas.append(round(max(abs(a - b) for a, b in
                                zip(left["rgb_mid"], right["rgb_mid"])), 2))
    shas_differ = ([row["sha256"] for row in with_card]
                   != [row["sha256"] for row in without_card])
    # One shared decision (production.plugin_effects.creative_effect): the receipt verdict
    # and the plugin effect ledger must never disagree about the same A/B record.
    decision = plugin_effects.creative_effect(sha256_differ=shas_differ,
                                              rgb_max_delta=deltas)
    return {
        **result,
        "ok": True,
        "with_creative": variants["with_creative"],
        "without_creative": variants["without_creative"],
        "rgb_max_delta": deltas,
        "sha256_differ": shas_differ,
        "effective": decision["effective"],
        "verdict": decision["verdict"],
    }


ANTI_SLOP_ITEMS: tuple[tuple[int, str, str], ...] = (
    (81, "story", "故事同質化（模板化情節）"),
    (82, "story", "角色缺乏動機"),
    (83, "story", "強行說教"),
    (84, "story", "制式對白"),
    (85, "story", "無因果反轉"),
    (86, "performance", "空洞眼神"),
    (87, "performance", "塑膠感"),
    (88, "performance", "重複晃動"),
    (89, "performance", "制式表情"),
    (90, "performance", "角色狀態重置"),
    (91, "physics", "腳底滑行"),
    (92, "physics", "穿模"),
    (93, "physics", "無意義慢動作"),
    (94, "physics", "物體變形消失"),
    (95, "physics", "重量與慣性異常"),
    (96, "camera", "制式運鏡"),
    (97, "camera", "構圖同質化"),
    (98, "camera", "過度調色"),
    (99, "camera", "光影不一致"),
    (100, "camera", "場景缺乏生活感"),
    (101, "voice", "機械朗讀"),
    (102, "voice", "制式停頓"),
    (103, "voice", "口型錯誤"),
    (104, "voice", "罐頭配樂"),
    (105, "voice", "音效脫節"),
    (106, "edit", "固定鏡長"),
    (107, "edit", "剪輯空間斷裂"),
    (108, "edit", "字幕干擾"),
    (109, "edit", "特效氾濫"),
    (110, "edit", "整體敘事與節奏失敗"),
)


def _anti_slop_items(measure: dict[str, Any], master: dict[str, Any],
                     story: dict[str, Any]) -> list[dict[str, Any]]:
    """One honest line per item 81-110: measured pass/fail, judgment, blocked or N/A."""
    items: list[dict[str, Any]] = []

    def add(number: int, verdict: str, basis: str,
            evidence: dict[str, Any] | None = None) -> None:
        theme, title = next((theme, title) for item, theme, title in ANTI_SLOP_ITEMS
                            if item == number)
        items.append({"id": number, "theme": theme, "title": title,
                      "verdict": verdict, "basis": basis,
                      **({"evidence": evidence} if evidence else {})})

    story_evidence = {"story_spec_sha256": story.get("story_spec_sha256"),
                      "title": story.get("title"),
                      "shots": story.get("shots"),
                      "dialogue_lines": story.get("dialogue_lines"),
                      "creative_source": story.get("kind")}
    for number in (81, 82, 83, 84, 85):
        add(number, "judgment_required",
            "故事/對白品質需多模態或人類依劇本全文判斷；本 runner 只提供劇本、"
            "分鏡與對白證據，不以單一檢查宣稱通過", story_evidence)
    for number in (86, 87, 89):
        add(number, "blocked_by_assets",
            "現裝 npr.illustration 1.2.0 與 blender.npr-scene 0.3.0 只渲染內建 內建樣板 "
            "樣板角色（固定幾何/材質，無臉部綁定、表情或角色資產控制；0.3.0 只多接受"
            "CLIPS creative 的鏡頭/入退場/手臂振幅），無從驗證或修正眼神/材質/表情",
            {"clips": measure.get("shots")})
    for number in (88, 90):
        add(number, "judgment_required",
            "表演連續性需檢視實際片段；不新增動作控制，僅記錄片段位置與凍結区间供審查",
            {"shots": measure.get("shots"), "freeze_ratio": measure.get("freeze_ratio")})
    for number in (91, 92, 94, 95):
        add(number, "judgment_required",
            "物理正確性需多模態檢視畫面；本管道無物理模擬控制（Blender 內建 workbench 場景，"
            "無碰撞/慣性參數），只提供片段與時間碼證據",
            {"shots": measure.get("shots")})
    add(93, "not_applicable",
        "本管道沒有變速/慢動作 stage；片段以固定 24fps 線性播放",
        {"fps": 24})
    for number in (96, 97):
        add(number, "judgment_required",
            "運鏡與構圖需各鏡視覺判斷；director plan 的 lens/move 已由 "
            "creative_binding 編譯成 blender.npr-scene 0.3.0 的 CLIPS camera token"
            "（locked 鏡保持 locked，只有 plan 指定的鏡頭才移動），performance 振幅"
            "由該鏡 action beat 推導，交付畫面因此有逐鏡鏡位差異；是否具敘事目的仍須"
            "人類/多模態覆核",
            {"creative_ab": measure.get("creative_ab_verdicts"),
             "clips_camera": measure.get("clips_camera"),
             "clips_creative_reply": measure.get("clips_creative_reply")})
    add(98, "measured_support",
        "已量測 creative card 對生成輸出的色調影響（A/B mean-RGB delta）與 encoder 色彩標記；"
        "是否「過度」調色仍須人類判斷",
        {"creative_ab_deltas": measure.get("creative_ab_rgb_delta"),
         "encode_color": (master.get("ffprobe") or {}).get("video", {}).get("color_primaries")})
    add(99, "measured_support",
        "已量測各鏡頭 mid-frame mean-RGB / luma 與跨鏡差異；光影一致性判斷仍須人類/多模態覆核",
        {"shots_rgb": measure.get("shots_rgb"), "luma_delta": measure.get("luma_delta")})
    add(100, "blocked_by_assets",
        "場景為安裝插件內建的單一 內建樣板 樣板（麵攤/場景），本 runner 無場景、道具或"
        "生活感素材控制能力；需更新/另裝場景插件才可能改善",
        {"clips": measure.get("shots")})
    add(101, "judgment_required",
        "TTS 為 voice.voxcpm2 單一預設音色、無 prosody 控制；已記錄逐句音訊長度/樣本數與語速，"
        "並在 ASR 可用時記錄逐句辨識相似度（voice_sanity.recognition）供判斷",
        {"tts": measure.get("tts"), "subtitle_reading_rate": measure.get("reading_rate"),
         "recognition": (measure.get("voice_sanity") or {}).get("recognition"),
         "output_sanity": {"ok": (measure.get("voice_sanity") or {}).get("ok"),
                           "status": (measure.get("voice_sanity") or {}).get("status"),
                           "hard_failures": (measure.get("voice_sanity") or {}).get(
                               "hard_failures"),
                           "advisories": (measure.get("voice_sanity") or {}).get(
                               "advisories")}})
    add(102, "measured_support",
        "AUDIO_PREP 節奏為固定契約：導引 250ms、句間 250ms、尾 250ms；本 take 另把"
        "TTS 尾端靜音從 shot 長度中排除（speech extent），已記錄實際 cue 間距與每句"
        "語音長度，是否構成「制式停頓」由人類判斷",
        {"cue_gaps_ms": measure.get("cue_gaps_ms"),
         "lead_gap_ms": measure.get("cue_lead_ms"), "tail_margin_ms": TTS_LEAD_GAP_MS,
         "dialogue_windows": measure.get("dialogue_windows")})
    add(103, "not_applicable", "本管道沒有對嘴/lip-sync stage，未做口型同步，故無口型錯誤可測")
    if measure.get("music"):
        add(104, "measured_support",
            "母帶含本機生成的系列音樂床（非罐頭曲庫）：已記錄 asset sha256/授權/生成模型、"
            "音樂增益與 voice-keyed sidechain ducking；音樂是否「罐頭」仍須人類試聽判斷",
            {"music": measure.get("music")})
    else:
        add(104, "not_applicable",
            "本 take 未提供音樂床（沒有 --music-bed/--music-from-series）；"
            "母帶音訊只有對白＋loudnorm")
    add(105, "judgment_required",
        "本管道沒有音效/環境音 stage；音效脫節只能判斷為「未提供」而非通過，需先具備音效能力",
        {"audio": (master.get("ffprobe") or {}).get("audio")})
    shot_plan = measure.get("shot_plan") or {}
    derived = bool(shot_plan) and all(
        isinstance(row, dict) and row.get("planned_ms") for row in shot_plan.values())
    fixed_length = measure.get("shot_frames_unique") is not None and \
        measure.get("shot_frames_unique", 2) <= 1 and len(measure.get("shot_frames") or []) > 1
    if fixed_length:
        add(106, "fail",
            "timeline 所有鏡頭等長（固定鏡長）；本 runner 要求每鏡時長由內容推導",
            {"shot_frames": measure.get("shot_frames"), "shot_plan": shot_plan})
    else:
        add(106, "pass",
            "每鏡時長由 story 內容推導並落在 timeline：director plan 的 duration_ms ="
            " 對白字數×語速估計 + blocking 動作拍（bounded by style cut_ms），timeline 再以"
            " max(plan frames, 對話窗) 定案並記錄 planned/dialogue/final；非固定常數",
            {"shot_frames": measure.get("shot_frames"),
             "unique": measure.get("shot_frames_unique"),
             "mean_ms": measure.get("shot_mean_ms"),
             "std_ms": measure.get("shot_std_ms"),
             "derived_from_content": derived,
             "shot_plan": shot_plan})
    add(107, "judgment_required",
        "剪輯空間連續性需檢視接點畫面；本 runner 只記錄切點位置與各鏡時長",
        {"shot_frames": measure.get("shot_frames"), "cuts": measure.get("cuts")})
    add(108, "pass" if measure.get("subtitle_ok") else "fail",
        "以字幕契約判定：每行 <=12 字、單行、cue 不重疊且落在所屬鏡頭內",
        {"subtitle_ok": measure.get("subtitle_ok"),
         "max_zh_chars": measure.get("max_zh_chars"),
         "min_cue_gap_ms": measure.get("min_cue_gap_ms"),
         "reading_rate": measure.get("reading_rate")})
    add(109, "not_applicable",
        "本管道沒有特效 stage；僅 npr/blender 內建渲染與 ffmpeg 正規化/編碼")
    add(110, "judgment_required",
        "整體敘事與節奏需完整觀看判斷；本 runner 提供時長、鏡長分布（含內容推導 basis）、"
        "cue 節奏、凍結比例與 verdict 證據",
        {"duration_s": measure.get("duration_s"), "shots": measure.get("shots"),
         "shot_plan": measure.get("shot_plan"),
         "freeze_ratio": measure.get("freeze_ratio"),
         "cue_gaps_ms": measure.get("cue_gaps_ms")})
    items.sort(key=lambda row: row["id"])
    return items


def _quality_audit(run_dir: Path, job: dict[str, Any], master: dict[str, Any],
                   stages: list[dict[str, Any]] | None = None,
                   music: dict[str, Any] | None = None) -> dict[str, Any]:
    """Objective new-work master measurements + anti-slop 81-110 + creative A/B."""
    workspace = Path(job["workspace_dir"])
    timeline = json.loads((workspace / "inputs" / "timeline.json").read_text(encoding="utf-8"))
    frames_by_shot = {int(key): int(value) for key, value in timeline["shot_frames"].items()}
    ordered = [frames_by_shot[key] for key in sorted(frames_by_shot)]
    durations_ms = [round(count * 1000 / 24.0) for count in ordered]
    total_ms = sum(durations_ms)
    mean_ms = round(sum(durations_ms) / len(durations_ms), 2) if durations_ms else 0.0
    variance = (sum((value - mean_ms) ** 2 for value in durations_ms) / len(durations_ms)
                if durations_ms else 0.0)
    cues = timeline.get("cues") or []
    subs = json.loads((workspace / "inputs" / "subtitles.json").read_text(encoding="utf-8"))
    shot_bounds: dict[int, tuple[int, int]] = {}
    cursor = 0
    for number in sorted(frames_by_shot):
        span = round(frames_by_shot[number] * 1000 / 24.0)
        shot_bounds[number] = (cursor, cursor + span)
        cursor += span
    gaps: list[int] = []
    lead_gaps: list[int] = []
    by_shot: dict[int, list[dict[str, Any]]] = {}
    for cue in cues:
        by_shot.setdefault(int(cue["shot"]), []).append(cue)
    for number, rows in by_shot.items():
        rows.sort(key=lambda row: int(row["start_ms"]))
        lead_gaps.append(int(rows[0]["start_ms"]) - shot_bounds[number][0])
        for previous, current in zip(rows, rows[1:]):
            gaps.append(int(current["start_ms"]) - int(previous["end_ms"]))
    max_zh = max((len(str(row.get("zh") or "")) for row in subs), default=0)
    reading_rate = 0.0
    for cue, sub in zip(cues, subs):
        span = max(1, int(cue["end_ms"]) - int(cue["start_ms"]))
        reading_rate = max(reading_rate, round(len(str(sub.get("zh") or "")) / (span / 1000.0), 2))
    subtitle_ok = bool(
        max_zh <= 12
        and all(len(str(row.get("zh") or "")) and len(str(row.get("en") or "")) for row in subs)
        and all(int(row["start_ms"]) < int(row["end_ms"]) for row in cues)
        and all(low <= int(row["start_ms"]) and int(row["end_ms"]) <= high
                for number, (low, high) in shot_bounds.items()
                for row in by_shot.get(number, []))
        and all(gap >= 0 for gap in gaps))
    decode = master.get("decode") or {}
    frozen_ms = sum(int(high) - int(low)
                    for low, high in (decode.get("suspected_freeze_intervals_ms") or []))
    quiet_ms = sum(int(high) - int(low)
                   for low, high in (decode.get("quiet_intervals_ms") or []))
    shots_rgb: list[dict[str, Any]] = []
    for number in sorted(frames_by_shot):
        clip = workspace / "clips" / f"shot-{number:02d}.mp4"
        if not clip.is_file():
            continue
        duration = _media_duration(clip) or 0.0
        rgb = _frame_rgb(clip, duration * 0.5)
        luma = (round(0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2], 2)
                if rgb else None)
        shots_rgb.append({"shot": number, "clip": str(clip), "rgb_mid": rgb, "luma": luma})
    luma_values = [row["luma"] for row in shots_rgb if row.get("luma") is not None]
    creative_ab: dict[str, Any] = {}
    for stage in ("KEYFRAMES", "CLIPS"):
        try:
            creative_ab[stage] = creative_card_ab(run_dir, job, run_dir, stage)
        except Exception as exc:  # A/B is evidence, never a silent pass or crash
            creative_ab[stage] = {"schema": CREATIVE_AB_SCHEMA, "stage": stage, "ok": False,
                                  "error": f"{type(exc).__name__}: {exc}"}
    plan_shots: dict[int, dict[str, Any]] = {}
    plan_path = workspace / "inputs" / "director_plan.json"
    if plan_path.is_file():
        try:
            plan_doc = json.loads(plan_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            plan_doc = {}
        for index, shot in enumerate(plan_doc.get("shots") or [], start=1):
            if isinstance(shot, dict) and isinstance(shot.get("duration_ms"), int):
                plan_shots[index] = shot
    timeline_plan = timeline.get("shot_plan") if isinstance(timeline.get("shot_plan"), dict) else {}
    shot_plan: dict[str, dict[str, Any]] = {}
    for number in sorted(frames_by_shot):
        planned_ms = (plan_shots.get(number) or {}).get("duration_ms")
        core = timeline_plan.get(str(number)) if isinstance(timeline_plan, dict) else None
        core = core if isinstance(core, dict) else {}
        shot_plan[str(number)] = {
            "planned_ms": planned_ms,
            "planned_frames": core.get("planned_frames"),
            "dialogue_frames": core.get("dialogue_frames"),
            "frames": frames_by_shot[number],
            "duration_ms": round(frames_by_shot[number] * 1000 / 24.0, 2),
            "basis": core.get("basis"),
        }
    dialogue_windows: dict[str, dict[str, Any]] = {}
    for number, rows in by_shot.items():
        raw = sum(int(row.get("wav_ms") or 0) for row in rows)
        speech = sum(int(row.get("speech_ms") or row.get("wav_ms") or 0) for row in rows)
        dialogue_windows[str(number)] = {
            "raw_ms": raw, "speech_ms": speech, "tail_trim_ms": max(0, raw - speech),
            "lines": len(rows)}
    clips_camera: dict[str, dict[str, Any]] = {}
    clips_reply: dict[str, Any] | None = None
    for entry in stages or []:
        if entry.get("stage") != "CLIPS":
            continue
        reply = entry.get("creative_reply")
        if not isinstance(reply, dict):
            continue
        clips_reply = {
            "schema": reply.get("schema"),
            "applied_shots": reply.get("applied_shots"),
            "unsupported_fields": reply.get("unsupported_fields"),
            "ignored_values": reply.get("ignored_values"),
        }
        for row in reply.get("applied") or []:
            if not isinstance(row, dict):
                continue
            shot = row.get("shot")
            if isinstance(shot, int):
                clips_camera[str(shot)] = {
                    key: row.get(key) for key in
                    ("camera", "lens_mm", "lens_actual", "camera_start", "camera_end",
                     "performance_scale", "performance_actual", "entry", "exit")}
    measure = {
        "shots": [{"shot": number, "frames": frames_by_shot[number],
                   "duration_ms": round(frames_by_shot[number] * 1000 / 24.0, 2)}
                  for number in sorted(frames_by_shot)],
        "shot_frames": ordered,
        "shot_frames_unique": len(set(ordered)),
        "shot_mean_ms": mean_ms,
        "shot_std_ms": round(variance ** 0.5, 2),
        "duration_s": round(total_ms / 1000.0, 3),
        "cuts": max(0, len(ordered) - 1),
        "cue_gaps_ms": sorted(set(gaps)),
        "cue_lead_ms": sorted(set(lead_gaps)),
        "max_zh_chars": max_zh,
        "min_cue_gap_ms": min(gaps) if gaps else None,
        "reading_rate": reading_rate,
        "subtitle_ok": subtitle_ok,
        "shots_rgb": shots_rgb,
        "luma_delta": (round(max(luma_values) - min(luma_values), 2)
                       if len(luma_values) > 1 else None),
        "freeze_ratio": round(frozen_ms / total_ms, 4) if total_ms else None,
        "quiet_ratio": round(quiet_ms / total_ms, 4) if total_ms else None,
        "tts": [{"index": line.get("index"), "wav_sha256": line.get("wav_sha256"),
                 "wav_bytes": line.get("wav_bytes"), "rate": line.get("rate"),
                 "raw_ms": line.get("raw_ms"), "speech_ms": line.get("speech_ms"),
                 "seed": line.get("seed"), "seed_applied": line.get("seed_applied"),
                 "seed_source": line.get("seed_source")}
                for line in ((job.get("artifacts") or {}).get("voice_tts") or {}).get("lines", [])],
        "shot_plan": shot_plan,
        "dialogue_windows": dialogue_windows,
        "voice_sanity": (output_sanity.summary(job["artifacts"]["voice_sanity"])
                         if isinstance((job.get("artifacts") or {}).get("voice_sanity"),
                                       dict) else None),
        "clips_camera": clips_camera,
        "clips_creative_reply": clips_reply,
        "music": music,
        "creative_ab_verdicts": {stage: row.get("verdict")
                                 for stage, row in creative_ab.items()},
        "creative_ab_rgb_delta": {stage: row.get("rgb_max_delta")
                                  for stage, row in creative_ab.items()},
    }
    story = {"story_spec_sha256": None, "kind": "dev-cli-generated",
             "title": job.get("title"), "shots": len(ordered), "dialogue_lines": len(cues)}
    spec_path = workspace / "inputs" / "story_spec.json"
    if spec_path.is_file():
        story["story_spec_sha256"] = _sha256_file(spec_path)
    items = _anti_slop_items(measure, master, story)
    counts: dict[str, int] = {}
    for row in items:
        counts[row["verdict"]] = counts.get(row["verdict"], 0) + 1
    return {
        "schema": QUALITY_SCHEMA,
        "measurements": measure,
        "creative_ab": creative_ab,
        "anti_slop": {
            "schema": ANTI_SLOP_SCHEMA,
            "items": items,
            "counts": counts,
            "measured_pass": sorted(row["id"] for row in items if row["verdict"] == "pass"),
            "measured_fail": sorted(row["id"] for row in items if row["verdict"] == "fail"),
            "judgment_required": sorted(row["id"] for row in items
                                        if row["verdict"] == "judgment_required"),
            "blocked_by_assets": sorted(row["id"] for row in items
                                        if row["verdict"] == "blocked_by_assets"),
            "not_applicable": sorted(row["id"] for row in items
                                     if row["verdict"] == "not_applicable"),
        },
    }


def _four_track(receipt: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    """RELEASE / PRODUCTION / CREATIVE / AUTONOMY stay independent judgments."""
    quality = receipt.get("quality") or {}
    creative_ab = quality.get("creative_ab") or {}
    ab_verdicts = {stage: row.get("verdict") for stage, row in creative_ab.items()}
    production_ok = (job.get("status") == "COMPLETED"
                     and receipt.get("formal_completed_verification") == "PASS")
    look_reaches_master = None
    if ab_verdicts.get("KEYFRAMES") == "effective" and ab_verdicts.get("CLIPS") == "ineffective":
        look_reaches_master = False
    elif ab_verdicts.get("CLIPS") == "effective":
        look_reaches_master = True
    creative_source = receipt.get("creative_source") or {}
    # A local source declaration alone is not a verified runtime receipt.
    provider_source = creative_source.get("kind") == PROVIDER_SOURCE_KIND
    creative_reasons = []
    if not provider_source:
        creative_reasons.append(
            "creative text source is dev-time input only: formal production text "
            "generation is BLOCKED (MODEL-SOURCE-AUDIT.md section 3(ii))")
    creative_reasons.extend([
        "installed npr.illustration 1.2.0 / blender.npr-scene 0.3.0 render their "
        "built-in 內建樣板 sample scene; no scene/character/prop asset control in "
        "this path (the 0.3.0 CLIPS adapter does consume camera/performance "
        "creative, so plan-driven lens/move/gesture reaches the master)",
        "voice.voxcpm2 has no speaker/reference-wav field: one default timbre",
    ])
    autonomy = {
        "status": "prepared" if provider_source else "blocked",
        "reasons": ([
            "creative text is generated through the configured Studio provider path "
            "(shot_assist.WritingAssistance); no dev-time CLI is used",
            "this runner creates/enables no Windows scheduled task: "
            "tools/daily_production.py is the prepared daily entry point and still needs a "
            "valid key + max_cost above the quoted estimate",
            "autonomous delivery quality/asset acceptance is not established; see CREATIVE",
        ] if provider_source else [
            "no programmatic, authorised creative-text provider is installed/authorised "
            "for production (MODEL-SOURCE-AUDIT.md section 3(ii))",
            "dev-time CLI generation (agent.external-cli) is a development tool, not "
            "production autonomy, and is never used by run_pipeline",
        ]),
        "creative_text_source": "provider" if provider_source else "dev-cli-generated",
    }
    return {
        "schema": FOUR_TRACK_SCHEMA,
        "RELEASE": {"status": "not_evaluated",
                    "reason": "release toolchain and public channels are untouched by this "
                              "new-work acceptance runner"},
        "PRODUCTION": {"status": "pass" if production_ok else "fail",
                       "evidence": "formal stage machine + ls5-delivery-verdict/1 + "
                                   "verify_completed_delivery",
                       "job_status": job.get("status"),
                       "master_sha256": (receipt.get("master") or {}).get("sha256")},
        "CREATIVE": {
            "status": "blocked",
            "reasons": creative_reasons,
            "creative_ab": ab_verdicts,
            "creative_look_reaches_master": look_reaches_master,
            "creative_text_source": "provider" if provider_source else "dev-cli-generated",
            "note": "an effective CLIPS A/B means the compiled director card changes the "
                    "delivered clips; the four-track CREATIVE judgment stays blocked on the "
                    "scene/character asset gap"
                    + ("" if provider_source else " and the dev-time story source"),
        },
        "AUTONOMY": autonomy,
    }


def creative_source_evidence(spec: dict[str, Any], spec_file: Path,
                             plan_file: Path,
                             *, shot_plan: list[dict[str, Any]] | None = None
                             ) -> dict[str, Any]:
    """Receipt provenance for the staged story: dev-time input or authorised provider.

    shot_plan is the already-computed plan-side timing evidence (same effective style
    bounds as the staged director plan); without it the story's own style source is used.
    """
    source = spec["source"]
    block: dict[str, Any] = {
        "kind": source.get("kind"),
        "generator": source.get("generator"),
        "title": spec["title"],
        "story_spec": str(spec_file),
        "story_spec_sha256": _sha256_file(spec_file),
        "director_plan": str(plan_file),
        "director_plan_sha256": _sha256_file(plan_file),
        "shot_plan": (list(shot_plan) if shot_plan is not None
                      else shot_duration_plan(spec)),
        "source": source,
    }
    if source.get("kind") == LOCAL_SOURCE_KIND:
        block["creative_text_source"] = "local provider with verified writing and GPU receipts"
        block["production_autonomy"] = "READY: local writing and GPU receipts verified"
    elif source.get("kind") == PROVIDER_SOURCE_KIND:
        for key in ("provider", "model", "usage", "estimated_cost_cents", "response_id",
                    "request_id", "operation_id", "attempts", "instruction_sha256"):
            block[key] = source.get(key)
        block["creative_text_source"] = "provider (authorised Studio writing-assistance path)"
        block["production_autonomy"] = (
            "READY: creative text comes from the configured Studio provider path "
            "(shot_assist.WritingAssistance) with the recorded operation/model/usage/cost "
            "receipt. The "
            "story is production creative input, not a dev-time CLI draft.")
    else:
        block["creative_text_source"] = "development-time CLI input"
        block["production_autonomy"] = (
            "BLOCKED: creative text source unavailable per "
            "docs/development-archive/MODEL-SOURCE-AUDIT.md; this story is development-time "
            "input while the production pipeline itself is formal core + installed plugins")
    return block


def run_pipeline(run_dir: Path, *, story_spec_path: Path | None = None,
                 content_from: Path | None = None, require_content: bool = False,
                 job_id: str | None = None, voice_device: str | None = None,
                 voice_timesteps: int | None = None, title: str | None = None,
                 series: str | None = None, state_root: Path | None = None,
                 reuse_from: str | None = None, allow_similar: bool = False,
                 similarity_threshold: float | None = None,
                 intentional_new_characters: Sequence[str] = (),
                 music_bed: Path | None = None, music_gain_db: float | None = None,
                 music_from_series: bool = False) -> dict[str, Any]:
    """Run one new-work job through the formal stage machine inside run_dir.

    run_dir is both the formal data dir and the acceptance output dir; every write is
    confined there. Returns the acceptance receipt dict (also written to receipt.json).
    With series, the pre-generation gate runs before any job exists, the staged story is
    the reuse-merged spec, and an accepted delivery is recorded in the series state.
    With music_bed or music_from_series the ASSEMBLE stage runs the deterministic
    music-bed mix (production.series_music); without either option the dialogue-only
    assemble path and its bytes are unchanged. content_from/require_content are forwarded
    to stage_story, and the receipt records the resolved style source (story spec,
    installed content pack with provenance, or none).
    """
    music = resolve_music_bed(bed_path=music_bed, gain_db=music_gain_db,
                              from_series=music_from_series, series=series,
                              state_root=state_root)
    scope = RunScope(run_dir)
    scope.ensure_dir("inputs")
    scope.ensure_dir("evidence")
    series_check: dict[str, Any] | None = None
    series_options = {
        "series": series, "state_root": state_root, "reuse_from": reuse_from,
        "allow_similar": allow_similar,
        "similarity_threshold": similarity_threshold,
        "intentional_new_characters": intentional_new_characters,
    }
    staged: dict[str, Any] | None = None
    if story_spec_path is not None:
        spec = load_story_file(Path(story_spec_path))
        spec, series_check = series_preflight(spec, **series_options)
        staged = stage_story(run_dir, spec=spec, content_from=content_from,
                             require_content=require_content)
    spec_file = scope.path("inputs/story_spec.json")
    plan_file = scope.path("inputs/director_plan.json")
    if not spec_file.is_file() or not plan_file.is_file():
        raise NewWorkError("STORY_MISSING",
                           f"run dir has no staged story/plan: {spec_file} / {plan_file}")
    spec = load_story_file(spec_file)
    verify_local_story_receipt(run_dir, spec)
    if series_check is None and (series or reuse_from or allow_similar):
        staged_spec, series_check = series_preflight(spec, **series_options)
        if staged_spec != spec:
            staged = stage_story(run_dir, spec=staged_spec, content_from=content_from,
                                 require_content=require_content)
        spec = staged_spec
    if series_check is not None:
        scope.write_json(SERIES_CHECK_RELATIVE, series_check)
    content_source = (staged or {}).get("content_source")
    if content_source is None:
        marker = scope.path(CONTENT_SOURCE_RELATIVE)
        if marker.is_file():
            try:
                content_source = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                content_source = None
    if content_source is None:
        explicit_style = isinstance(spec.get("style"), dict) and bool(spec["style"])
        content_source = content_source_block(None, explicit_style=explicit_style)
        if not explicit_style:
            content_source["reasons"] = [
                "the staged story records no content provenance for this run"]
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    shot_plan_evidence = (staged or {}).get("shot_plan")
    if shot_plan_evidence is None:
        # A run dir staged by an earlier invocation has no in-memory shot plan; when the
        # pack supplied the style, the staged director plan carries its cut_ms range.
        explicit_story_style = isinstance(spec.get("style"), dict) and bool(spec["style"])
        staged_style = (plan.get("style") if not explicit_story_style
                        and content_source.get("source") == "plugin" else None)
        shot_plan_evidence = shot_duration_plan(spec, content_style=staged_style)
    voice = _effective_voice(spec, series_check, voice_device, voice_timesteps)

    bootstrap_marker = scope.path("plugins-bootstrap.json")
    if bootstrap_marker.is_file():
        plugins = json.loads(bootstrap_marker.read_text(encoding="utf-8"))
    elif scope.path("plugins").exists():
        plugins = {"source": "preinstalled-in-run-dir",
                   "state_sha256": _sha256_file(scope.path("plugins", "state.json"))}
    else:
        plugins = bootstrap_plugins(run_dir)
    plugin_info = require_plugins(run_dir)
    # Deterministic per-stage decision before any stage runs: which capability, the ordered
    # fallback chain, considered/skipped candidates with reasons and the selected plugin.
    capability_resolution = stage_capability_resolution(run_dir)
    scope.write_json("evidence/capability-resolution.json", capability_resolution)
    job_id = job_id or (f"nw-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-"
                        f"{uuid.uuid4().hex[:6]}")
    recorder = StageRecorder(scope)

    job = auto_producer.create_job(
        run_dir, title or spec["title"], story_spec=spec, allow_paid_apis=False,
        execution_mode="automated", job_id=job_id,
    )
    workspace = Path(job["workspace_dir"])
    shutil.copy2(spec_file, workspace / "inputs" / "story_spec.json")
    shutil.copy2(plan_file, workspace / "inputs" / "director_plan.json")

    music_block: dict[str, Any] | None = None
    if music is not None:
        stage_music_bed(workspace, music)
        scope.write_json("evidence/music-bed.json", {
            "schema": series_music.SCHEMA,
            "source": music["source"],
            "source_work_id": music["source_work_id"],
            "gain_db": music["gain_db"],
            "asset": {key: music["asset"][key] for key in
                      ("source_path", "sha256", "bytes", "audio", "manifest_path",
                       "license", "model", "prompt")},
            "staged": music["staged_bed"],
        })

    executors = {
        "AUDIO_PREP": voice_audio_prep_executor(recorder, device=voice["device"],
                                                timesteps=voice["timesteps"]),
        "KEYFRAMES": plugin_stage_executor("KEYFRAMES", recorder),
        "CLIPS": plugin_stage_executor("CLIPS", recorder),
    }
    if music is not None:
        executors["ASSEMBLE"] = music_assemble_executor(recorder, music)
    started = time.monotonic()
    job = auto_producer.run_job(
        run_dir, job_id, executors=executors,
        formal_db_path=scope.path("formal-queue-absent.sqlite3"),
    )
    elapsed = round(time.monotonic() - started, 3)
    _checkpoint_job_db(run_dir)

    if music is not None:
        try:
            music_block = series_music.mix_evidence(
                asset=music["asset"], staged_bed=music["staged_bed"],
                render=(job.get("artifacts") or {}).get("music_mix") or {},
                gain_db=music["gain_db"], source=music["source"],
                source_work_id=music["source_work_id"])
        except series_music.MusicBedError as exc:
            raise _music_error(exc) from exc

    receipt: dict[str, Any] = {
        "schema": RECEIPT_SCHEMA,
        "generated_at": _now(),
        "run_dir": str(scope.root),
        "creative_source": creative_source_evidence(spec, spec_file, plan_file,
                                                       shot_plan=shot_plan_evidence),
        # L0/L1 content pack provenance (ls5-content-source/1): story_spec | plugin | none.
        # A plugin source carries the plugin id/version, asset path, file sha256, canonical
        # content digest and installed manifest digest; no raw document is copied here.
        "content_source": content_source,
        "policy": {
            "creative_source": (
                "local provider declared; runtime receipt not verified"
                if spec["source"].get("kind") == LOCAL_SOURCE_KIND else
                f"provider:{spec['source'].get('provider')} (authorised Studio "
                "writing-assistance path, generated before this pipeline run)"
                if spec["source"].get("kind") == PROVIDER_SOURCE_KIND
                else "dev-cli-generated (development-time)"),
            "creative_generation": (
                {key: spec["source"].get(key) for key in
                 ("provider", "model", "operation_id", "response_id", "request_id",
                  "usage", "estimated_cost_cents", "attempts")}
                if spec["source"].get("kind") in (PROVIDER_SOURCE_KIND, LOCAL_SOURCE_KIND) else None),
            "production": "formal core production.auto_producer.run_job",
            "allow_paid_apis": False,
            "paid_calls": 0,
            "comfyui_used": False,
            "llama_cpp_used": spec["source"].get("kind") == LOCAL_SOURCE_KIND,
            "core_engine_fallback": "disabled for KEYFRAMES/CLIPS (fail closed)",
            "data_dir": "run dir only; %LS5_ROOT%\\data is read-only at source",
            "written_root": str(scope.root),
            "series_state": (
                "run dir + caller series state root; the formal data root is never written"
                if series_check is not None else None),
            "music_bed": (
                "local generated asset (not published); asset sha256/license/model and "
                "the mix settings are recorded in receipt.music"
                if music is not None else None),
        },
        "git": _git_evidence(),
        "engines": engine_evidence(),
        "plugins": {"bootstrap": plugins, **plugin_info},
        "capability_resolution": capability_resolution,
        "music": music_block,
        "job": {
            "job_id": job["job_id"],
            "title": job["title"],
            "status": job["status"],
            "stage": job["stage"],
            "failure_code": job.get("failure_code"),
            "failure_message": job.get("failure_message"),
            "minimal_fix": job.get("minimal_fix"),
            "output_mp4": job.get("output_mp4"),
            "output_sha256": job.get("output_sha256"),
            "elapsed_s": elapsed,
            "artifacts": {key: (job.get("artifacts") or {}).get(key)
                          for key in ("stage_plugin", "voice_tts", "clips", "keyframes",
                                      "delivery_verdict", "music_mix", "voice_sanity")},
        },
        "stages": {"schema": STAGES_SCHEMA, "stages": recorder.stages},
        "formal_core_stages": _formal_core_evidence(workspace, job),
    }
    if music_block is None:
        # Keep the dialogue-only receipt shape identical to the pre-music pipeline.
        receipt.pop("music", None)
    if job["status"] == "COMPLETED":
        try:
            auto_producer.verify_completed_delivery(run_dir, job["job_id"])
            receipt["formal_completed_verification"] = "PASS"
        except auto_producer.AutoStageError as exc:
            receipt["formal_completed_verification"] = f"FAIL: {exc}"
        receipt["master"] = _master_evidence(workspace, job)
        receipt["quality"] = _quality_audit(run_dir, job, receipt["master"],
                                             recorder.stages, music_block)
        delivery_receipt = workspace / "delivery" / "delivery-receipt.json"
        if delivery_receipt.is_file():
            receipt["delivery_receipt_sha256"] = _sha256_file(delivery_receipt)
            receipt["delivery_receipt"] = json.loads(
                delivery_receipt.read_text(encoding="utf-8"))
    else:
        receipt["blocked"] = {
            "stage": job["stage"], "status": job["status"],
            "failure_code": job.get("failure_code"),
            "failure_message": job.get("failure_message"),
        }
    receipt["four_track"] = _four_track(receipt, job)
    # P3 effect ledger (ls5-plugin-effectiveness-v1): one additive evidence block derived
    # from the same plugin evidence, stage records and controlled A/B records. It adds no
    # measurement, DB, table or management layer, and it does not change the delivery
    # verdict or the four-track judgment.
    receipt["plugin_effects"] = plugin_effects.build_ledger(
        plugin_info=plugin_info,
        stages=recorder.stages,
        capability_resolution=capability_resolution,
        creative_ab=(receipt.get("quality") or {}).get("creative_ab") or {},
        quality=receipt.get("quality"),
        run={"job_status": job["status"],
             "completed": job["status"] == "COMPLETED",
             "blocked_stage": ((receipt.get("blocked") or {}).get("stage")
                               if isinstance(receipt.get("blocked"), dict) else None)},
    )
    scope.write_json("evidence/plugin-effects.json", receipt["plugin_effects"])
    master = receipt.get("master") or {}
    receipt["ok"] = bool(
        job["status"] == "COMPLETED"
        and (master.get("delivery_verdict") or {}).get("schema") == PRODUCTION_VERDICT_SCHEMA
        and (master.get("delivery_verdict") or {}).get("ok") is True
        and receipt.get("formal_completed_verification") == "PASS")
    if series_check is not None:
        recorded = None
        if receipt["ok"]:
            recorded = record_series_work(series_check, spec, scope, receipt, plan,
                                          plan_file)
        receipt["series"] = series_receipt_block(series_check, recorded)
        receipt["series"]["voice"] = voice
    receipt_path = scope.write_json("receipt.json", receipt)
    return {"receipt": receipt, "receipt_path": str(receipt_path), "job": job}


# ---------------------------------------------------------------------------
# Local repair: recompute exactly one invalid/failed artifact and its downstream
# ---------------------------------------------------------------------------

REPAIR_SCHEMA = "ls5-local-repair/1"
REPAIRABLE_STAGES: tuple[str, ...] = ("AUDIO_PREP", "SUBTITLES", "KEYFRAMES", "CLIPS",
                                      "ASSEMBLE")
# Artifacts this tool may rewrite while it proves the accepted upstream stages were
# not touched. The master and its receipt are downstream of every repaired stage.
REPAIR_DELIVERY_RELATIVE = ("delivery/delivery-receipt.json",)


def _artifact_parts(artifact_id: str) -> tuple[str, int | None]:
    """Split STAGE:slot into a repairable stage and, for a shot artifact, its number."""
    stage, _, slot = str(artifact_id).partition(":")
    if stage not in REPAIRABLE_STAGES or not slot:
        raise NewWorkError(
            "REPAIR_ARTIFACT_UNKNOWN",
            f"unsupported artifact id {artifact_id!r}; expected STAGE:slot with stage in "
            + ", ".join(REPAIRABLE_STAGES))
    shot = None
    if stage in ("KEYFRAMES", "CLIPS") and slot.startswith("shot-"):
        digits = slot[len("shot-"):]
        if digits.isdigit() and int(digits) > 0:
            shot = int(digits)
    return stage, shot


def _path_state(path: Path) -> dict[str, Any]:
    """Hash + byte size + mtime of one path; a missing path is explicit evidence."""
    if not path.is_file():
        return {"exists": False}
    stat = path.stat()
    return {"exists": True, "sha256": _sha256_file(path), "bytes": stat.st_size,
            "mtime_ns": stat.st_mtime_ns}


def _snapshot_paths(paths: list[Path], root: Path) -> dict[str, dict[str, Any]]:
    snapshot: dict[str, dict[str, Any]] = {}
    resolved_root = Path(root).resolve()
    for path in paths:
        target = Path(path)
        try:
            relative = target.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            continue
        if relative not in snapshot:
            snapshot[relative] = _path_state(target)
    return snapshot


def _repair_watch_paths(ws: Path, payload: dict[str, Any]) -> list[Path]:
    """Every file a scoped repair must leave byte-identical (plus the master/receipt)."""
    paths = [Path(item["path"]) for item in payload.get("artifacts") or []]
    for relative in ("inputs/story_spec.json", "inputs/director_plan.json",
                     "inputs/timeline.json", "inputs/subtitles.json",
                     "inputs/dialogue_window.json", "inputs/music/bed.wav",
                     "inputs/music/music.json", *REPAIR_DELIVERY_RELATIVE):
        paths.append(ws / relative)
    for relative in ("inputs/dialogue", "plugin-stages/clips", "plugin-stages/keyframes"):
        directory = ws / relative
        if directory.is_dir():
            paths.extend(sorted(item for item in directory.iterdir() if item.is_file()))
    return paths


def _frames_evidence(ws: Path) -> dict[str, Any]:
    """Per-scene-shot frame directories: only the repaired scene shot may be re-rendered."""
    root = ws / "plugin-stages" / "clips" / "frames"
    evidence: dict[str, Any] = {}
    if not root.is_dir():
        return evidence
    for directory in sorted(root.iterdir()):
        if not directory.is_dir():
            continue
        files = sorted(directory.glob("frame-*.png"))
        if not files:
            continue
        evidence[directory.name] = {"frames": len(files),
                                    "first_mtime_ns": files[0].stat().st_mtime_ns,
                                    "last_mtime_ns": files[-1].stat().st_mtime_ns}
    return evidence


def _blender_result_shots(ws: Path) -> list[str]:
    path = ws / "plugin-stages" / "clips" / "blender-result.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [str(row.get("shot")) for row in data.get("shots") or [] if isinstance(row, dict)]


def _snapshot_diff(before: dict[str, dict[str, Any]],
                   after: dict[str, dict[str, Any]]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for relative in sorted(set(before) | set(after)):
        old = before.get(relative) or {"exists": False}
        new = after.get(relative) or {"exists": False}
        content_changed = (old.get("sha256") != new.get("sha256")
                           or old.get("exists") != new.get("exists"))
        rewritten = (not content_changed
                     and old.get("mtime_ns") != new.get("mtime_ns"))
        rows.append({"path": relative, "before": old, "after": new,
                     "content_changed": content_changed, "rewritten": rewritten})
    return {"rows": rows,
            "content_changed": [row["path"] for row in rows if row["content_changed"]],
            "rewritten": [row["path"] for row in rows if row["rewritten"]],
            "unchanged": [row["path"] for row in rows
                          if not row["content_changed"] and not row["rewritten"]]}


def _repair_music(ws: Path, receipt: dict[str, Any] | None) -> dict[str, Any] | None:
    """Rebuild the ASSEMBLE music spec staged by the original run (same bed, same gain)."""
    evidence_path = ws / "inputs" / "music" / "music.json"
    if not evidence_path.is_file():
        return None
    try:
        evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise NewWorkError("REPAIR_MUSIC_EVIDENCE_INVALID",
                           f"cannot read staged music evidence {evidence_path}: {exc}") from exc
    bed = evidence.get("bed") if isinstance(evidence, dict) else None
    if not isinstance(bed, dict) or not isinstance(bed.get("path"), str) or not bed["path"]:
        raise NewWorkError("REPAIR_MUSIC_EVIDENCE_INVALID",
                           f"staged music evidence {evidence_path} has no bed path")
    gain = None
    if isinstance(receipt, dict):
        gain = (receipt.get("music") or {}).get("gain_db")
    if gain is None:
        gain = series_music.DEFAULT_MUSIC_GAIN_DB
    return {"asset": {"sha256": bed.get("sha256"),
                      "license": evidence.get("license") or "unknown"},
            "gain_db": float(gain), "staged_bed_path": str(bed["path"])}


def _paid_receipt_count(run_dir: Path) -> int | None:
    database = Path(run_dir) / "auto_production.sqlite3"
    if not database.is_file():
        return None
    try:
        with closing(sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True,
                                     timeout=5.0)) as conn:
            row = conn.execute(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='paid_receipts_v1'"
            ).fetchone()
            if not row or not row[0]:
                return 0
            return int(conn.execute("SELECT count(*) FROM paid_receipts_v1").fetchone()[0])
    except sqlite3.Error:
        return None


def _recorded_executor(stage: str, executor: Any, recorder: StageRecorder):
    """Wrap an injected stage executor so the repair evidence records it like a real one."""

    def run(job: dict[str, Any], data_dir: Path) -> Any:
        result = executor(job, data_dir)
        recorder.record(stage, {"executor": "injected"})
        return result

    return run


def _repair_executors(scope: RunScope, job: dict[str, Any], stage: str, shot: int | None,
                      recorder: StageRecorder, receipt: dict[str, Any] | None):
    """Executors for the repaired stage and its downstream, built exactly as run does.

    Only the repaired shot is requested from the generation plugin; every other stage
    executor is the same production function the accepted run used.
    """
    plugin_info = require_plugins(scope.root)
    spec = load_story_file(scope.path("inputs/story_spec.json"))
    voice = _effective_voice(spec, None, None, None)
    keyframe_shots = [shot] if stage == "KEYFRAMES" and shot is not None else None
    clip_shots = [shot] if stage in ("KEYFRAMES", "CLIPS") and shot is not None else None
    executors: dict[str, Any] = {
        "AUDIO_PREP": voice_audio_prep_executor(recorder, device=voice["device"],
                                                timesteps=voice["timesteps"]),
        "KEYFRAMES": plugin_stage_executor("KEYFRAMES", recorder, only_shots=keyframe_shots),
        "CLIPS": plugin_stage_executor("CLIPS", recorder, only_shots=clip_shots),
    }

    def qc(job_row: dict[str, Any], data_dir: Path) -> dict[str, Any]:
        result = auto_producer._default_qc(job_row, data_dir)
        verdict = result.get("delivery_verdict") or {}
        recorder.record("QC", {"executor": "production.auto_producer._default_qc",
                               "verdict_ok": verdict.get("ok"),
                               "master_sha256": result.get("output_sha256")})
        return result

    executors["QC"] = qc
    music = _repair_music(Path(job["workspace_dir"]), receipt)
    if music is not None:
        executors["ASSEMBLE"] = music_assemble_executor(recorder, music)
    return executors, {"plugins_ok": bool(plugin_info.get("ok")),
                       "narrowed_shots": clip_shots, "music_bed": music is not None}


def repair_run(run_dir: Path | str, artifact_id: str, *,
               expect_sha256: str | None = None,
               executors: dict[str, Any] | None = None) -> dict[str, Any]:
    """Repair one invalid/failed artifact in an existing run dir; never re-accept blindly.

    A COMPLETED row with drifted bytes goes through the existing human control cascade:
    artifact_action(reject) records the invalidation (CAS on the artifact revision,
    downstream stages marked stale) and the runner recomputes from that stage, narrowed
    to the affected shot when the artifact is a shot. A job that was interrupted while
    already repairing (QUEUED/FAILED/RUNNING with an expired lease) resumes the same
    persisted stage without a second rejection. Every other controlled artifact is
    snapshotted before/after; a change outside the repaired artifact and its downstream
    fails the command instead of reporting success. Locks are never bypassed: a
    locked/adopted artifact is refused before any write.
    """
    scope = RunScope(run_dir)
    if not scope.root.is_dir():
        raise NewWorkError("REPAIR_RUN_MISSING", f"run dir does not exist: {scope.root}")
    stage, shot = _artifact_parts(artifact_id)
    jobs = auto_producer.list_jobs(scope.root)
    if not jobs:
        raise NewWorkError("REPAIR_JOB_MISSING", f"run dir {scope.root} has no auto job")
    if len(jobs) != 1:
        raise NewWorkError(
            "REPAIR_JOB_AMBIGUOUS",
            f"run dir {scope.root} has {len(jobs)} jobs; a local repair acts on exactly one",
            details={"job_ids": [row["job_id"] for row in jobs]})
    job_id = str(jobs[0]["job_id"])
    job = auto_producer.get_job(scope.root, job_id)
    if job is None:
        raise NewWorkError("REPAIR_JOB_MISSING", f"job {job_id} disappeared")
    ws = Path(job["workspace_dir"])
    try:
        ws.resolve().relative_to(scope.root)
    except ValueError:
        raise NewWorkError(
            "REPAIR_SCOPE_VIOLATION",
            f"job workspace {ws} is outside the run dir {scope.root}; refusing to repair") from None

    payload = auto_producer.list_artifacts(scope.root, job_id)
    item = next((entry for entry in payload.get("artifacts") or []
                 if entry.get("artifact_id") == artifact_id), None)
    if item is None:
        raise NewWorkError("REPAIR_ARTIFACT_UNKNOWN",
                           f"job {job_id} has no artifact {artifact_id}")
    if item.get("locked") or item.get("adopted"):
        raise NewWorkError(
            "REPAIR_ARTIFACT_PROTECTED",
            f"artifact {artifact_id} is locked/adopted (human-accepted); "
            "unlock it before a repair can replace it")
    target = Path(item["path"])
    actual = _path_state(target)
    recorded = item.get("sha256")
    invalid = (not actual["exists"] or not isinstance(recorded, str)
               or actual.get("sha256") != recorded)
    if expect_sha256 is not None:
        # The flag pins the invalid bytes observed before the repair. An interrupted
        # repair has already quarantined that file, so a missing artifact in a
        # resumable state has no current bytes to compare; the quarantine keeps them.
        expected = str(expect_sha256).strip().lower()
        comparable = actual["exists"] or job["status"] == "COMPLETED"
        if comparable and actual.get("sha256") != expected:
            raise NewWorkError(
                "REPAIR_ARTIFACT_SHA_MISMATCH",
                f"current bytes of {artifact_id} are {actual.get('sha256')}, not the "
                f"expected invalid sha256 {expected}")

    receipt: dict[str, Any] | None = None
    receipt_path = scope.path("receipt.json")
    if receipt_path.is_file():
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            receipt = None

    before_snapshot = _snapshot_paths(_repair_watch_paths(ws, payload), scope.root)
    before = {
        "job": {key: job.get(key) for key in
                ("status", "stage", "job_revision", "retries", "failure_code",
                 "failure_message", "cost_usd", "allow_paid_apis", "output_mp4",
                 "output_sha256", "runner_token", "lease_until")},
        "artifact": item,
        "master": _path_state(Path(job["output_mp4"])) if job.get("output_mp4")
        else {"exists": False},
        "delivery_verdict": (job.get("artifacts") or {}).get("delivery_verdict"),
        "blender_result_shots": _blender_result_shots(ws),
        "frames": _frames_evidence(ws),
        "paid_receipts": _paid_receipt_count(scope.root),
    }
    status = str(job["status"])
    live = auto_producer.lease_live(job.get("lease_until"))
    started = time.monotonic()
    if status == "RUNNING" and live:
        raise NewWorkError(
            "REPAIR_LEASE_HELD",
            f"job {job_id} is RUNNING with a live lease until {job.get('lease_until')}; "
            "wait for the runner to release it or for the lease to expire")
    if status == "COMPLETED":
        if not invalid:
            raise NewWorkError(
                "REPAIR_NOT_NEEDED",
                f"artifact {artifact_id} matches its recorded sha256 {recorded}; "
                "nothing to repair")
        rejected = auto_producer.artifact_action(
            scope.root, job_id, action="reject", artifact_id=artifact_id,
            expected_revision=int(item["revision"]))
        start = {"mode": "reject_recompute",
                 "artifact_revision": int(item["revision"]),
                 "stale_stages": rejected.get("stale_stages"),
                 "status_after_reject": rejected.get("status"),
                 "stage_after_reject": rejected.get("stage")}
    elif status in ("QUEUED", "FAILED", "RUNNING"):
        if not invalid and not item.get("rejected"):
            raise NewWorkError(
                "REPAIR_NOT_NEEDED",
                f"job {job_id} is {status} but artifact {artifact_id} is valid and not "
                "rejected; nothing to repair")
        start = {"mode": "resume", "prior_status": status, "prior_stage": job["stage"],
                 "stale_stages": payload.get("stale_stages")}
    else:
        raise NewWorkError(
            "REPAIR_STATE_UNSUPPORTED",
            f"job {job_id} is {status}; a local repair needs COMPLETED, QUEUED, FAILED "
            "or an expired RUNNING state")

    recorder = StageRecorder(
        scope, relative="evidence/repair-" + artifact_id.replace(":", "-") + "-stages.json")
    if executors is not None:
        # Programmatic callers may inject executors; record them the same way so the
        # repair evidence always names the stages that actually ran.
        executors = {name: _recorded_executor(name, executor, recorder)
                     for name, executor in executors.items()}
        executor_evidence: dict[str, Any] = {"injected": True}
    else:
        executors, executor_evidence = _repair_executors(scope, job, stage, shot, recorder,
                                                         receipt)
    result = auto_producer.run_job(
        scope.root, job_id, executors=executors,
        formal_db_path=scope.path("formal-queue-absent.sqlite3"),
        allow_resume_running=True)
    elapsed = round(time.monotonic() - started, 3)
    if result.get("status") != "COMPLETED":
        raise NewWorkError(
            "REPAIR_FAILED",
            f"repair did not complete: status={result.get('status')} "
            f"stage={result.get('stage')} code={result.get('failure_code')} "
            f"message={result.get('failure_message')}",
            details={"job": {key: result.get(key) for key in
                             ("job_id", "status", "stage", "failure_code",
                              "failure_message", "minimal_fix")}})
    auto_producer.verify_completed_delivery(scope.root, job_id)
    final_job = auto_producer.get_job(scope.root, job_id)
    if final_job is None:
        raise NewWorkError("REPAIR_JOB_MISSING", f"job {job_id} disappeared after repair")
    final_payload = auto_producer.list_artifacts(scope.root, job_id)
    final_item = next((entry for entry in final_payload.get("artifacts") or []
                       if entry.get("artifact_id") == artifact_id), None)
    if final_item is None or not final_item.get("exists"):
        raise NewWorkError("REPAIR_ARTIFACT_INVALID",
                           f"repaired artifact {artifact_id} is missing after the run")
    repaired_sha = _sha256_file(Path(final_item["path"]))
    if repaired_sha != final_item.get("sha256"):
        raise NewWorkError(
            "REPAIR_ARTIFACT_INVALID",
            f"repaired artifact {artifact_id} bytes {repaired_sha} do not match its "
            f"recorded sha256 {final_item.get('sha256')}")

    after_snapshot = _snapshot_paths(_repair_watch_paths(ws, final_payload), scope.root)
    diff = _snapshot_diff(before_snapshot, after_snapshot)
    master_path = Path(final_job["output_mp4"]) if final_job.get("output_mp4") else None
    workspace_relative = ws.resolve().relative_to(scope.root).as_posix()
    allowed = {Path(item["path"]).resolve().relative_to(scope.root).as_posix(),
               workspace_relative + "/delivery/delivery-receipt.json"}
    if master_path is not None and master_path.is_file():
        allowed.add(master_path.resolve().relative_to(scope.root).as_posix())
    plugin_stage_prefix = workspace_relative + "/plugin-stages/clips/"
    unexpected = [path for path in diff["content_changed"] + diff["rewritten"]
                  if path not in allowed and not path.startswith(plugin_stage_prefix)]
    if unexpected:
        raise NewWorkError(
            "REPAIR_SCOPE_VIOLATION",
            "repair changed files outside the repaired artifact and its downstream: "
            + ", ".join(sorted(unexpected)),
            details={"unexpected": sorted(unexpected)})

    stage_index = auto_producer.STAGE_INDEX[stage]
    upstream = [entry for entry in payload.get("artifacts") or []
                if auto_producer.STAGE_INDEX[entry["stage"]] < stage_index]
    upstream_rows: list[dict[str, Any]] = []
    for entry in upstream:
        relative = Path(entry["path"]).resolve().relative_to(scope.root).as_posix()
        old = before_snapshot.get(relative) or {"exists": False}
        new = after_snapshot.get(relative) or {"exists": False}
        unchanged = old.get("sha256") == new.get("sha256") and old.get("exists") == new.get("exists")
        if not unchanged:
            raise NewWorkError(
                "REPAIR_SCOPE_VIOLATION",
                f"accepted upstream artifact {entry['artifact_id']} changed during repair")
        upstream_rows.append({"artifact_id": entry["artifact_id"], "stage": entry["stage"],
                              "sha256": old.get("sha256"),
                              "mtime_unchanged": old.get("mtime_ns") == new.get("mtime_ns")})

    executed: list[str] = []
    for record in recorder.stages:
        if record["stage"] not in executed:
            executed.append(record["stage"])
    expected_stages = [name for name in auto_producer.STAGES[stage_index:]
                       if name not in ("INIT", "DONE")]
    not_executed = [name for name in auto_producer.STAGES[1:-1] if name not in executed]
    quarantine_dir = ws / "rejected-artifacts"
    quarantine = []
    if quarantine_dir.is_dir():
        prefix = artifact_id.replace(":", "-")
        for path in sorted(quarantine_dir.glob(prefix + "-*")):
            if path.is_file():
                quarantine.append({"path": str(path), "sha256": _sha256_file(path),
                                   "bytes": path.stat().st_size})
    after = {
        "job": {key: final_job.get(key) for key in
                ("status", "stage", "job_revision", "retries", "failure_code",
                 "failure_message", "cost_usd", "allow_paid_apis", "output_mp4",
                 "output_sha256", "runner_token", "lease_until")},
        "artifact": final_item,
        "master": _path_state(master_path) if master_path is not None else {"exists": False},
        "delivery_verdict": (final_job.get("artifacts") or {}).get("delivery_verdict"),
        "blender_result_shots": _blender_result_shots(ws),
        "frames": _frames_evidence(ws),
        "paid_receipts": _paid_receipt_count(scope.root),
    }
    executed_evidence = [{"stage": record.get("stage"), "executor": record.get("executor"),
                          "plugin": record.get("plugin"),
                          "elapsed_s": record.get("elapsed_s"),
                          "artifacts": record.get("artifacts")}
                         for record in recorder.stages]
    evidence = {
        "schema": REPAIR_SCHEMA,
        "generated_at": _now(),
        "run_dir": str(scope.root),
        "job_id": job_id,
        "artifact": artifact_id,
        "stage": stage,
        "shot": shot,
        "start": start,
        "before": before,
        "after": after,
        "repair": {"elapsed_s": elapsed,
                   "repaired_sha256": repaired_sha,
                   "recorded_sha256_matched": repaired_sha == final_item.get("sha256"),
                   "quarantine": quarantine,
                   "executors": executor_evidence,
                   "expected_stages": expected_stages,
                   "stages_executed": executed,
                   "stages_not_executed": not_executed,
                   "stage_records": executed_evidence,
                   "upstream_artifacts": upstream_rows},
        "diff": {"content_changed": diff["content_changed"],
                 "rewritten": diff["rewritten"],
                 "unchanged_count": len(diff["unchanged"]),
                 "rows": diff["rows"]},
        "master": {"before_sha256": (job.get("artifacts") or {}).get("output_sha256"),
                   "after_sha256": final_job.get("output_sha256"),
                   "same_sha256": ((job.get("artifacts") or {}).get("output_sha256")
                                   == final_job.get("output_sha256"))},
        "delivery_verdict": after["delivery_verdict"],
        "formal_completed_verification": "PASS",
        "credits": {"paid_receipts_before": before["paid_receipts"],
                    "paid_receipts_after": after["paid_receipts"],
                    "cost_usd_before": float(job.get("cost_usd") or 0.0),
                    "cost_usd_after": float(final_job.get("cost_usd") or 0.0),
                    "allow_paid_apis": bool(job.get("allow_paid_apis")),
                    "provider_calls": 0, "paid_calls": 0,
                    "comfy_used": False, "llama_cpp_used": False},
        "job_revision": {"before": job.get("job_revision"),
                         "after": final_job.get("job_revision")},
    }
    evidence_path = scope.write_json(
        "evidence/repair-" + artifact_id.replace(":", "-") + ".json", evidence)
    return {"ok": True, "evidence_path": str(evidence_path), "evidence": evidence,
            "job": final_job}


# ---------------------------------------------------------------------------
# Dev-time story generation through the installed agent.external-cli plugin
# ---------------------------------------------------------------------------

STORY_PROMPT = """你是短篇故事編劇。寫一個原創、2-{shots} 鏡的短劇故事，主角是主角。
只輸出一個 JSON 物件，不要程式碼圍籬或說明。結構：
{{"schema": "ls5-new-work-story/1", "title": "...", "mode": "custom_story",
 "source": {{"kind": "dev-cli-generated", "generator": "{generator}"}},
 "characters": {{"C01": {{"name": "主角", "role": "...", "gender": "..."}},
                "C02": {{"name": "...", "role": "...", "gender": "..."}}}},
 "settings": {{"place": "...", "time": "...", "weather": "..."}},
 "style": {{"id": "...", "title": "...", "palette": "...", "framing": "...",
           "light_direction": "...", "lens_mm": [35, 50], "moves": ["locked"],
           "light_kelvin": [3800, 4800], "cut_ms": [2300, 8000]}},
 "shots": [{{"shot": 1, "beat": "...", "purpose": "...", "framing": "...",
            "lighting": "...", "kelvin": 4300, "move": "locked", "lens_mm": 35}}],
 "dialogue": [{{"shot": 1, "speaker": "C01", "text": "主角的台詞（<=12字）",
              "text_en": "One line", "text_zh_compact": "字幕（<=12字）"}}]}}
要求：主角的一個小決定是整個故事的原因；2-3 鏡；每鏡 1-2 句對白；台詞自然口語，
zh 字幕每行 <=12 字，text_en 非空；角色與場景具體。"""


def _extract_json_object(text: str) -> Any:
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise NewWorkError("STORY_GENERATION_FAILED",
                           "story generation output contains no JSON object")
    try:
        return json.loads(text[start:end + 1])
    except ValueError as exc:
        raise NewWorkError("STORY_GENERATION_FAILED",
                           f"story generation output is not valid JSON: {exc}") from exc


def generate_story_via_plugin(data_dir: Path, *, cli: str = "claude",
                              generator: str | None = None, shots: int = 2,
                              timeout_s: int = 150) -> dict[str, Any]:
    """Dev-time only: one-shot story generation through agent.external-cli.

    This is the user-authorised development-time creative input path, never a production
    stage: run_pipeline never calls it and no master byte comes from it.
    """
    if not STORY_SHOTS_MIN <= shots <= STORY_SHOTS_MAX:
        raise NewWorkError("STORY_INVALID", f"shots must be {STORY_SHOTS_MIN}-{STORY_SHOTS_MAX}")
    capability, plugin_id = "agent.external_cli", "agent.external-cli"
    try:
        selected = plugin_registry.select_plugin(data_dir, capability)
    except (plugin_registry.PluginError, OSError):
        selected = None
    if selected is None or selected["id"] != plugin_id:
        raise NewWorkError("PLUGIN_UNAVAILABLE",
                           f"{plugin_id} is not installed in {data_dir}")
    manifest = plugin_registry.installed_manifest(data_dir, plugin_id)
    properties = ((manifest.get("settings") or {}).get("schema") or {}).get("properties") or {}
    settings: dict[str, Any] = {}
    if "max_stdout_chars" in properties:
        settings["max_stdout_chars"] = 8000
    if "timeout_s" in properties:
        settings["timeout_s"] = min(int(timeout_s), 150)
    if settings:
        try:
            plugin_registry.configure(data_dir, plugin_id, settings)
        except plugin_registry.PluginError:
            pass
    generator = generator or f"agent.external-cli:{cli}"
    prompt = STORY_PROMPT.format(shots=shots, generator=generator)
    outcome = plugin_dispatch.dispatch(
        data_dir, capability, {"op": "run", "cli": cli, "prompt": prompt},
        _fallback_forbidden("STORY", f"{plugin_id} unavailable"))
    reply = outcome.get("result") if isinstance(outcome.get("result"), dict) else {}
    if outcome.get("via") != "plugin" or reply.get("ok") is not True:
        raise NewWorkError(
            "STORY_GENERATION_FAILED",
            f"{cli} story generation failed: "
            f"{reply.get('error') or reply.get('stderr_tail') or reply}")
    spec = validate_story_spec(_extract_json_object(str(reply.get("stdout_tail") or "")))
    spec["source"] = {
        **spec.get("source", {}),
        "kind": "dev-cli-generated",
        "generator": generator,
        "cli": cli,
        "generated_at": _now(),
        "receipt": reply.get("receipt"),
        "stdout_sha256": hashlib.sha256(
            str(reply.get("stdout_tail") or "").encode("utf-8")).hexdigest(),
        "note": "development-time creative input; not production autonomy",
    }
    return spec


# ---------------------------------------------------------------------------
# Production story generation through the installed Studio writing-assistance path
# ---------------------------------------------------------------------------

def default_story_brief(moment: datetime | None = None) -> str:
    """Deterministic daily brief; the date keeps each day's payload digest new."""
    moment = moment or datetime.now(LOCAL_TIMEZONE)
    theme = PROVIDER_STORY_THEMES[moment.date().toordinal() % len(PROVIDER_STORY_THEMES)]
    return f"{moment.date().isoformat()}，主題：{theme}"


def build_provider_story_instruction(brief: str, shots: int = 2) -> str:
    """Traditional-Chinese instruction for one strict JSON story spec.

    The model is asked only for the creative fields (title/characters/settings/shots/
    dialogue). The envelope fields (schema/mode/source) are injected from the real
    writing-assistance receipt after parsing, so the model cannot fabricate provenance.
    """
    if not STORY_SHOTS_MIN <= shots <= STORY_SHOTS_MAX:
        raise NewWorkError("STORY_INVALID",
                           f"shots must be {STORY_SHOTS_MIN}-{STORY_SHOTS_MAX}")
    shot_rows = "、".join(
        f'{{"shot": {index}, "beat": "...", "blocking": "..."}}'
        for index in range(1, shots + 1))
    dialogue_rows = "、".join(
        f'{{"shot": {index}, "speaker": "C01", "text": "...", '
        '"text_en": "...", "text_zh_compact": "..."}'
        for index in range(1, shots + 1))
    instruction = (
        "你是繁體中文短劇編劇。寫一個原創短劇，主角是主角。\n"
        f"今天的主題：{str(brief).strip()}\n"
        "只輸出一個 strict JSON 物件，不要程式碼圍籬、不要說明、不要 Markdown。\n"
        '結構：{"title": "...", '
        '"characters": {"C01": {"name": "主角", "role": "..."}}, '
        '"settings": {"place": "...", "time": "..."}, '
        f'"shots": [{shot_rows}], '
        f'"dialogue": [{dialogue_rows}]}}\n'
        f"要求：共 {shots} 鏡；主角的一個小決定是整個故事的原因；每鏡最多 1 句對白；"
        "text_zh_compact 每行不超過 12 個字；text_en 是自然的英文一行；角色與場景具體；"
        "台詞口語自然；每個欄位都要有值；內容精簡（全部值合計不超過 350 個中文字）。"
    )
    if len(instruction) > PROVIDER_INSTRUCTION_MAX_CHARS:
        raise NewWorkError(
            "STORY_INVALID",
            "provider story instruction exceeds the writing-assistance "
            f"{PROVIDER_INSTRUCTION_MAX_CHARS}-char text limit; shorten --premise")
    return instruction


def _is_uuid4(value: Any) -> bool:
    try:
        return uuid.UUID(str(value)).version == 4
    except (AttributeError, TypeError, ValueError):
        return False


def provider_story_readiness(provider: str, settings: ProviderSettings, *,
                             brief: str | None = None,
                             shots: int = 2) -> dict[str, Any]:
    """One quote through the existing writing-assistance path; never calls a provider."""
    import shot_assist

    if provider not in PROVIDER_CHOICES:
        raise NewWorkError("PROVIDER_INVALID", f"provider must be one of {PROVIDER_CHOICES}")
    brief = brief or default_story_brief()
    instruction = build_provider_story_instruction(brief, shots)
    request = shot_assist.WritingQuote(provider=provider, target="story", text=instruction)
    quote = shot_assist.WritingAssistance(settings).quote(request)
    return {
        "schema": "ls5-creative-provider-readiness/1",
        "provider": provider,
        "brief": brief,
        "instruction_sha256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
        "quote": quote,
    }


def isolate_provider_settings(source_db: Path | str,
                              run_dir: Path) -> tuple[ProviderSettings, dict[str, Any]]:
    """Copy only the Studio provider tables into the run dir from a read-only source.

    The formal data dir is never written: the source DB is opened mode=ro and only
    provider_settings_v1/provider_preferences_v1 are copied. The DPAPI-protected key blob
    is copied verbatim (same Windows user), so the existing unprotect_key/budget/usage
    handling in shot_assist.WritingAssistance is reused unchanged. The isolated DB keeps
    the writing_assistance_v1 operation log and usage receipts inside the run dir.
    """
    source = Path(source_db).resolve()
    if not source.is_file():
        raise NewWorkError(
            "PROVIDER_SETTINGS_MISSING",
            f"Studio provider settings DB not found: {source}. Pass --provider-db "
            r"<Studio data dir>\receipts.sqlite3")
    scope = RunScope(run_dir)
    target = scope.path("provider", "provider-settings.sqlite3")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        sqlite3.connect(str(target)).close()  # ProviderSettings opens the DB mode=rw
    try:
        with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as source_connection:
            settings_row = source_connection.execute(
                "SELECT revision, language FROM provider_settings_v1 WHERE id=1").fetchone()
            rows = source_connection.execute(
                "SELECT provider, enabled, max_cost, protected_key "
                "FROM provider_preferences_v1").fetchall()
    except sqlite3.Error as exc:
        raise NewWorkError(
            "PROVIDER_SETTINGS_UNREADABLE",
            f"cannot read Studio provider settings from {source}: {exc}") from exc
    settings = ProviderSettings(target.absolute().as_uri())
    with closing(settings.connect()) as db, db:
        db.execute("UPDATE provider_settings_v1 SET revision=?, language=? WHERE id=1",
                   settings_row or (0, None))
        db.executemany(
            "INSERT OR REPLACE INTO provider_preferences_v1"
            " (provider, enabled, max_cost, protected_key) VALUES (?, ?, ?, ?)", rows)
    evidence = {
        "schema": "ls5-creative-provider-settings/1",
        "source_db": str(source),
        "source_access": "read-only (mode=ro); formal data dir not written",
        "isolated_db": str(target),
        "revision": (settings_row or (0, None))[0],
        "providers": {
            str(provider): {"enabled": bool(enabled), "max_cost": int(max_cost),
                            "key_configured": protected_key is not None}
            for provider, enabled, max_cost, protected_key in rows},
    }
    return settings, evidence


def _forget_unknown_assistance(assist: Any, request: Any) -> None:
    """Clear this payload's local UNKNOWN placeholders so submit retransmits exactly once.

    The run-local provider DB is an isolated copy of the Studio settings; the formal
    receipts DB is untouched. This does not bypass the provider key/budget handling - it
    only lets the existing submit path make the one bounded retransmission for UNKNOWN.
    """
    import shot_assist

    model, payload, _estimate = shot_assist.writing_parameters(request)
    digest = shot_assist.writing_digest(request.provider, model, payload)
    with closing(assist.settings.connect()) as db, db:
        db.execute("DELETE FROM writing_assistance_v1 WHERE payload_sha256=? "
                   "AND json_extract(receipt, '$.status')='UNKNOWN'", (digest,))


def _blocked_message(provider: str, quote: dict[str, Any]) -> str:
    reason = str(quote.get("reason") or "UNKNOWN")
    return (f"CREATIVE 阻塞：provider={provider} 無法執行 writing-assistance"
            f"（status=BLOCKED，reason={reason}，估算 "
            f"{quote.get('estimated_cost_cents')} 分／上限 {quote.get('max_cost_cents')} 分）。"
            f"未產生故事，未送出 provider 請求。{PROVIDER_BLOCKED_HELP}")


def _provider_failure_message(provider: str, result: dict[str, Any]) -> str:
    reason = str(result.get("reason") or "UNKNOWN")
    detail = PROVIDER_REASON_HELP.get(reason, f"provider 回應狀態 {reason}")
    return (f"CREATIVE provider 失敗：provider={provider}，{detail}。未產生故事。"
            "請在 Studio「服務設定」核對金鑰、計費與模型權限後再重試；"
            "本工具不重試失效金鑰、不提高 max_cost，也不用 agent.external-cli 或假造故事。")


def _provider_story_source(provider: str, result: dict[str, Any], *,
                           instruction: str, attempts: int) -> dict[str, Any]:
    """The creative_source recorded in the staged spec and the production receipt."""
    return {
        "kind": LOCAL_SOURCE_KIND if provider == LOCAL_PROVIDER else PROVIDER_SOURCE_KIND,
        "provider": provider,
        "model": str(result.get("model") or ""),
        "usage": result.get("usage"),
        "estimated_cost_cents": int(result.get("estimated_cost_cents") or 0),
        "response_id": result.get("response_id"),
        "request_id": result.get("request_id"),
        "operation_id": str(result.get("operation_id") or ""),
        "attempts": int(attempts),
        "share_text": True,
        "generated_at": _now(),
        "instruction_sha256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
        "path": "shot_assist.WritingAssistance with Studio provider settings",
        "note": "production creative text through the authorised provider path; not a "
                "development-time CLI draft",
    }


def generate_story_via_provider(provider: str, run_dir: Path, *,
                                provider_db: Path | str | None = None,
                                brief: str | None = None, shots: int = 2,
                                moment: datetime | None = None,
                                settings: ProviderSettings | None = None) -> dict[str, Any]:
    """Generate one story spec through shot_assist.WritingAssistance (no new client).

    quote -> submit (UUID4 operation id, share_text=True) through the existing instance,
    which keeps the DPAPI key, max_cost cap and writing_assistance_v1 receipts. Statuses:
    READY/DRAFT -> accept; BLOCKED/FAILED/CONFLICT -> fail closed; UNKNOWN -> exactly one
    bounded retransmission. The formal data dir is never written; the story spec is only
    returned and the provider evidence is written inside the run dir.
    """
    import shot_assist

    if provider not in PROVIDER_CHOICES:
        raise NewWorkError("PROVIDER_INVALID", f"provider must be one of {PROVIDER_CHOICES}")
    if not STORY_SHOTS_MIN <= shots <= STORY_SHOTS_MAX:
        raise NewWorkError("STORY_INVALID",
                           f"shots must be {STORY_SHOTS_MIN}-{STORY_SHOTS_MAX}")
    moment = moment or datetime.now(LOCAL_TIMEZONE)
    brief = brief or default_story_brief(moment)
    instruction = build_provider_story_instruction(brief, shots)
    scope = RunScope(run_dir)
    if settings is None:
        settings, settings_evidence = isolate_provider_settings(
            provider_db or DEFAULT_PROVIDER_DB, run_dir)
    else:
        settings_evidence = {"source": "caller-provided isolated provider settings"}
    assist = shot_assist.WritingAssistance(settings)
    request = shot_assist.WritingQuote(provider=provider, target="story", text=instruction)
    evidence: dict[str, Any] = {
        "schema": "ls5-creative-provider/1",
        "provider": provider,
        "brief": brief,
        "shots": shots,
        "instruction_sha256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
        "settings": settings_evidence,
    }

    def fail(code: str, message: str, details: dict[str, Any]) -> None:
        evidence["failure"] = {"code": code, "message": message, **details}
        scope.write_json("evidence/provider-generation.json", evidence)
        raise NewWorkError(code, message, details=details)

    quote = assist.quote(request)
    evidence["quote"] = quote
    status = str(quote.get("status") or "")
    attempts = 0
    operation: Any = None
    if status == "DRAFT":
        result = quote
    else:
        if status == "UNKNOWN":
            if provider == LOCAL_PROVIDER:
                fail("CREATIVE_PROVIDER_UNKNOWN", "本機模型操作狀態未知，必須先對帳；未重送。",
                     {"quote": quote, "operation_id": quote.get("operation_id")})
            _forget_unknown_assistance(assist, request)
            operation = quote.get("operation_id")
        elif status == "BLOCKED":
            fail("CREATIVE_BLOCKED", _blocked_message(provider, quote),
                 {"quote": quote, "settings": settings_evidence})
        elif status != "READY":
            fail("CREATIVE_PROVIDER_UNKNOWN",
                 f"CREATIVE provider 回應狀態不明（quote status={status!r}）。未產生故事。",
                 {"quote": quote})
        operation = str(operation) if _is_uuid4(operation) else str(uuid.uuid4())
        result = None
        for attempt in range(1, PROVIDER_UNKNOWN_RETRY_LIMIT + 2):
            result = assist.submit(shot_assist.WritingInput(
                provider=provider, target="story", text=instruction,
                operation_id=uuid.UUID(str(operation)), share_text=True))
            attempts = attempt
            evidence["submit"] = result
            if result.get("status") != "UNKNOWN":
                break
            if provider == LOCAL_PROVIDER:
                break
            if attempt <= PROVIDER_UNKNOWN_RETRY_LIMIT:
                _forget_unknown_assistance(assist, request)
        status = str((result or {}).get("status") or "UNKNOWN")
        if status == "UNKNOWN":
            if provider == LOCAL_PROVIDER:
                fail("CREATIVE_PROVIDER_UNKNOWN", "本機模型操作狀態未知，必須先對帳；未重送。",
                     {"receipt": result, "operation_id": operation})
            fail("CREATIVE_PROVIDER_UNKNOWN",
                 f"CREATIVE provider 回應未知（operation_id={operation}），已做 "
                 f"{PROVIDER_UNKNOWN_RETRY_LIMIT} 次有界重試仍未知。未產生故事；不要盲目重送，"
                 "請先到 Studio 核對該 operation 的收據，或稍後以同一 brief 重跑。",
                 {"receipt": result, "operation_id": operation})
        if status == "BLOCKED":
            fail("CREATIVE_BLOCKED", _blocked_message(provider, result), {"receipt": result})
        if status == "FAILED":
            fail("CREATIVE_PROVIDER_FAILED", _provider_failure_message(provider, result),
                 {"receipt": result})
        if status != "DRAFT":
            fail("CREATIVE_PROVIDER_CONFLICT" if status == "CONFLICT"
                 else "CREATIVE_PROVIDER_UNKNOWN",
                 f"CREATIVE provider 無法完成（status={status}）。未產生故事。",
                 {"receipt": result})
    if result.get("status") != "DRAFT" or not result.get("text"):
        fail("CREATIVE_PROVIDER_FAILED",
             "CREATIVE provider 沒有回傳可用的故事草稿（status=%r）。未產生故事。"
             % (result.get("status"),), {"receipt": result})
    text = str(result.get("text") or "")
    try:
        raw = _extract_json_object(text)
    except NewWorkError as exc:
        fail("CREATIVE_PROVIDER_INVALID_JSON",
             f"CREATIVE provider 草稿不是有效 JSON，已拒絕，未產生故事：{exc}",
             {"receipt": {key: result.get(key) for key in
                          ("status", "reason", "operation_id", "response_id", "request_id")},
              "draft_chars": len(text)})
    spec = dict(raw) if isinstance(raw, dict) else {}
    spec["schema"] = STORY_SCHEMA
    spec["mode"] = "custom_story"
    spec["source"] = _provider_story_source(provider, result, instruction=instruction,
                                            attempts=attempts)
    try:
        spec = validate_story_spec(spec)
    except NewWorkError as exc:
        fail("CREATIVE_PROVIDER_INVALID_STORY",
             f"CREATIVE provider 草稿未通過故事規格驗證，已拒絕，未產生故事：{exc}",
             {"receipt": {key: result.get(key) for key in
                          ("status", "operation_id", "response_id")},
              "validation": exc.as_dict()})
    evidence["story"] = {"title": spec["title"], "shots": len(spec["shots"]),
                         "dialogue_lines": len(spec["dialogue"]),
                         "source": spec["source"]}
    scope.write_json("evidence/provider-generation.json", evidence)
    return spec


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _print(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _add_series_arguments(parser: argparse.ArgumentParser) -> None:
    """Series continuity + reuse options shared by the story and run commands."""
    parser.add_argument("--series", default=None,
                        help="series id: run the pre-generation anti-formula/continuity gate")
    parser.add_argument("--state-root", type=Path, default=None,
                        help=f"series state root (default {series_state.DEFAULT_STATE_ROOT}); "
                             "never the formal data root")
    parser.add_argument("--reuse-from", default=None, metavar="WORK_ID",
                        help="reuse the accepted style profile + voice of this prior work")
    parser.add_argument("--allow-similar", action="store_true",
                        help="record an explicit override instead of blocking anti-formula")
    parser.add_argument("--similarity-threshold", type=float, default=None,
                        help="dialogue+action n-gram similarity threshold (0..1; default "
                             "from the series state)")
    parser.add_argument("--allow-new-character", action="append", default=[],
                        metavar="NAME",
                        help="accept this new series character intentionally (repeatable)")


def _series_cli_options(args: argparse.Namespace) -> dict[str, Any]:
    return {"state_root": args.state_root, "reuse_from": args.reuse_from,
            "allow_similar": args.allow_similar,
            "similarity_threshold": args.similarity_threshold,
            "intentional_new_characters": args.allow_new_character}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    story = sub.add_parser("story", help="validate + stage a story spec and director card")
    story.add_argument("--run-dir", required=True, type=Path)
    source = story.add_mutually_exclusive_group()
    source.add_argument("--spec", type=Path, help="story spec JSON authored at dev time")
    source.add_argument("--generate", action="store_true",
                        help="dev-time: generate the story via agent.external-cli plugin")
    source.add_argument("--generate-provider", choices=PROVIDER_CHOICES, default=None,
                        metavar="{openai,gemini}",
                        help="production: generate the story through the installed Studio "
                             "writing-assistance provider path (needs a valid key + max_cost)")
    story.add_argument("--cli", default="claude", help="external CLI for --generate")
    story.add_argument("--provider-db", type=Path, default=None,
                       help=f"Studio receipts.sqlite3 with provider settings "
                            f"(default: {DEFAULT_PROVIDER_DB}); opened read-only and copied "
                            "into <run>/provider/")
    story.add_argument("--premise", default=None,
                       help="Traditional-Chinese story brief for --generate-provider "
                            "(default: deterministic daily theme)")
    story.add_argument("--plugins-from", type=Path, default=None,
                       help="installed plugin registry copied read-only into the run dir")
    story.add_argument("--content-from", type=Path, default=None,
                       help="installed registry root for L0/L1 content packs (default: the "
                            "run dir's bootstrapped plugins, else the formal read-only source)")
    story.add_argument("--require-content", action="store_true",
                       help="fail closed unless an installed data pack supplies the story style")
    story.add_argument("--shots", type=int, default=2)
    _add_series_arguments(story)

    run = sub.add_parser("run", help="run the formal pipeline for a staged story")
    run.add_argument("--run-dir", required=True, type=Path)
    run.add_argument("--story", type=Path, default=None,
                     help="stage this story spec before running")
    run.add_argument("--plugins-from", type=Path, default=None,
                     help="installed plugin registry copied read-only into the run dir")
    run.add_argument("--content-from", type=Path, default=None,
                     help="installed registry root for L0/L1 content packs (default: the "
                          "run dir's bootstrapped plugins, else the formal read-only source)")
    run.add_argument("--require-content", action="store_true",
                     help="fail closed unless an installed data pack supplies the story style")
    run.add_argument("--job-id", default=None)
    run.add_argument("--voice-device", default=None, choices=("cuda", "cpu"))
    run.add_argument("--voice-timesteps", type=int, default=None)
    run.add_argument("--title", default=None)
    music_source = run.add_mutually_exclusive_group()
    music_source.add_argument(
        "--music-bed", type=Path, default=None, metavar="WAV",
        help="locally generated music bed WAV mixed under the dialogue with voice-keyed "
             "sidechain ducking; a sibling manifest.json records asset sha256/license/"
             "model provenance")
    music_source.add_argument(
        "--music-from-series", action="store_true",
        help="reuse the music bed recorded by the series' last accepted work (--series)")
    run.add_argument(
        "--music-gain-db", type=float, default=None,
        help=f"music bed gain before ducking (default "
             f"{series_music.DEFAULT_MUSIC_GAIN_DB:g} dB; range -60..0)")
    _add_series_arguments(run)

    repair = sub.add_parser(
        "repair",
        help="repair one invalid/failed artifact locally: recompute that stage + downstream "
             "only, keep every accepted upstream artifact and the lock/CAS cascade")
    repair.add_argument("--run-dir", required=True, type=Path)
    repair.add_argument("--artifact", required=True,
                        help="artifact id from list_artifacts, e.g. CLIPS:shot-02")
    repair.add_argument("--expect-sha256", default=None,
                        help="exact sha256 of the invalid bytes observed before repair; "
                             "the command refuses when the current bytes differ")

    args = parser.parse_args(argv)
    try:
        if args.command == "story":
            series_options = {"series": args.series, **_series_cli_options(args)}
            check: dict[str, Any] | None = None
            if args.generate_provider:
                if args.plugins_from is not None:
                    bootstrap_plugins(args.run_dir, args.plugins_from)
                spec = generate_story_via_provider(
                    args.generate_provider, args.run_dir,
                    provider_db=args.provider_db, brief=args.premise, shots=args.shots)
                spec, check = series_preflight(spec, **series_options)
                payload = stage_story(args.run_dir, spec=spec,
                                      content_from=args.content_from,
                                      require_content=args.require_content)
                payload["creative_source"] = spec["source"]
            elif args.generate:
                if args.plugins_from is not None:
                    bootstrap_plugins(args.run_dir, args.plugins_from)
                spec = generate_story_via_plugin(args.run_dir, cli=args.cli,
                                                 shots=args.shots)
                spec, check = series_preflight(spec, **series_options)
                payload = stage_story(args.run_dir, spec=spec,
                                      content_from=args.content_from,
                                      require_content=args.require_content)
            else:
                if args.spec is None:
                    raise NewWorkError("STORY_MISSING",
                                       "story needs --spec, --generate or --generate-provider")
                spec = load_story_file(args.spec)
                spec, check = series_preflight(spec, **series_options)
                payload = stage_story(args.run_dir, spec=spec,
                                      content_from=args.content_from,
                                      require_content=args.require_content)
            if check is not None:
                RunScope(args.run_dir).write_json(SERIES_CHECK_RELATIVE, check)
                payload["series"] = check
            _print({"ok": True, **payload})
            return 0
        if args.command == "run":
            if args.plugins_from is not None:
                bootstrap_plugins(args.run_dir, args.plugins_from)
            result = run_pipeline(args.run_dir, story_spec_path=args.story,
                                  content_from=args.content_from,
                                  require_content=args.require_content,
                                  job_id=args.job_id, voice_device=args.voice_device,
                                  voice_timesteps=args.voice_timesteps, title=args.title,
                                  music_bed=args.music_bed,
                                  music_gain_db=args.music_gain_db,
                                  music_from_series=args.music_from_series,
                                  **{"series": args.series, **_series_cli_options(args)})
            receipt = result["receipt"]
            master = receipt.get("master") or {}
            series_summary = None
            if receipt.get("series"):
                block = receipt["series"]
                series_summary = {
                    "series": block.get("series"), "ok": block.get("ok"),
                    "warnings": len(block.get("warnings") or []),
                    "override": block.get("override") is not None,
                    "reuse_from": block.get("reuse_source"),
                    "recorded": (block.get("record") or {}).get("work_id"),
                }
            _print({
                "ok": receipt["ok"],
                "receipt": result["receipt_path"],
                "job": {"job_id": receipt["job"]["job_id"], "status": receipt["job"]["status"],
                        "stage": receipt["job"]["stage"],
                        "failure_code": receipt["job"].get("failure_code"),
                        "failure_message": receipt["job"].get("failure_message")},
                "stages": [entry["stage"] for entry in receipt["stages"]["stages"]],
                "master": master.get("path"),
                "master_sha256": master.get("sha256"),
                "delivery_verdict": (master.get("delivery_verdict") or {}).get("ok"),
                "quality": (receipt.get("quality") or {}).get("anti_slop", {}).get("counts"),
                "shot_plan": ((receipt.get("quality") or {}).get("measurements") or {}).get("shot_plan"),
                "creative_ab": {stage: row.get("verdict") for stage, row in
                                ((receipt.get("quality") or {}).get("creative_ab") or {}).items()},
                "four_track": {name: row.get("status") for name, row in
                               (receipt.get("four_track") or {}).items() if name != "schema"},
                "series": series_summary,
                "blocked": receipt.get("blocked"),
            })
            return 0 if receipt["ok"] else 1
        if args.command == "repair":
            result = repair_run(args.run_dir, args.artifact,
                                expect_sha256=args.expect_sha256)
            evidence = result["evidence"]
            job = result["job"]
            _print({
                "ok": True,
                "job": {"job_id": job["job_id"], "status": job["status"],
                        "stage": job["stage"]},
                "artifact": evidence["artifact"],
                "repair_mode": evidence["start"]["mode"],
                "repaired_sha256": evidence["repair"]["repaired_sha256"],
                "stages_executed": evidence["repair"]["stages_executed"],
                "stages_not_executed": evidence["repair"]["stages_not_executed"],
                "upstream_artifacts_unchanged": len(evidence["repair"]["upstream_artifacts"]),
                "content_changed": evidence["diff"]["content_changed"],
                "master_before_sha256": evidence["master"]["before_sha256"],
                "master_after_sha256": evidence["master"]["after_sha256"],
                "delivery_verdict": (evidence["delivery_verdict"] or {}).get("ok"),
                "formal_completed_verification": evidence["formal_completed_verification"],
                "evidence": result["evidence_path"],
            })
            return 0
    except auto_producer.AutoStageError as exc:
        _print({"ok": False, "error": {"code": exc.reason_code, "message": exc.message}})
        return 2
    except NewWorkError as exc:
        _print({"ok": False, "error": exc.as_dict()})
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
