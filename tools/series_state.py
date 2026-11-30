r"""Deterministic per-series continuity state for LS5/new-work production.

One accepted new work is recorded under <state_root>/<series>/state.json. Before the
next story is staged or produced, the same state answers two questions without any
model call:

anti-formula    a new story is blocked when its title repeats a recorded work, its
                dialogue+action character n-gram similarity to a recorded work exceeds
                the threshold, or it reuses the immediately previous work's structural
                signature (shot count, dialogue count, opening/conflict/resolution motif
                buckets). --allow-similar records an explicit override instead.
continuity      series cast (known names/roles, unknown character, missing lead), props
                introduced by the previous work and now gone without mention, settings
                anchors and any stored series rules. Warnings go to the receipt/state;
                error-severity series rules block.

Reuse.  A work record keeps the accepted director-card style profile (palette, lens,
camera moves, lighting, cut range; compiled by production.creative_binding) and the
voice settings with their SHA-256, so --reuse-from <work id> can carry the look and
voice into the next story instead of restating them.

Write confinement.  The state root is caller supplied (default
<install-root>\.local\series-state) and must never resolve under the formal data root
<install-root>\data.  Only record writes; check and show are read-only.

Usage:
    python tools/series_state.py record --series S --run-dir R [--state-root ROOT]
    python tools/series_state.py check --series S --story story.json [--state-root ROOT]
                                          [--allow-similar] [--similarity-threshold F]
    python tools/series_state.py show --series S [--state-root ROOT]
    python tools/series_state.py rules --series S --file rules.json [--state-root ROOT]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

STATE_SCHEMA = "ls5-series-state/1"
WORK_SCHEMA = "ls5-series-work/1"
CHECK_SCHEMA = "ls5-series-check/1"
REUSE_SCHEMA = "ls5-series-reuse/1"
DEFAULT_STATE_ROOT = REPO_ROOT / ".local" / "series-state"
FORMAL_DATA_ROOT = REPO_ROOT / "data"
LOCAL_TIMEZONE = timezone(timedelta(hours=8))
NGRAM_SIZE = 3
DEFAULT_SIMILARITY_THRESHOLD = 0.5
MAX_STATE_BYTES = 32 * 1024 * 1024
SERIES_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
TEXT_CHARS = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
STYLE_FIELDS: tuple[str, ...] = (
    "id", "version", "title", "lens_mm", "moves", "light_kelvin", "cut_ms", "framing",
    "light_direction", "palette", "edit", "performance", "sound",
)
VOICE_FIELDS: tuple[str, ...] = ("device", "timesteps")
VOICE_DEFAULT = {"device": "cuda", "timesteps": 10}
RULE_KINDS = ("require_character", "require_prop", "forbid_keyword")
RULE_SEVERITIES = ("warning", "error")
ACTION_FIELDS = ("beat", "purpose", "blocking", "entry", "exit", "cut_reason")
PROP_FIELDS = ("beat", "blocking", "entry", "exit", "cut_reason")
# Props are recognised from the story text itself (declared props wins).  The lexicon is
# a deterministic surface-form table, not a model: a recorded prop is "introduced" by the
# first work whose text contains one of its terms.
PROP_LEXICON: dict[str, tuple[str, ...]] = {
    "bag": ("提袋", "塑膠袋", "袋子"),
    "bowl": ("碗",),
    "chopsticks": ("筷子",),
    "clock": ("時鐘", "時針"),
    "cup": ("茶杯", "杯子"),
    "key": ("鑰匙",),
    "lantern": ("燈籠",),
    "letter": ("信封", "信件"),
    "ladle": ("湯勺", "勺子"),
    "money": ("零錢", "一塊錢", "鈔票", "銅板", "錢"),
    "note": ("紙條", "便條", "字條"),
    "notebook": ("筆記本", "筆記"),
    "phone": ("手機", "螢幕"),
    "plant": ("盆栽",),
    "pot": ("湯鍋", "鍋"),
    "radio": ("收音機",),
    "raincoat": ("雨衣",),
    "stool": ("凳子", "板凳", "椅子"),
    "thermos": ("保溫瓶", "熱水瓶"),
    "ticket": ("車票", "月台票"),
    "towel": ("毛巾",),
    "umbrella": ("雨傘", "傘"),
}
# Motif buckets are the structural vocabulary of the new-work series: each term adds its
# bucket to a section signature.  A section with no match is unclassified and does not by
# itself prove formulaic repetition.
MOTIF_TERMS: dict[str, tuple[str, ...]] = {
    "customer": ("客人", "熟客", "顧客", "常客"),
    "delivery": ("外送", "送單", "訂單", "機車"),
    "family": ("阿嬤", "媽媽", "爸爸", "女兒", "兒子", "家人", "小孩"),
    "food": ("麵", "湯", "碗", "鍋", "煮", "吃", "飯", "菜", "餐", "筷子", "勺"),
    "gift": ("禮物", "紅包"),
    "lost": ("遺失", "撿到", "忘記", "忘了"),
    "money": ("錢", "一塊", "零錢", "銅板", "鈔票", "找零"),
    "neighbor": ("鄰居", "隔壁", "房東"),
    "night": ("夜", "深夜", "凌晨", "打烊", "收攤", "十一點"),
    "note": ("紙條", "便條", "字條"),
    "phone": ("手機", "電話", "螢幕"),
    "plant": ("盆栽", "花", "葉"),
    "power": ("停電", "跳電", "蠟燭"),
    "rain": ("雨", "下雨", "濕", "雷"),
    "stall": ("攤", "店", "騎樓"),
    "transit": ("公車", "捷運", "車票", "月台", "站牌"),
    "waiting": ("等", "等候", "排隊"),
}
_TERM_BUCKETS: dict[str, tuple[str, ...]] = {}
for _bucket, _terms in MOTIF_TERMS.items():
    for _term in _terms:
        _TERM_BUCKETS[_term] = (*_TERM_BUCKETS.get(_term, ()), _bucket)


class SeriesStateError(RuntimeError):
    """Fail-closed rejection of an unsafe state root, corrupt state or bad record."""

    def __init__(self, code: str, message: str, *,
                 details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self),
                **({"details": self.details} if self.details else {})}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def local_date(value: Any = None) -> str:
    """Taipei calendar date of an ISO timestamp (default: today)."""
    if value is None:
        return datetime.now(LOCAL_TIMEZONE).date().isoformat()
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            raise SeriesStateError("DATE_INVALID", f"not an ISO timestamp: {value!r}") from None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(LOCAL_TIMEZONE).date().isoformat()


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def sha256_file(path: Path | str) -> str:
    hasher = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def normalize_series_id(series: Any) -> str:
    text = str(series or "").strip()
    if SERIES_ID.fullmatch(text) is None:
        raise SeriesStateError("SERIES_ID_INVALID", f"invalid series id: {series!r}")
    return text


def resolve_state_root(root: Path | str | None = None) -> Path:
    """Resolve the caller-supplied state root; the formal data root is never writable."""
    target = Path(root if root is not None else DEFAULT_STATE_ROOT).expanduser().resolve()
    formal = FORMAL_DATA_ROOT.resolve()
    try:
        target.relative_to(formal)
    except ValueError:
        pass
    else:
        raise SeriesStateError(
            "STATE_ROOT_FORBIDDEN",
            f"series state must not live under the formal data root: {target}",
            details={"formal_data_root": str(formal)})
    return target


# ---------------------------------------------------------------------------
# Text normalisation, structural signature, n-gram similarity
# ---------------------------------------------------------------------------

def normalize_text(text: Any) -> str:
    """NFKC, lower case, CJK/ASCII alphanumerics only (punctuation-free n-gram key)."""
    folded = unicodedata.normalize("NFKC", str(text or "")).lower()
    return "".join(char for char in folded if TEXT_CHARS.fullmatch(char))


def _ngrams(text: str) -> frozenset[str]:
    if len(text) < NGRAM_SIZE:
        return frozenset([text]) if text else frozenset()
    return frozenset(text[index:index + NGRAM_SIZE]
                     for index in range(len(text) - NGRAM_SIZE + 1))


def similarity(left: str, right: str) -> float:
    """Jaccard similarity of character n-gram sets of two normalised corpora."""
    first, second = _ngrams(left), _ngrams(right)
    union = first | second
    if not union:
        return 0.0
    return round(len(first & second) / len(union), 6)


def buckets(text: Any) -> list[str]:
    normal = normalize_text(text)
    found = {bucket for term, names in _TERM_BUCKETS.items() if term in normal
             for bucket in names}
    return sorted(found)


def story_corpus(spec: dict[str, Any]) -> str:
    """Normalised dialogue+action corpus used for anti-formula n-gram comparison."""
    parts = [str(cue.get("text") or "") for cue in spec.get("dialogue") or []]
    for shot in spec.get("shots") or []:
        parts.extend(str(shot.get(key) or "") for key in ACTION_FIELDS)
    return normalize_text("".join(parts))


def structural_signature(spec: dict[str, Any]) -> dict[str, Any]:
    """Shot/dialogue counts plus opening/conflict/resolution motif buckets."""
    shots = spec.get("shots") or []
    dialogue = spec.get("dialogue") or []
    first = shots[0] if shots else {}
    last = shots[-1] if shots else {}
    first_number = first.get("shot", 1) if isinstance(first, dict) else 1
    last_number = last.get("shot", len(shots)) if isinstance(last, dict) else len(shots)
    opening = " ".join([*(str(first.get(key) or "") for key in ACTION_FIELDS
                          if key in ("beat", "purpose", "blocking", "entry")),
                        *(str(cue.get("text") or "") for cue in dialogue
                          if cue.get("shot") == first_number)])
    conflict = str(spec.get("conflict") or "")
    resolution = " ".join([*(str(last.get(key) or "") for key in ACTION_FIELDS
                             if key in ("beat", "purpose", "blocking", "exit", "cut_reason")),
                           *(str(cue.get("text") or "") for cue in dialogue
                             if cue.get("shot") == last_number)])
    return {
        "shot_count": len(shots),
        "dialogue_count": len(dialogue),
        "opening_buckets": buckets(opening),
        "conflict_buckets": buckets(conflict),
        "resolution_buckets": buckets(resolution),
    }


def _signature_key(signature: dict[str, Any]) -> bytes:
    return canonical({
        "shot_count": signature.get("shot_count"),
        "dialogue_count": signature.get("dialogue_count"),
        "opening_buckets": signature.get("opening_buckets"),
        "conflict_buckets": signature.get("conflict_buckets"),
        "resolution_buckets": signature.get("resolution_buckets"),
    })


def _signature_classified(signature: dict[str, Any]) -> bool:
    return any(signature.get(key) for key in
               ("opening_buckets", "conflict_buckets", "resolution_buckets"))


# ---------------------------------------------------------------------------
# Story extraction (cast, props, settings, record)
# ---------------------------------------------------------------------------

def story_cast(spec: dict[str, Any]) -> dict[str, dict[str, str]]:
    cast: dict[str, dict[str, str]] = {}
    for character_id, info in (spec.get("characters") or {}).items():
        data = info if isinstance(info, dict) else {}
        cast[str(character_id)] = {
            "name": str(data.get("name") or character_id).strip(),
            "role": str(data.get("role") or "").strip(),
        }
    return cast


def story_lead(cast: dict[str, dict[str, str]],
               dialogue: Iterable[dict[str, Any]]) -> str | None:
    """Character with the most dialogue lines; ties follow character declaration order."""
    order = {character_id: index for index, character_id in enumerate(cast)}
    counts: dict[str, int] = {}
    for cue in dialogue:
        speaker = str(cue.get("speaker") or "")
        counts[speaker] = counts.get(speaker, 0) + 1
    if not counts:
        return None
    winner = sorted(counts.items(), key=lambda row: (-row[1], order.get(row[0], 10 ** 6)))[0][0]
    return cast.get(winner, {}).get("name") or winner or None


def _story_body_text(spec: dict[str, Any]) -> str:
    parts = [str(spec.get("title") or "")]
    parts.extend(str(value) for value in (spec.get("settings") or {}).values())
    for shot in spec.get("shots") or []:
        parts.extend(str(shot.get(key) or "") for key in PROP_FIELDS)
    parts.extend(str(cue.get("text") or "") for cue in spec.get("dialogue") or [])
    return "".join(parts)


def _canonical_prop(name: str) -> tuple[str, list[str]]:
    normal = normalize_text(name)
    for prop_id, terms in PROP_LEXICON.items():
        hits = [term for term in terms if term in normal]
        if hits:
            return prop_id, hits
    return "custom:" + (normal or "unnamed"), [str(name).strip()]


def story_props(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Declared props win; otherwise the deterministic lexicon recognises story objects."""
    declared = spec.get("props")
    props: dict[str, list[str]] = {}
    if isinstance(declared, list):
        for item in declared:
            name = item if isinstance(item, str) else (item or {}).get("name")
            prop_id, terms = _canonical_prop(str(name or ""))
            props.setdefault(prop_id, [])
            for term in terms:
                if term not in props[prop_id]:
                    props[prop_id].append(term)
    else:
        body = _story_body_text(spec)
        for prop_id, terms in PROP_LEXICON.items():
            hits = [term for term in terms if term in body]
            if hits:
                props[prop_id] = hits
    return [{"id": prop_id, "terms": sorted(terms)}
            for prop_id, terms in sorted(props.items())]


