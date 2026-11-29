"""Duration parameterisation for blender.npr-scene 0.4.0 (pure Python, no bpy).

0.3.0 always rendered 96 frames (4 s at 24 fps) per scene shot and the adapter padded
every longer shot by cloning the last rendered frame with ffmpeg tpad.  New-work shots
are 13-14 s (330-342 frames), so most of the delivered clip was a frozen frame.

0.4.0 renders each scene shot for the frames the host actually asked for.  The authored
96-frame performance is re-timed onto the longer shot and a deterministic, quasi-periodic
secondary motion (body sway, arm idle, clock) keeps the image in motion for the whole
shot; the amplitudes are a floor, not a replacement for the authored beat.  Everything
here is a pure function of (frame, total, look) so the output is reproducible byte for
byte and testable without Blender.
"""
from __future__ import annotations

import math

AUTHORED_FRAMES = 96          # the 0.3.0 authored performance length, at 24 fps
FPS = 24
MAX_SCENE_FRAMES = 24 * 120   # same bound the adapter accepts on one shot
SAMPLE_STEP = 3               # key every 3 frames (0.125 s) on long shots
TAU = 2.0 * math.pi


def scene_frames(text: str | None) -> dict[int, int]:
    """Parse LS5_SCENE_FRAMES ("1:342,2:330") into {scene_shot: frames}.

    Invalid entries are dropped: the scene must never fail because the host sent an
    unreadable hint, it just falls back to the authored 96 frames for that shot.
    """
    frames: dict[int, int] = {}
    for part in str(text or "").split(","):
        part = part.strip()
        if ":" not in part:
            continue
        key, value = part.split(":", 1)
        try:
            shot, count = int(key.strip()), int(value.strip())
        except ValueError:
            continue
        if shot >= 1 and 1 <= count <= MAX_SCENE_FRAMES:
            frames[shot] = count
    return frames


def score_frame(frame: float, total: int) -> float:
    """Map an authored 96-frame key time onto a total-frame shot.

    Endpoints stay exact (1 -> 1, 96 -> total), so a 96-frame request is the authored
    timing unchanged and the legacy 0.3.0 output stays byte-identical.
    """
    if total <= 1:
        return 1.0
    if frame <= 1:
        return 1.0
    if frame >= AUTHORED_FRAMES:
        return float(total)
    return 1.0 + (float(frame) - 1.0) * (total - 1.0) / (AUTHORED_FRAMES - 1.0)


def sample_times(total: int, anchors=()) -> list[int]:
    """Key times for a long shot: a 3-frame grid plus every authored anchor, clipped."""
    times = {1, max(1, total)}
    times.update(range(1, max(1, total) + 1, SAMPLE_STEP))
    for anchor in anchors:
        value = int(round(anchor))
        times.add(min(max(value, 1), max(1, total)))
    return sorted(times)


class Piecewise:
    """Linear control path sampled per frame; the authored beats for one channel."""

    def __init__(self, points: list[tuple[float, float]]):
        self.points = [(float(frame), float(value)) for frame, value in points]

    def __call__(self, frame: float) -> float:
        points = self.points
        if not points:
            return 0.0
        if frame <= points[0][0]:
            return points[0][1]
        if frame >= points[-1][0]:
            return points[-1][1]
        for (left_frame, left_value), (right_frame, right_value) in zip(points, points[1:]):
            if left_frame <= frame <= right_frame:
                span = right_frame - left_frame
                ratio = 0.0 if span <= 0 else (frame - left_frame) / span
                return left_value + (right_value - left_value) * ratio
        return points[-1][1]


def _sine(time_s: float, period_s: float, phase: float = 0.0) -> float:
    return math.sin(TAU * time_s / period_s + phase)


def _triangle(time_s: float, period_s: float, phase: float = 0.0) -> float:
    """Triangle wave in [-1, 1] with a constant speed between turns.

    A sine spends ~16 % of every period below the freezedetect motion threshold around
    its extremes; on a locked camera that is enough to be measured as a frozen stretch.
    A triangle keeps the same average sway with a nonzero speed for the whole period, so
    no frame pair in the shot falls back to a still image.
    """
    return (2.0 / math.pi) * math.asin(math.sin(TAU * time_s / period_s + phase))


