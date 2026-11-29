from array import array

from production.episode_foley import FPS, FRAMES, RATE, encode_pcm, read_pcm, render_foley
from production.episode_score import add_closing_score
from production_plan import read_first_episode


def test_effects_stem_preserves_dialogue_and_stays_inside_locked_cues():
    stride = RATE // FPS
    dialogue_samples = array("h", [700, -700]) * (FRAMES * stride // 2)
    dialogue = encode_pcm(dialogue_samples)
    plan = read_first_episode()["plan"]
    mixed, effects, cues = render_foley(dialogue, plan)
    assert (mixed, effects, cues) == render_foley(dialogue, plan)
    mixed_samples, effects_samples = read_pcm(mixed), read_pcm(effects)
    touched = set()
    for cue in cues:
        shot = plan["shots"][cue["shot"] - 1]
        start, end = cue["start_frame"], cue["end_frame"]
        assert shot["start_frame"] <= start < end <= shot["end_frame"]
        assert any(effects_samples[start * stride:end * stride])
        touched.update(range(start, end))
    assert {cue["shot"] for cue in cues} == {1, 7, 8, 9, 11, 15}
    for frame in range(FRAMES):
        window = slice(frame * stride, (frame + 1) * stride)
        if frame in touched:
            assert mixed_samples[window] == array("h", (
                original + effect for original, effect in zip(dialogue_samples[window], effects_samples[window], strict=True)
            ))
        else:
            assert not any(effects_samples[window])
            assert mixed_samples[window] == dialogue_samples[window]
    assert abs(max(effects_samples, key=abs)) < 2300


def test_closing_score_changes_only_its_declared_window():
    stride = RATE // FPS
    existing = array("h", [150, -150]) * (FRAMES * stride // 2)
    plan = read_first_episode()["plan"]
    body, cue = add_closing_score(encode_pcm(existing), plan)
    mix = read_pcm(body)
    start, end = cue["start_frame"] * stride, cue["end_frame"] * stride
    assert cue["shot"] == 15
    assert 85 * RATE <= start < end <= 88 * RATE
    assert mix[:start] == existing[:start]
    assert mix[end:] == existing[end:]
    assert mix[start:end] != existing[start:end]
    assert mix[start] == existing[start] and mix[end - 1] == existing[end - 1]