def story_settings(spec: dict[str, Any]) -> dict[str, str]:
    return {str(key): str(value) for key, value in (spec.get("settings") or {}).items()}


def _voice_from_receipt(receipt: dict[str, Any] | None) -> dict[str, Any]:
    """Voice settings of an accepted run; a pre-timesteps receipt gets the tool default."""
    voice = (((receipt or {}).get("job") or {}).get("artifacts") or {}).get("voice_tts") or {}
    if not voice:
        return {}
    block: dict[str, Any] = {}
    for key in ("plugin", "plugin_version", "device", "timesteps"):
        if voice.get(key) not in (None, ""):
            block[key] = voice[key]
    block.setdefault("device", VOICE_DEFAULT["device"])
    block.setdefault("timesteps", VOICE_DEFAULT["timesteps"])
    return block


def _music_from_receipt(receipt: dict[str, Any] | None) -> dict[str, Any] | None:
    """Music-bed provenance of an accepted run, reusable by later works."""
    music = (receipt or {}).get("music")
    if not isinstance(music, dict) or music.get("enabled") is not True:
        return None
    asset = music.get("asset") if isinstance(music.get("asset"), dict) else {}
    audio = asset.get("audio") if isinstance(asset.get("audio"), dict) else {}
    premix = music.get("premix") if isinstance(music.get("premix"), dict) else {}
    return {
        "schema": music.get("schema"),
        "source": music.get("source"),
        "source_work_id": music.get("source_work_id"),
        "gain_db": music.get("gain_db"),
        "asset": {
            "path": asset.get("source_path"),
            "sha256": asset.get("sha256"),
            "bytes": asset.get("bytes"),
            "duration_s": audio.get("duration_s"),
            "sample_rate": audio.get("sample_rate"),
            "channels": audio.get("channels"),
        },
        "license": music.get("license"),
        "model": music.get("model") or {},
        "ducking": music.get("ducking") or {},
        "loudnorm": music.get("loudnorm"),
        "music_highpass_hz": music.get("music_highpass_hz"),
        "mix_sha256": premix.get("sha256"),
        "premix_path": premix.get("path"),
    }


