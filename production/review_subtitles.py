"""Retiming for review subtitles.

The locked first-episode review material (per-shot dialogue text, split timing
and the animation beat table) is production content and is **not** part of this
source distribution.  This release build keeps the module interface so the
shipped pipeline modules can import it, but the per-shot cue tables are empty:

* without cue data every spoken shot is emitted as one cue covering the whole
  shot, which is the behaviour the pipeline already uses for shots without an
  animation beat split;
* a deployment that owns the locked episode material can supply its own cue
  table by setting :data:`SHOT_9` / :data:`ANIMATION_CUES` at run time (for
  example from a data file), without changing this module.

The dry-dialogue digest below is an integrity pin, not media: it lets the
pipeline refuse a retiming request that is not based on the measured dialogue
take.  Only a deployment that holds that take can satisfy the pin.
"""
import re


VERSION = "ep01-sh09-subtitles-v1"
ANIMATION_VERSION = "ep01-animation-timed-v2"
MEASURED_DRY_SHA256 = "19d761b890ee9625d8a1bddccf0a221f6841e5f0f134360a47b3d470540e9a1b"
TIMECODE = r"(\d{2}):(\d{2}):(\d{2}),(\d{3})"
RANGE = re.compile(TIMECODE + r" --> " + TIMECODE)
# Locked cue tables are supplied by the deployment (see the module docstring).
SHOT_9: tuple = ()
ANIMATION_CUES: dict = {}


def milliseconds(fields):
    hour, minute, second, ms = map(int, fields)
    if minute >= 60 or second >= 60:
        raise ValueError("Invalid subtitle timecode")
    return ((hour * 60 + minute) * 60 + second) * 1000 + ms


def timecode(ms):
    seconds, ms = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{ms:03}"


def retime_subtitles(original, plan, dry_voice_sha256, *, animation_beats=False):
    if dry_voice_sha256 != MEASURED_DRY_SHA256:
        raise ValueError("Subtitle retiming requires the measured dry dialogue")
    text = original.decode("utf-8-sig").replace("\r\n", "\n").strip()
    blocks = text.split("\n\n")
    spoken = [shot for shot in plan["shots"] if shot["dialogue"]]
    fps = plan["video"]["fps"]
    if fps != 24 or len(blocks) != len(spoken):
        raise ValueError("Subtitle scope differs from the locked episode")

    def frame_ms(frame):
        return round(frame * 1000 / fps)

    by_shot = {}
    cues = []
    shot_beats = ANIMATION_CUES if animation_beats else {9: SHOT_9}
    for index, (block, shot) in enumerate(zip(blocks, spoken, strict=True), 1):
        number, timeline, *lines = block.split("\n")
        bounds = RANGE.fullmatch(timeline)
        if number != str(index) or bounds is None or lines != [line["text"] for line in shot["dialogue"]]:
            raise ValueError("Original subtitles differ from the locked dialogue")
        start, end = milliseconds(bounds.groups()[:4]), milliseconds(bounds.groups()[4:])
        if start != frame_ms(shot["start_frame"]) or not start < end <= frame_ms(shot["end_frame"]):
            raise ValueError("Original subtitle crosses a shot boundary")
        segments = [(start, end, "\n".join(lines))]
        beats = shot_beats.get(shot["number"])
        if beats:
            if "".join(line for _, _, line in beats) != "".join(lines):
                raise ValueError("The animation timing differs from the approved dialogue")
            segments = [(frame_ms(first), frame_ms(last) if last is not None else end, line)
                        for first, last, line in beats]
            if segments[0][0] != start or any(
                not start <= first < last <= end or (i > 0 and segments[i - 1][1] > first)
                for i, (first, last, _) in enumerate(segments)
            ):
                raise ValueError("Animation subtitle timing exceeds the verified cue")
        by_shot[str(shot["number"])] = [
            {"start_ms": first, "end_ms": last, "text": line} for first, last, line in segments
        ]
        cues.extend(segments)
    srt = "\n\n".join(f"{i}\n{timecode(start)} --> {timecode(end)}\n{line}"
                       for i, (start, end, line) in enumerate(cues, 1))
    return (srt + "\n").encode("utf-8"), by_shot
