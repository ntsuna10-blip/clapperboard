"""Derive five deterministic mouth poses from the locked dry dialogue audio."""
from math import cos, pi, sqrt

if __package__:
    from .episode_foley import read_pcm
    from .motion_profile import V4_ACTORS
else:
    from episode_foley import read_pcm
    from motion_profile import V4_ACTORS


VERSION = "ep01-voice-mouth-v1"
SAMPLES_PER_FRAME = 2000
DECIMATION = 6
LOW = tuple(2 * cos(2 * pi * frequency / 8000) for frequency in (350, 650, 950))
MID = tuple(2 * cos(2 * pi * frequency / 8000) for frequency in (1400, 1800, 2300))


def band_power(signal, coefficients):
    total = 0.0
    for coefficient in coefficients:
        previous, before = 0.0, 0.0
        for sample in signal:
            previous, before = sample + coefficient * previous - before, previous
        total += previous * previous + before * before - coefficient * previous * before
    return total


def mouth_pose(frame):
    volume = sqrt(sum(value * value for value in frame) / len(frame))
    if volume < 255:
        return "C"
    if volume < 800:
        return "S"
    signal = [sum(frame[start:start + DECIMATION]) / DECIMATION
              for start in range(0, len(frame) - DECIMATION + 1, DECIMATION)]
    mean = sum(signal) / len(signal)
    signal = [sample - mean for sample in signal]
    crossings = sum((left < 0) != (right < 0) for left, right in zip(signal, signal[1:]))
    if crossings > len(signal) * .58:
        return "S"
    low = band_power(signal, LOW)
    mid = band_power(signal, MID)
    if mid > low * .85:
        return "W"
    if low > mid * 2.6 and volume < 2800:
        return "R"
    return "O"


def mouth_cues(audio, plan):
    samples = read_pcm(audio)
    poses = {}
    for shot in plan["shots"]:
        number = shot["number"]
        if number not in V4_ACTORS:
            continue
        frames = []
        for frame in range(shot["start_frame"], shot["end_frame"]):
            start = frame * SAMPLES_PER_FRAME
            frames.append(mouth_pose(samples[start:start + SAMPLES_PER_FRAME]) if shot["dialogue"] else "C")
        # Suppress one-frame pose flicker while preserving intentional short closures.
        poses[str(number)] = "".join(
            frames[index - 1] if 0 < index < len(frames) - 1 and frames[index] != "C"
            and frames[index - 1] == frames[index + 1] != "C" else frame
            for index, frame in enumerate(frames)
        )
    return {"version": VERSION, "poses": poses}