def build_work_record(series: Any, spec: dict[str, Any], *, run_dir: Path | str,
                      work_id: str | None = None, date: str | None = None,
                      story_sha256: str | None = None,
                      director_plan: dict[str, Any] | None = None,
                      director_plan_sha256: str | None = None,
                      receipt: dict[str, Any] | None = None,
                      admission: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deterministic record of one accepted work (no file access beyond the run dir)."""
    run_path = Path(run_dir).resolve()
    story_path = run_path / "inputs" / "story_spec.json"
    if story_sha256 is None:
        story_sha256 = (sha256_file(story_path) if story_path.is_file()
                        else digest(spec))
    cast = story_cast(spec)
    dialogue = [{"shot": int(cue.get("shot") or 0),
                 "speaker": str(cue.get("speaker") or ""),
                 "text": str(cue.get("text") or "")}
                for cue in spec.get("dialogue") or []]
    actions = [{"shot": int(shot.get("shot") or index),
                "text": " ".join(str(shot.get(key) or "") for key in ACTION_FIELDS)}
               for index, shot in enumerate(spec.get("shots") or [], start=1)]
    props = story_props(spec)
    style_raw = (director_plan or {}).get("style")
    style_profile = dict(style_raw) if isinstance(style_raw, dict) else {}
    director_card = {
        "schema_version": (director_plan or {}).get("schema_version"),
        "version": (director_plan or {}).get("version"),
        "project_id": (director_plan or {}).get("project_id"),
        "sha256": director_plan_sha256 or (digest(director_plan) if director_plan else None),
    }
    plugins = ((receipt or {}).get("plugins") or {}).get("installed_versions") or {}
    master = ((receipt or {}).get("master") or {})
    record = {
        "schema": WORK_SCHEMA,
        "series": normalize_series_id(series),
        "work_id": str(work_id or run_path.name),
        "run_dir": str(run_path),
        "title": str(spec.get("title") or "").strip(),
        "story_sha256": story_sha256,
        "date": date or local_date((receipt or {}).get("generated_at")),
        "cast": cast,
        "lead": story_lead(cast, dialogue),
        "settings": story_settings(spec),
        "props": props,
        "dialogue": dialogue,
        "actions": actions,
        "similarity_text": story_corpus(spec),
        "structural_signature": structural_signature(spec),
        "style": {
            "id": style_profile.get("id"),
            "version": style_profile.get("version"),
            "sha256": digest(style_profile) if style_profile else None,
            "profile": style_profile,
        },
        "director_card": director_card,
        "plugin_versions": dict(sorted(plugins.items())),
        "master_sha256": master.get("sha256"),
        "voice": _voice_from_receipt(receipt) or dict(VOICE_DEFAULT),
        "music": _music_from_receipt(receipt),
        "admission": _admission_summary(admission),
        "recorded_at": now_iso(),
    }
    return record


def _admission_summary(check: dict[str, Any] | None) -> dict[str, Any] | None:
    if not check:
        return None
    anti = check.get("anti_formula") or {}
    return {
        "schema": check.get("schema"),
        "ok": check.get("ok"),
        "errors": check.get("errors") or [],
        "warnings": check.get("warnings") or [],
        "override": check.get("override"),
        "anti_formula": {key: anti.get(key) for key in
                         ("ngram", "threshold", "max_similarity", "nearest_work",
                          "triggers")},
        "continuity": check.get("continuity"),
    }


# ---------------------------------------------------------------------------
# Reuse of a prior accepted look and voice
# ---------------------------------------------------------------------------

def apply_reuse(spec: dict[str, Any],
                prior: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Merge a prior work's accepted style profile and voice settings into a story copy.

    Story style/voice keys override the reused values one by one; nothing is written
    here, so the caller decides when to stage the merged spec.
    """
    merged = json.loads(json.dumps(spec))
    prior_style = (prior.get("style") or {}).get("profile") or {}
    prior_sha = (prior.get("style") or {}).get("sha256")
    if not prior_style or not prior_sha:
        raise SeriesStateError(
            "REUSE_INCOMPLETE",
            f"prior work {prior.get('work_id')!r} has no accepted director-card style",
            details={"work_id": prior.get("work_id")})
    story_style = merged.get("style") if isinstance(merged.get("style"), dict) else {}
    overridden = sorted(field for field in STYLE_FIELDS if field in story_style)
    merged_style = {field: prior_style[field] for field in STYLE_FIELDS
                    if field in prior_style}
    merged_style.update({field: story_style[field] for field in overridden})
    merged["style"] = merged_style
    applied = sorted(field for field in STYLE_FIELDS
                     if field in prior_style and field not in overridden)
    prior_voice = prior.get("voice") if isinstance(prior.get("voice"), dict) else {}
    story_voice = merged.get("voice") if isinstance(merged.get("voice"), dict) else {}
    merged_voice = {field: prior_voice[field] for field in VOICE_FIELDS
                    if field in prior_voice}
    merged_voice.update({field: story_voice[field] for field in VOICE_FIELDS
                         if field in story_voice})
    if merged_voice:
        merged["voice"] = merged_voice
    voice_source = "story" if any(field in story_voice for field in VOICE_FIELDS) else (
        "prior_work" if any(field in prior_voice for field in VOICE_FIELDS) else "default")
    reuse = {
        "schema": REUSE_SCHEMA,
        "source_work_id": prior.get("work_id"),
        "source_story_sha256": prior.get("story_sha256"),
        "source_style_sha256": prior_sha,
        "source_style_id": (prior.get("style") or {}).get("id"),
        "source_style_version": (prior.get("style") or {}).get("version"),
        "source_date": prior.get("date"),
        "style": {"applied_fields": applied, "overridden_fields": overridden,
                  "sha256": prior_sha},
        "voice": {"settings": dict(merged_voice), "prior": dict(prior_voice),
                  "source": voice_source},
    }
    return merged, reuse


# ---------------------------------------------------------------------------
# Series state file
# ---------------------------------------------------------------------------

def _empty_state(series: str) -> dict[str, Any]:
    return {
        "schema": STATE_SCHEMA,
        "series": series,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "settings": {"similarity_threshold": DEFAULT_SIMILARITY_THRESHOLD},
        "rules": [],
        "works": [],
    }


def _validate_rules(rules: Any) -> list[dict[str, Any]]:
    if not isinstance(rules, list):
        raise SeriesStateError("STATE_CORRUPT", "series rules must be a list")
    clean = []
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict) or rule.get("kind") not in RULE_KINDS:
            raise SeriesStateError("RULE_INVALID", f"rule {index} needs kind {RULE_KINDS}")
        value = rule.get("value")
        if not isinstance(value, str) or not value.strip():
            raise SeriesStateError("RULE_INVALID", f"rule {index} needs a non-empty value")
        severity = rule.get("severity", "warning")
        if severity not in RULE_SEVERITIES:
            raise SeriesStateError("RULE_INVALID", f"rule {index} severity {severity!r}")
        clean.append({"rule_id": str(rule.get("rule_id") or f"r{index + 1:02d}"),
                      "kind": rule["kind"], "value": value.strip(),
                      "severity": severity})
    return clean


