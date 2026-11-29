"""Bind stored creative intent to plugin stage requests (ls5-creative-binding/1).

Before this module the formal generation path sent no creative field to an adapter,
so a director card, a queue ShotCard or a style profile could not change output.
This is the single bridge: a stage request gains `params.creative` only when the
workspace actually stores creative data, and only with the fields that stage may
consume.  Every card is not loaded for every request or stage.

Sources, first existing wins; invalid stored data fails closed to no block:
    inputs/director_plan.json   director_bridge.DirectorPlan (style + shots)
    inputs/style_profile.json   director_bridge.StyleProfile (style card)
    inputs/story_request.json   formal queue recipe (StoryDraft ShotCards)

Per-stage whitelist:
    KEYFRAMES -> framing, lens_mm, lighting, kelvin, palette
    CLIPS     -> performance, camera, entry, exit, sound
Fields the source does not define are omitted.  With no creative data the key is
never created, so the request stays byte-identical to the pre-binding request.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Iterable

SCHEMA = "ls5-creative-binding/1"
KEYFRAMES = "KEYFRAMES"
CLIPS = "CLIPS"
STAGE_FIELDS: dict[str, tuple[str, ...]] = {
    KEYFRAMES: ("framing", "lens_mm", "lighting", "kelvin", "palette"),
    CLIPS: ("performance", "camera", "entry", "exit", "sound"),
}
DIRECTOR_PLAN = Path("inputs") / "director_plan.json"
STYLE_PROFILE = Path("inputs") / "style_profile.json"
STORY_REQUEST = Path("inputs") / "story_request.json"


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def _trim(values: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {name: values[name] for name in fields if values.get(name) not in (None, "")}


def _shot_number(value: Any) -> int | None:
    digits = "".join(char for char in str(value) if char.isdigit())
    return int(digits) if digits else None


def _block(source: str, card_id: Any, version: Any, card: Any, stage: str,
           rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not rows:
        return None
    return {
        "schema": SCHEMA,
        "source": source,
        "director_id": card_id,
        "director_version": version,
        "style_sha256": digest(card),
        "stage": stage,
        "shots": rows,
    }


def _rows(cards: Iterable[Any], shots: Iterable[int] | None, number_of: Callable[[Any, int], int | None],
          build: Callable[[Any], dict[str, Any]], fields: tuple[str, ...]) -> list[dict[str, Any]]:
    wanted = {int(shot) for shot in shots} if shots is not None else None
    rows: list[dict[str, Any]] = []
    for index, card in enumerate(cards, start=1):
        number = number_of(card, index)
        if number is None or (wanted is not None and number not in wanted):
            continue
        values = _trim(build(card), fields)
        if values:
            rows.append({"shot": number, **values})
    return rows


def block_for_plan(plan: Any, stage: str, shots: Iterable[int] | None = None) -> dict[str, Any] | None:
    """Compile a validated director_bridge DirectorPlan into the stage whitelist."""
    style = plan.style

    def build(shot: Any) -> dict[str, Any]:
        if stage == KEYFRAMES:
            return {"framing": shot.framing, "lens_mm": shot.lens_mm,
                    "lighting": shot.lighting, "kelvin": shot.kelvin,
                    "palette": style.palette}
        return {"performance": shot.blocking, "camera": shot.move, "entry": shot.entry,
                "exit": shot.exit, "sound": style.sound}

    rows = _rows(plan.shots, shots, lambda card, index: _shot_number(card.shot_id) or index,
                 build, STAGE_FIELDS[stage])
    return _block("director_plan", style.id, style.version, style.model_dump(mode="json"),
                  stage, rows)


def block_for_style(style: Any, stage: str, shots: Iterable[int] | None = None) -> dict[str, Any] | None:
    """Compile a validated StyleProfile card for every requested shot."""
    if not shots:
        return None

    def build(_card: Any) -> dict[str, Any]:
        if stage == KEYFRAMES:
            low, high = style.light_kelvin
            return {"framing": style.framing, "lens_mm": style.lens_mm[0],
                    "lighting": style.light_direction, "kelvin": (low + high) // 2,
                    "palette": style.palette}
        return {"performance": style.performance, "camera": style.moves[0], "sound": style.sound}

    rows = [{"shot": int(shot), **_trim(build(None), STAGE_FIELDS[stage])}
            for shot in sorted({int(shot) for shot in shots})]
    return _block("style_profile", style.id, style.version, style.model_dump(mode="json"),
                  stage, rows)


def block_for_story(recipe: dict[str, Any], stage: str, shots: Iterable[int] | None = None) -> dict[str, Any] | None:
    """Compile formal queue StoryDraft ShotCards into the stage whitelist."""
    draft = recipe.get("draft")
    cards = draft.get("shots") if isinstance(draft, dict) else None
    if not isinstance(cards, list):
        raise ValueError("story_request recipe has no draft shots")

    def build(card: dict[str, Any]) -> dict[str, Any]:
        if stage == KEYFRAMES:
            return {"lighting": card.get("lighting")}
        return {"performance": card.get("action"), "camera": card.get("camera"),
                "entry": card.get("entry"), "exit": card.get("exit"),
                "sound": card.get("audio")}

    rows = _rows(cards, shots, lambda card, index: _shot_number(card.get("number")) or index,
                 build, STAGE_FIELDS[stage])
    return _block("story_queue", draft.get("story_id"), draft.get("revision"), draft, stage, rows)


def _plan_block(path: Path, stage: str, shots: Iterable[int] | None) -> dict[str, Any] | None:
    from production import director_bridge
    plan = director_bridge.DirectorPlan.model_validate_json(path.read_bytes())
    return block_for_plan(plan, stage, shots)


def _style_block(path: Path, stage: str, shots: Iterable[int] | None) -> dict[str, Any] | None:
    from production import director_bridge
    style = director_bridge.StyleProfile.model_validate_json(path.read_bytes())
    return block_for_style(style, stage, shots)


def _story_block(path: Path, stage: str, shots: Iterable[int] | None) -> dict[str, Any] | None:
    request = json.loads(path.read_text(encoding="utf-8"))
    recipe = request.get("recipe") if isinstance(request, dict) else None
    recipe = recipe.get("recipe") if isinstance(recipe, dict) else None
    if not isinstance(recipe, dict):
        raise ValueError("unsupported story_request layout")
    return block_for_story(recipe, stage, shots)


SOURCES: tuple[tuple[Path, Callable[[Path, str, Iterable[int] | None], dict[str, Any] | None]], ...] = (
    (DIRECTOR_PLAN, _plan_block),
    (STYLE_PROFILE, _style_block),
    (STORY_REQUEST, _story_block),
)
_LOAD_FAILURES = (OSError, ValueError, TypeError, KeyError)


def stage_block(workspace: Path | str, stage: str, shots: Iterable[int] | None = None) -> dict[str, Any] | None:
    """Return the stage creative block, or None when the workspace stores none."""
    if stage not in STAGE_FIELDS:
        return None
    wanted = [int(shot) for shot in shots] if shots is not None else None
    for relative, load in SOURCES:
        path = Path(workspace) / relative
        if not path.is_file():
            continue
        try:
            return load(path, stage, wanted)
        except _LOAD_FAILURES:
            return None  # fail closed: a broken card never becomes creative output
    return None


def attach(request: dict[str, Any], workspace: Path | str, stage: str,
           shots: Iterable[int] | None = None) -> dict[str, Any] | None:
    """Add params.creative to a built stage request; return the block or None."""
    block = stage_block(workspace, stage, shots)
    if block is None:
        return None
    request.setdefault("params", {})["creative"] = block
    return block
