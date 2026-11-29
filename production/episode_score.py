"""Original plucked closing cue for the locked final shot."""
import math

if __package__:
    from .episode_foley import FPS, FRAMES, RATE, VERSION as FOLEY_VERSION, encode_pcm, read_pcm, render_foley
else:
    from episode_foley import FPS, FRAMES, RATE, VERSION as FOLEY_VERSION, encode_pcm, read_pcm, render_foley


VERSION = "ep01-closing-score-v1"
# Onset, MIDI pitch, duration in frames, and peak amplitude.
NOTES = (
    (4, 57, 19, 670),
    (14, 61, 24, 530),
    (27, 64, 24, 580),
    (43, 69, 27, 720),
    (43, 57, 27, 365),
)


def add_closing_score(soundtrack, plan):
    shot = plan["shots"][-1]
    start, end = shot["start_frame"], shot["end_frame"]
    if (shot["number"], start, end) != (15, 85 * FPS, FRAMES):
        raise ValueError("The closing cue requires the locked final shot")
    stride = RATE // FPS
    mixed = read_pcm(soundtrack)
    for onset, pitch, duration, gain in NOTES:
        first, last = start + onset, start + onset + duration
        if not start <= first < last <= end:
            raise ValueError("A note exceeds the closing shot")
        length = (last - first) * stride
        frequency = 440 * 2 ** ((pitch - 69) / 12)
        for i in range(length):
            t = i / RATE
            phase = math.tau * frequency * t
            envelope = min(t / .012, 1, (length - i - 1) / (RATE * .10)) * math.exp(-3.6 * t)
            voice = .79 * math.sin(phase) + .16 * math.sin(2 * phase) + .05 * math.sin(3.015 * phase)
            index = first * stride + i
            sample = mixed[index] + round(gain * envelope * voice)
            if not -32768 <= sample <= 32767:
                raise ValueError("Closing score would clip the soundtrack")
            mixed[index] = sample
    return encode_pcm(mixed), {
        "version": VERSION, "source": "LS4 原創程序式撥弦配樂", "shot": shot["number"],
        "start_frame": start + NOTES[0][0], "end_frame": start + max(onset + duration for onset, _, duration, _ in NOTES),
    }


def render_scored_foley(dialogue, plan):
    mix, effects, events = render_foley(dialogue, plan)
    mix, music = add_closing_score(mix, plan)
    return mix, effects, {
        "version": FOLEY_VERSION, "events": events, "source": "LS4 原創程序式音效", "music": music,
    }