class SeriesState:
    """One series' accepted works under a caller-supplied root."""

    def __init__(self, root: Path | str | None, series: Any) -> None:
        self.root = resolve_state_root(root)
        self.series = normalize_series_id(series)
        self.path = self.root / self.series / "state.json"
        self.data = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return _empty_state(self.series)
        try:
            raw = self.path.read_bytes()
        except OSError as exc:
            raise SeriesStateError("STATE_UNREADABLE",
                                   f"cannot read {self.path}: {exc}") from exc
        if len(raw) > MAX_STATE_BYTES:
            raise SeriesStateError("STATE_CORRUPT", f"state file too large: {self.path}")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise SeriesStateError("STATE_CORRUPT",
                                   f"state is not JSON: {self.path}") from exc
        if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA:
            raise SeriesStateError("STATE_CORRUPT",
                                   f"unsupported series state: {self.path}")
        if data.get("series") != self.series:
            raise SeriesStateError("STATE_CORRUPT", "state belongs to another series")
        if not isinstance(data.get("works"), list):
            raise SeriesStateError("STATE_CORRUPT", "state works must be a list")
        settings = data.get("settings")
        if not isinstance(settings, dict):
            data["settings"] = {}
        threshold = data["settings"].get("similarity_threshold",
                                         DEFAULT_SIMILARITY_THRESHOLD)
        try:
            data["settings"]["similarity_threshold"] = float(threshold)
        except (TypeError, ValueError):
            raise SeriesStateError("STATE_CORRUPT",
                                   "similarity_threshold is not a number") from None
        data["rules"] = _validate_rules(data.get("rules") or [])
        return data

    @property
    def works(self) -> list[dict[str, Any]]:
        return self.data["works"]

    @property
    def rules(self) -> list[dict[str, Any]]:
        return self.data["rules"]

    @property
    def threshold(self) -> float:
        return float(self.data["settings"].get("similarity_threshold",
                                               DEFAULT_SIMILARITY_THRESHOLD))

    def work(self, work_id: str) -> dict[str, Any] | None:
        for work in self.works:
            if work.get("work_id") == work_id:
                return work
        return None

    def last_work(self) -> dict[str, Any] | None:
        return self.works[-1] if self.works else None

    def set_rules(self, rules: Any) -> None:
        self.data["rules"] = _validate_rules(rules)

    def save(self) -> Path:
        target = self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        self.data["updated_at"] = now_iso()
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        os.replace(temporary, target)
        return target

    def record(self, record: dict[str, Any]) -> Path:
        """Insert/replace one accepted work (same work id is an idempotent re-record)."""
        if not isinstance(record, dict) or record.get("schema") != WORK_SCHEMA:
            raise SeriesStateError("RECORD_INVALID", "work record schema is invalid")
        if record.get("series") != self.series:
            raise SeriesStateError("RECORD_INVALID", "work record belongs to another series")
        work_id = str(record.get("work_id") or "").strip()
        if not work_id:
            raise SeriesStateError("RECORD_INVALID", "work record needs a work id")
        existing = [work for work in self.works if work.get("work_id") == work_id]
        self.data["works"] = [work for work in self.works
                              if work.get("work_id") != work_id]
        if existing:
            record = {**record, "re_recorded": True}
        self.data["works"].append(record)
        self.save()
        return self.path