def performance_floor(gesture: float | None) -> float:
    """Secondary-motion scale: the creative performance token still shapes the gesture,
    but a floor keeps every frame moving (a frozen frame is a defect, not a style)."""
    try:
        value = float(gesture) if gesture is not None else 1.0
    except (TypeError, ValueError):
        value = 1.0
    return max(0.8, min(2.0, value))


def body_motion(frame: int, total: int) -> dict[str, tuple[float, float, float]]:
    """Continuous quasi-periodic body motion shared by both characters (radians, units).

    The accepted-master defect is a still image, so the motion has to be visible after the
    1080x1920 master is downscaled for the freeze scan: lateral weight shifts (screen-space
    translation) and a side lean do the work; depth-only motion does not.  Periods are
    prime-ish so the loop does not visibly repeat inside a 13-14 s shot.
    """
    time_s = (max(1, frame) - 1) / float(FPS)
    shift_x = (0.100 * _triangle(time_s, 2.20) + 0.020 * _triangle(time_s, 1.10, 0.7)
               + 0.014 * _triangle(time_s, 5.30, 1.3))
    lean = 0.050 * _triangle(time_s, 3.10, 0.6) + 0.020 * _triangle(time_s, 4.90, 2.1)
    pitch = 0.020 * _sine(time_s, 3.40, 1.1)
    yaw = 0.020 * _sine(time_s, 4.70)
    bob = 0.008 * _triangle(time_s, 1.15, 0.3) + 0.004 * _triangle(time_s, 2.60, 1.9)
    return {"shift": (shift_x, 0.0, bob), "lean": (0.0, lean, 0.0),
            "pitch": (pitch, 0.0, 0.0), "yaw": (0.0, 0.0, yaw)}


def gesture_motion(frame: int, total: int, gesture: float | None) -> tuple[float, float, float]:
    """Continuous idle gesture added to the arm rotation of the shot protagonist."""
    scale = performance_floor(gesture)
    time_s = (max(1, frame) - 1) / float(FPS)
    return (0.45 * scale * _sine(time_s, 1.35, 0.2),
            0.28 * scale * _sine(time_s, 1.15, 1.7),
            0.50 * scale * _sine(time_s, 1.55, 0.5))


def prop_motion(frame: int, total: int) -> dict[str, float]:
    """Deterministic prop life: the wall clock second hand and the shop sign."""
    time_s = (max(1, frame) - 1) / float(FPS)
    span = max(1, int(total) - 1)
    return {"second_hand": TAU * 3.0 * (max(1, frame) - 1) / span,
            "sign_sway": 0.09 * _triangle(time_s, 1.40, 0.4)}


def entry_offset(frame: int, total: int, entry: str | None, direction: dict[str, float],
                 entry_frame: dict[str, int]) -> float:
    """Entry ramp (from-left/from-right/delayed), re-timed to the shot length."""
    token = entry if isinstance(entry, str) else None
    if token not in direction or token not in entry_frame:
        return 0.0
    start = direction[token]
    done = max(1, int(round(score_frame(entry_frame[token], total))))
    if frame >= done:
        return 0.0
    span = max(1.0, done - 1.0)
    return start * (1.0 - (max(1, frame) - 1.0) / span)


def exit_offset(frame: int, total: int, exit_token: str | None,
                direction: dict[str, float], hold_frame: int = 70) -> float:
    """Exit ramp (exit-left/exit-right), re-timed to the shot length."""
    token = exit_token if isinstance(exit_token, str) else None
    if token not in direction:
        return 0.0
    start = max(1, int(round(score_frame(hold_frame, total))))
    if frame <= start:
        return 0.0
    span = max(1.0, total - start)
    return direction[token] * ((max(1, frame) - start) / span)
