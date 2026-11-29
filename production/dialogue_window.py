"""Deterministic shot-local dialogue window for frozen queue cues.

The frozen cue window (queue manifest `end_ms - start_ms`) is an authored planning
window, not a physical limit. The admissible take duration is the actual shot
capacity (90 frames at 24 fps = 3750 ms), reduced by a configurable safety margin
and capped by an optional configured maximum.

The frozen cue window is kept verbatim on the take binding (`limit_ms`) so every
existing receipt keeps matching; the shot-local window is added separately as
`window_ms` for new takes and validation.
"""
from __future__ import annotations

import os

MARGIN_ENV = "LS5_DIALOGUE_WINDOW_MARGIN_MS"
LIMIT_ENV = "LS5_DIALOGUE_WINDOW_MAX_MS"
DEFAULT_MARGIN_MS = 100
GRID_MS = 10


def _configured_ms(env: str, default, *, minimum=0):
    raw = os.environ.get(env)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as error:
        raise ValueError(f"{env} must be a whole number of milliseconds") from error
    if value < minimum:
        raise ValueError(f"{env} must be at least {minimum}")
    return value


def margin_ms():
    """Safety margin kept between dialogue and both shot boundaries."""
    return _configured_ms(MARGIN_ENV, DEFAULT_MARGIN_MS)


def limit_ms():
    """Optional global cap on the admissible take duration (None means shot only)."""
    return _configured_ms(LIMIT_ENV, None)


def _snap(value):
    return value // GRID_MS * GRID_MS


def shot_bounds(shot, fps):
    """Return the shot interval in whole 10 ms units, as (head_ms, tail_ms)."""
    if type(fps) is not int or fps <= 0:
        raise ValueError("Story fps must be a positive integer")
    first, last = shot.start_frame, shot.end_frame
    if type(first) is not int or type(last) is not int or first < 0 or last <= first:
        raise ValueError("Shot frames must form a positive interval")
    head = -(-first * 100 // fps) * GRID_MS
    tail = (last * 100 // fps) * GRID_MS
    if tail - head < GRID_MS:
        raise ValueError("Shot is shorter than one 10 ms cue unit")
    return head, tail


def bounds(cue, shot, fps, dialogue=()):
    """Clamp the shot interval to the nearest same-shot dialogue neighbours."""
    head, tail = shot_bounds(shot, fps)
    for number, other in enumerate(dialogue):
        if other is cue or getattr(other, "shot", None) != cue.shot:
            continue
        if other.end_ms <= cue.start_ms:
            head = max(head, other.end_ms)
        elif other.start_ms >= cue.start_ms:
            tail = min(tail, other.start_ms)
        else:
            raise ValueError("Frozen dialogue cues overlap inside one shot")
    if not head <= cue.start_ms < cue.end_ms <= tail:
        raise ValueError("Frozen dialogue cue overlaps a neighbour or leaves its shot")
    return head, tail


def window_ms(shot, fps, *, margin=None, limit=None):
    """min(configured limit or shot capacity, shot capacity) minus the safety margin."""
    head, tail = shot_bounds(shot, fps)
    margin = margin_ms() if margin is None else _require_ms("margin", margin)
    limit = limit_ms() if limit is None else _require_ms("limit", limit)
    capacity = tail - head
    capped = capacity if limit is None else min(capacity, limit)
    return max(0, capped - margin)


def capacity_ms(cue, shot, fps, *, dialogue=(), margin=None):
    """Admissible duration for audio that must start at the frozen cue start."""
    head, tail = bounds(cue, shot, fps, dialogue)
    margin = margin_ms() if margin is None else _require_ms("margin", margin)
    return max(0, tail - cue.start_ms - margin)


def placement(duration, cue, shot, fps, *, dialogue=(), margin=None):
    """Place a take inside its shot, end-anchored before the tail margin.

    Audio may start earlier than the frozen cue start so a longer take still ends
    inside the shot. The returned start and end sit on the frozen 10 ms grid.
    """
    duration = _require_ms("duration", duration)
    head, tail = bounds(cue, shot, fps, dialogue)
    margin = margin_ms() if margin is None else _require_ms("margin", margin)
    lead = margin // 2
    tail_guard = margin - lead
    end = tail - tail_guard
    start = end - duration
    if duration and duration % GRID_MS:
        raise ValueError("Dialogue duration must land on the 10 ms cue grid")
    if not duration:
        raise ValueError("Dialogue duration must be positive")
    if start < head + lead:
        raise ValueError("Dialogue take exceeds the shot-local window")
    return start, end


def _require_ms(name, value):
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative whole number of milliseconds")
    return value