# ---------------------------------------------------------------------------
# Pre-generation check: anti-formula + continuity + series rules
# ---------------------------------------------------------------------------

def _issue(code: str, kind: str, message: str,
           details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"code": code, "kind": kind, "message": message,
            **({"details": details} if details else {})}


def _known_cast(works: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    known: dict[str, dict[str, Any]] = {}
    for work in works:
        for item in (work.get("cast") or {}).values():
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            entry = known.setdefault(name, {"role": "", "works": []})
            if item.get("role"):
                entry["role"] = str(item["role"]).strip()
            entry["works"].append(work.get("work_id"))
    return known


def _anti_formula(state: SeriesState, spec: dict[str, Any],
                  threshold: float, allow_similar: bool) -> dict[str, Any]:
    works = state.works
    corpus = story_corpus(spec)
    title = normalize_text(spec.get("title"))
    signature = structural_signature(spec)
    comparisons = []
    for work in works:
        comparisons.append({
            "work_id": work.get("work_id"),
            "title": work.get("title"),
            "similarity": similarity(corpus, str(work.get("similarity_text") or "")),
        })
    best = max(comparisons, key=lambda row: row["similarity"], default=None)
    triggers: list[dict[str, Any]] = []
    for work in works:
        if title and title == normalize_text(work.get("title")):
            triggers.append(_issue(
                "title_repeat", "anti_formula",
                f"title {spec.get('title')!r} already used by work {work.get('work_id')}",
                {"prior_work_id": work.get("work_id"), "title": work.get("title")}))
    if best is not None and best["similarity"] > threshold:
        triggers.append(_issue(
            "ngram_similarity", "anti_formula",
            f"dialogue+action {NGRAM_SIZE}-gram similarity {best['similarity']:.3f} to "
            f"work {best['work_id']} exceeds {threshold:.3f}",
            {"prior_work_id": best["work_id"], "similarity": best["similarity"],
             "threshold": threshold}))
    previous = works[-1] if works else None
    if previous is not None:
        prior_signature = previous.get("structural_signature") or {}
        if (_signature_key(signature) == _signature_key(prior_signature)
                and _signature_classified(signature)):
            triggers.append(_issue(
                "structure_repeat", "anti_formula",
                f"same structural signature and motif buckets as immediately previous "
                f"work {previous.get('work_id')}",
                {"prior_work_id": previous.get("work_id"),
                 "signature": signature}))
    override = None
    if triggers and allow_similar:
        override = {"schema": "ls5-series-override/1", "flag": "--allow-similar",
                    "allowed_at": now_iso(),
                    "triggers": [row["code"] for row in triggers]}
    return {
        "schema": "ls5-anti-formula/1",
        "ngram": NGRAM_SIZE,
        "threshold": threshold,
        "prior_works": len(works),
        "comparisons": comparisons,
        "max_similarity": best["similarity"] if best else 0.0,
        "nearest_work": best["work_id"] if best else None,
        "triggers": triggers,
        "override": override,
        "allowed": not triggers or allow_similar,
    }


def _continuity(state: SeriesState, spec: dict[str, Any],
                intentional_new_characters: Iterable[str]) -> tuple[dict[str, Any],
                                                                     list[dict[str, Any]],
                                                                     list[dict[str, Any]]]:
    works = state.works
    previous = works[-1] if works else None
    known = _known_cast(works)
    cast = story_cast(spec)
    dialogue = spec.get("dialogue") or []
    names = [item["name"] for item in cast.values() if item["name"]]
    intentional = {str(name).strip() for name in intentional_new_characters
                   if str(name).strip()}
    warnings: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    unknown, intentional_used, role_changes = [], [], []
    for character_id, item in cast.items():
        name = item["name"] or character_id
        record = known.get(name)
        if record is None:
            if name in intentional:
                intentional_used.append(name)
            else:
                unknown.append(name)
                warnings.append(_issue(
                    "character_unknown", "continuity",
                    f"unknown series character {name!r} ({character_id})",
                    {"character_id": character_id, "name": name,
                     "intentional_flag": "--allow-new-character"}))
            continue
        if item["role"] and record.get("role") and item["role"] != record["role"]:
            role_changes.append({"name": name, "previous": record["role"],
                                 "current": item["role"]})
            warnings.append(_issue(
                "character_role_changed", "continuity",
                f"series character {name!r} role changed: {record['role']!r} -> "
                f"{item['role']!r}",
                {"name": name, "previous": record["role"], "current": item["role"]}))
    series_lead = (previous or {}).get("lead")
    lead_absent = bool(series_lead and series_lead not in names)
    if lead_absent:
        warnings.append(_issue(
            "lead_absent", "continuity",
            f"series lead {series_lead!r} is absent from this work",
            {"lead": series_lead, "characters": names}))
    prior_props = [row.get("id") for row in (previous or {}).get("props") or []]
    current_props = story_props(spec)
    current_ids = {row["id"] for row in current_props}
    body = normalize_text(_story_body_text(spec))
    missing = []
    for prior in (previous or {}).get("props") or []:
        prop_id = prior.get("id")
        if prop_id in current_ids:
            continue
        if any(normalize_text(term) and normalize_text(term) in body
               for term in prior.get("terms") or []):
            continue
        missing.append(prop_id)
        warnings.append(_issue(
            "prop_missing", "continuity",
            f"series prop {prop_id!r} ({(previous or {}).get('work_id')}) is not mentioned "
            f"in this work", {"prop": prop_id, "terms": prior.get("terms"),
                              "prior_work_id": (previous or {}).get("work_id")}))
    introduced = sorted(current_ids - set(prior_props))
    prior_settings = (previous or {}).get("settings") or {}
    settings = story_settings(spec)
    place_changed = bool(prior_settings.get("place")
                         and settings.get("place")
                         and normalize_text(prior_settings["place"])
                         != normalize_text(settings["place"]))
    rules_rows = _apply_rules(state.rules, spec, cast, current_props, body, warnings,
                              errors)
    continuity = {
        "previous_work": (previous or {}).get("work_id"),
        "cast": {
            "known": sorted(known),
            "unknown": sorted(unknown),
            "intentional_new": sorted(intentional_used),
            "role_changes": role_changes,
            "series_lead": series_lead,
            "lead_absent": lead_absent,
            "new_lead": story_lead(cast, dialogue),
        },
        "props": {"previous": sorted(prior_props), "current": sorted(current_ids),
                  "introduced": introduced, "missing": sorted(missing)},
        "settings": {"previous": prior_settings, "current": settings,
                     "place_changed": place_changed},
        "rules": rules_rows,
    }
    return continuity, warnings, errors


def _apply_rules(rules: list[dict[str, Any]], spec: dict[str, Any],
                 cast: dict[str, dict[str, str]], props: list[dict[str, Any]],
                 body: str, warnings: list[dict[str, Any]],
                 errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    names = {item["name"] for item in cast.values() if item["name"]}
    prop_ids = {row["id"] for row in props}
    rows = []
    for rule in rules:
        kind, value = rule["kind"], rule["value"]
        if kind == "require_character":
            passed = value in names
        elif kind == "require_prop":
            passed = _canonical_prop(value)[0] in prop_ids
        else:  # forbid_keyword
            passed = normalize_text(value) not in body
        row = {"rule_id": rule["rule_id"], "kind": kind, "value": value,
               "severity": rule["severity"], "status": "pass" if passed else "fail"}
        rows.append(row)
        if passed:
            continue
        issue = _issue(
            "series_rule_failed", "continuity",
            f"series rule {rule['rule_id']} ({kind}={value!r}) failed",
            {"rule": row})
        (warnings if rule["severity"] == "warning" else errors).append(issue)
    return rows


def check_story(state: SeriesState, spec: dict[str, Any], *,
                allow_similar: bool = False,
                similarity_threshold: float | None = None,
                intentional_new_characters: Iterable[str] = ()) -> dict[str, Any]:
    """Pre-generation gate: anti-formula block + continuity warnings/errors."""
    threshold = state.threshold if similarity_threshold is None else float(similarity_threshold)
    if not 0.0 <= threshold <= 1.0:
        raise SeriesStateError("THRESHOLD_INVALID",
                               f"similarity threshold must be 0..1, got {threshold}")
    anti = _anti_formula(state, spec, threshold, allow_similar)
    continuity, warnings, errors = _continuity(state, spec, intentional_new_characters)
    if not anti["allowed"]:
        errors.extend(anti["triggers"])
    return {
        "schema": CHECK_SCHEMA,
        "series": state.series,
        "state_root": str(state.root),
        "checked_at": now_iso(),
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "override": anti["override"],
        "anti_formula": anti,
        "continuity": continuity,
        "state": {"works": len(state.works),
                  "last_work": (state.last_work() or {}).get("work_id")},
    }


# ---------------------------------------------------------------------------
# Run-dir record (accepted works) and CLI
# ---------------------------------------------------------------------------

def _read_json(path: Path, *, required: bool, what: str) -> dict[str, Any] | None:
    if not path.is_file():
        if required:
            raise SeriesStateError("RUN_DIR_INVALID", f"{what} not found: {path}")
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise SeriesStateError("RUN_DIR_INVALID",
                               f"cannot read {what}: {path}") from exc
    if not isinstance(value, dict):
        raise SeriesStateError("RUN_DIR_INVALID",
                               f"{what} must be a JSON object: {path}")
    return value


def record_run(state: SeriesState, run_dir: Path | str, *, work_id: str | None = None,
               date: str | None = None,
               admission: dict[str, Any] | None = None) -> dict[str, Any]:
    """Record one accepted run dir (staged story + director plan + acceptance receipt)."""
    root = Path(run_dir).resolve()
    spec = _read_json(root / "inputs" / "story_spec.json", required=True,
                      what="staged story spec")
    plan = _read_json(root / "inputs" / "director_plan.json", required=False,
                      what="director plan")
    story_path = root / "inputs" / "story_spec.json"
    plan_path = root / "inputs" / "director_plan.json"
    receipt = _read_json(root / "receipt.json", required=False, what="run receipt")
    if receipt is not None and receipt.get("ok") is not True:
        raise SeriesStateError(
            "RECORD_NOT_ACCEPTED",
            f"run dir receipt is not an accepted delivery: {root}",
            details={"ok": receipt.get("ok")})
    record = build_work_record(
        state.series, spec, run_dir=root, work_id=work_id, date=date,
        story_sha256=sha256_file(story_path),
        director_plan=plan,
        director_plan_sha256=(sha256_file(plan_path) if plan_path.is_file() else None),
        receipt=receipt, admission=admission)
    state.record(record)
    return record


def _print(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _story_shape(spec: Any, path: Path | None) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise SeriesStateError("STORY_INVALID", f"story must be a JSON object: {path}")
    for key in ("title", "characters", "settings", "shots", "dialogue"):
        if not spec.get(key):
            raise SeriesStateError("STORY_INVALID", f"story needs {key}: {path}")
    if not isinstance(spec.get("shots"), list) or not isinstance(spec.get("dialogue"), list):
        raise SeriesStateError("STORY_INVALID",
                               f"story shots/dialogue must be lists: {path}")
    return spec


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def state_args(target: argparse.ArgumentParser) -> None:
        target.add_argument("--series", required=True)
        target.add_argument("--state-root", type=Path, default=None,
                            help=f"series state root (default {DEFAULT_STATE_ROOT})")

    record = sub.add_parser("record", help="record one accepted run dir as a series work")
    state_args(record)
    record.add_argument("--run-dir", required=True, type=Path)
    record.add_argument("--work-id", default=None)
    record.add_argument("--date", default=None)

    check = sub.add_parser("check", help="pre-generation anti-formula + continuity check")
    state_args(check)
    check.add_argument("--story", required=True, type=Path)
    check.add_argument("--allow-similar", action="store_true")
    check.add_argument("--similarity-threshold", type=float, default=None)
    check.add_argument("--allow-new-character", action="append", default=[])

    show = sub.add_parser("show", help="print the recorded series state")
    state_args(show)

    rules = sub.add_parser("rules", help="replace the stored series rules from a JSON list")
    state_args(rules)
    rules.add_argument("--file", required=True, type=Path)

    args = parser.parse_args(argv)
    try:
        state = SeriesState(args.state_root, args.series)
        if args.command == "record":
            record_data = record_run(state, args.run_dir, work_id=args.work_id,
                                     date=args.date)
            _print({"ok": True, "state_path": str(state.path),
                    "work": {"work_id": record_data["work_id"],
                             "title": record_data["title"],
                             "story_sha256": record_data["story_sha256"],
                             "style_sha256": record_data["style"]["sha256"],
                             "structural_signature":
                                 record_data["structural_signature"]}})
            return 0
        if args.command == "check":
            try:
                spec = _story_shape(json.loads(args.story.read_text(encoding="utf-8")),
                                    args.story)
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                raise SeriesStateError(
                    "STORY_INVALID", f"cannot read story spec {args.story}: {exc}") from exc
            result = check_story(state, spec, allow_similar=args.allow_similar,
                                 similarity_threshold=args.similarity_threshold,
                                 intentional_new_characters=args.allow_new_character)
            _print(result)
            return 0 if result["ok"] else 2
        if args.command == "show":
            _print({"schema": state.data.get("schema"), "series": state.series,
                    "state_path": str(state.path),
                    "similarity_threshold": state.threshold,
                    "rules": state.rules,
                    "works": state.works})
            return 0
        rules_data = json.loads(Path(args.file).read_text(encoding="utf-8"))
        state.set_rules(rules_data if isinstance(rules_data, list)
                        else rules_data.get("rules"))
        state.save()
        _print({"ok": True, "state_path": str(state.path), "rules": state.rules})
        return 0
    except SeriesStateError as exc:
        _print({"ok": False, "error": exc.as_dict()})
        return 2
    except OSError as exc:
        _print({"ok": False, "error": {"code": "IO_ERROR", "message": str(exc)}})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
