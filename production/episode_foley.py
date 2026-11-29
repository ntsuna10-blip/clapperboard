"""Deterministic, original Foley cues for the locked 88-second episode."""
from array import array
from io import BytesIO
import math
from random import Random
import wave


VERSION = "ep01-foley-v1"
RATE = 48_000
FPS = 24
FRAMES = 2112
# Relative start and duration are in timeline frames. Amplitudes are PCM units.
EVENTS = (
    ("window-air", 1, 0, 96, 180, 43),
    ("wood-chime", 1, 14, 25, 980, 580),
    ("wood-chime", 1, 34, 24, 640, 735),
    ("cotton-pull", 7, 94, 11, 950, 210),
    ("wood-hit", 8, 2, 5, 1900, 110),
    ("wood-hit", 8, 11, 6, 820, 142),
    ("teacup-tap", 9, 34, 10, 720, 920),
    ("cotton-pull", 11, 1, 7, 1050, 262),
    ("top-spin", 11, 7, 108, 960, 50),
    ("top-spin", 15, 0, 53, 680, 34),
)


def read_pcm(body):
    with wave.open(BytesIO(body), "rb") as stream:
        params = stream.getparams()
        if params[:4] != (1, 2, RATE, FRAMES * RATE // FPS) or params.comptype != "NONE":
            raise ValueError("Expected 88 seconds of mono PCM16 at 48 kHz")
        samples = array("h")
        samples.frombytes(stream.readframes(stream.getnframes()))
        if len(samples) != params.nframes:
            raise ValueError("Incomplete audio track")
    return samples


def encode_pcm(samples):
    result = BytesIO()
    with wave.open(result, "wb") as stream:
        stream.setparams((1, 2, RATE, len(samples), "NONE", "not compressed"))
        stream.writeframes(samples.tobytes())
    return result.getvalue()


def event_samples(kind, count, gain, frequency, *, seed):
    noise = Random(seed)
    smooth_noise = 0.0
    for sample in range(count):
        t = sample / RATE
        progress = sample / count
        white = noise.uniform(-1, 1)
        smooth_noise = .996 * smooth_noise + .004 * white
        fade = min(t * 360, 1) * min((count - sample - 1) / (RATE * .04), 1)
        phase = math.tau * frequency * t
        if kind == "window-air":
            signal = (.30 * math.sin(phase) + 4 * smooth_noise) * math.sin(math.pi * progress)
        elif kind == "cotton-pull":
            signal = (.68 * white + .32 * math.sin(phase * (1 - .3 * progress))) * math.sin(math.pi * progress)
        elif kind == "top-spin":
            phase *= 1 - .33 * progress
            signal = (.52 * math.sin(phase) + .24 * math.sin(3 * phase) + 2 * smooth_noise) * (1 - progress) ** 1.4
        else:
            overtone = 2.73 if kind == "teacup-tap" else 1.71
            signal = (.62 * math.sin(phase) + .27 * math.sin(phase * overtone) + .11 * white) * (1 - progress) ** 3
        yield round(gain * fade * signal)


def render_foley(dialogue, plan):
    source = read_pcm(dialogue)
    mixed = source[:]
    foley = array("h", [0]) * len(source)
    cues = []
    shots = {shot["number"]: (shot["start_frame"], shot["end_frame"]) for shot in plan["shots"]}
    for index, (kind, shot, offset, duration, gain, frequency) in enumerate(EVENTS):
        shot_start, shot_end = shots[shot]
        start, end = shot_start + offset, shot_start + offset + duration
        if not shot_start <= start < end <= shot_end:
            raise ValueError(f"Foley event outside shot: {shot}, {kind}")
        cues.append({"shot": shot, "effect": kind, "start_frame": start, "end_frame": end})
        begin = start * (RATE // FPS)
        count = (end - start) * (RATE // FPS)
        event = event_samples(kind, count, gain, frequency, seed=151024 + index)
        for i, value in enumerate(event, begin):
            effect = foley[i] + value
            sample = source[i] + effect
            if not -32768 <= sample <= 32767:
                raise ValueError(f"Foley would clip dialogue in shot {shot}")
            foley[i] = effect
            mixed[i] = sample
    return encode_pcm(mixed), encode_pcm(foley), cues
