"""Serve the versioned first-episode review without executing package scripts."""
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
import msvcrt
import os
from pathlib import Path
import re
from stat import S_ISDIR, S_ISREG
import wave

import pywintypes
import win32file

from episode_library import plain_entry
from production.episode_score import render_scored_foley
from production.lip_sync import VERSION as LIP_VERSION, mouth_cues
from production.motion_profile import REACTION_VERSION, V3_ACTORS, V3_SHOTS, V4_ACTORS, V4_SHOTS, verify_reaction_layer
from production.review_subtitles import VERSION as SUBTITLE_VERSION, retime_subtitles
from production_plan import read_first_episode

STATUS_PATH = "/api/production/first-episode/animatic"
PLAYER_PATH = "/first-episode/animatic/"
MOTION_PATH = "/first-episode/animatic/motion-v3/"
EXPANDED_PATH = "/first-episode/animatic/motion-v4/"
SCORED_PATH = "/first-episode/animatic/motion-v6/"
LIP_SYNC_PATH = "/first-episode/animatic/motion-v9/"
RETIMED_PATH = "/first-episode/animatic/motion-v10/"
REACTION_PATH = "/first-episode/animatic/motion-v11/"
PACKAGE = "EP01-animatic-v2"
MOTION_PACKAGE = "EP01-motion-v3"
EXPANDED_PACKAGE = "EP01-motion-v4"
SCORED_PACKAGE = "EP01-motion-v6-score"
LIP_SYNC_PACKAGE = "EP01-motion-v9-lipsync-verified"
RETIMED_PACKAGE = "EP01-motion-v10-captions-approved-voice"
REACTION_PACKAGE = "EP01-motion-v11-reaction-verified"
PRODUCTION = Path(__file__).resolve().parent / "production"
TEMPLATES = {
    "": ("animatic_player.html", "text/html; charset=utf-8"),
    "player.css": ("animatic_player.css", "text/css; charset=utf-8"),
    "player.js": ("animatic_player.js", "text/javascript; charset=utf-8"),
}
PACKAGE_FILES = {
    "dialogue.wav": ("audio/wav", 9_000_000),
    "dialogue.srt": ("text/plain; charset=utf-8", 64_000),
    "cues.js": ("application/json; charset=utf-8", 64_000),
    **{f"shots/{number:02}.jpg": ("image/jpeg", 1_000_000) for number in range(1, 16)},
}
MOTION_FILES = {
    **{f"motion/{number:02}-bg.jpg": ("image/jpeg", 1_000_000) for number in V3_SHOTS},
    **{f"motion/{number:02}-actor.png": ("image/png", 1_000_000) for number in V3_ACTORS},
    "motion/11-top.png": ("image/png", 1_000_000),
}
EXPANDED_FILES = {
    **MOTION_FILES, "motion/15-bg.jpg": ("image/jpeg", 1_000_000),
    **{f"motion/{number:02}-bg.jpg": ("image/jpeg", 1_000_000) for number in V4_ACTORS},
    **{f"motion/{number:02}-actor.png": ("image/png", 1_000_000) for number in V4_ACTORS},
}
SCORED_FILES = {**EXPANDED_FILES, "effects.wav": ("audio/wav", 9_000_000)}


@lru_cache(maxsize=1)
def expected_scored_audio(original, plan_sha256):
    episode = read_first_episode()
    if episode["source_sha256"] != plan_sha256:
        raise ValueError("The locked episode changed")
    return render_scored_foley(original, episode["plan"])


@lru_cache(maxsize=1)
def expected_mouth_cues(original, plan_sha256):
    episode = read_first_episode()
    if episode["source_sha256"] != plan_sha256:
        raise ValueError("The locked episode changed")
    return mouth_cues(original, episode["plan"])


def bounded_read(path: Path, limit: int) -> bytes:
    before = plain_entry(path, S_ISREG)
    if before is None or not (0 < before.st_size <= limit) or before.st_nlink != 1:
        raise FileNotFoundError("Review file missing or unsafe")
    with path.open("rb") as file:
        opened = os.fstat(file.fileno())
        if not os.path.samestat(before, opened) or opened.st_mtime_ns != before.st_mtime_ns:
            raise FileNotFoundError("Review file changed")
        try:
            final_path = win32file.GetFinalPathNameByHandle(msvcrt.get_osfhandle(file.fileno()), 0)
        except pywintypes.error as error:
            raise OSError("Could not verify review file location") from error
        if os.path.normcase(final_path.removeprefix("\\\\?\\")) != os.path.normcase(str(path.absolute())):
            raise FileNotFoundError("Review file resolved outside its expected path")
        content = file.read(limit + 1)
    if len(content) != before.st_size:
        raise ValueError("Review file length changed")
    return content


class EpisodeAnimatic:
    def __init__(self, data_dir: Path, *, motion=False, expanded=False, scored=False, lip_sync=False, retimed=False,
                 reaction=False):
        self.data_dir = data_dir
        self.reaction = reaction
        self.retimed = retimed or reaction
        self.lip_sync = lip_sync or self.retimed
        self.scored = scored or self.lip_sync
        if self.scored:
            if reaction:
                package, self.path = REACTION_PACKAGE, REACTION_PATH
            elif retimed:
                package, self.path = RETIMED_PACKAGE, RETIMED_PATH
            elif lip_sync:
                package, self.path = LIP_SYNC_PACKAGE, LIP_SYNC_PATH
            else:
                package, self.path = SCORED_PACKAGE, SCORED_PATH
            layers = SCORED_FILES
            self.motion_shots, self.actors = list(V4_SHOTS), V4_ACTORS
        elif expanded:
            package, self.path, layers = EXPANDED_PACKAGE, EXPANDED_PATH, EXPANDED_FILES
            self.motion_shots, self.actors = list(V4_SHOTS), V4_ACTORS
        elif motion:
            package, self.path, layers = MOTION_PACKAGE, MOTION_PATH, MOTION_FILES
            self.motion_shots, self.actors = list(V3_SHOTS), V3_ACTORS
        else:
            package, self.path, layers = PACKAGE, PLAYER_PATH, {}
            self.motion_shots, self.actors = [], {}
        self.motion = bool(self.motion_shots)
        self.directory = data_dir / package
        self.package_files = {**PACKAGE_FILES, **layers}

    def manifest(self):
        if any(plain_entry(path, S_ISDIR) is None for path in (
            self.directory.parent, self.directory, self.directory / "shots",
        )):
            raise FileNotFoundError("No review package")
        if self.motion and plain_entry(self.directory / "motion", S_ISDIR) is None:
            raise FileNotFoundError("No motion layers")
        record = json.loads(bounded_read(self.directory / "manifest.json", 64_000))
        episode = read_first_episode()
        if (record["status"], record["plan_sha256"], record["fps"], record["frames"]) != (
            "ANIMATIC_REVIEW", episode["source_sha256"], 24, 2112,
        ):
            raise ValueError("Review package is not on the current episode")
        files = record["files"]
        if not all(re.fullmatch(r"[a-f0-9]{64}", files[name]) for name in self.package_files):
            raise ValueError("Invalid review digests")
        if not re.fullmatch(r"[a-f0-9]{64}", record["audio_review_sha256"]):
            raise ValueError("Invalid audio provenance")
        if self.motion:
            if record["animated_shots"] != self.motion_shots:
                raise ValueError("Unexpected motion scope")
            if not self.scored and record["scratch_effects"] != [8, 11]:
                raise ValueError("Unexpected motion or effects scope")
        elif files["dialogue.wav"] != record["audio_review_sha256"]:
            raise ValueError("Invalid audio provenance")
        if self.scored:
            source = self.data_dir / "VOAI-ep01-dialogue-review-v1"
            if plain_entry(source, S_ISDIR) is None:
                raise FileNotFoundError("Original dialogue review is missing")
            voice = json.loads(bounded_read(source / "manifest.json", 64_000))
            original_srt = record.get("source_subtitle_sha256") if self.retimed else files["dialogue.srt"]
            if (voice["status"], voice["plan_sha256"], voice["fps"], voice["frames"],
                voice["sha256"], voice["subtitle_preview"]["sha256"]) != (
                "LOCAL_CANDIDATE_REVIEW", record["plan_sha256"], 24, 2112,
                record["audio_review_sha256"], original_srt,
            ):
                raise ValueError("Scored review differs from the original dialogue receipt")
            trials = {str(item["shot"]): item["provider_trial_operation_id"] for item in voice["original_trials"]}
            if len(trials) != len(voice["original_trials"]) or trials != record["trial_operation_ids"]:
                raise ValueError("Scored review uses different voice trials")
        if self.lip_sync and record.get("lip_sync") != LIP_VERSION:
            raise ValueError("Unexpected mouth pose version")
        if self.retimed and record.get("subtitle_timing") != SUBTITLE_VERSION:
            raise ValueError("Unexpected subtitle timing version")
        if self.reaction:
            if record.get("reaction") != REACTION_VERSION:
                raise ValueError("Unexpected reaction performance version")
            verify_reaction_layer(files)
        return record, episode["plan"]

    def read(self, name, manifest):
        mime, limit = self.package_files[name]
        body = bounded_read(self.directory / name, limit)
        if sha256(body).hexdigest() != manifest["files"][name]:
            raise ValueError("Review file does not match manifest")
        return mime, body

    def cues(self, manifest, plan):
        _, body = self.read("cues.js", manifest)
        start = b"window.ls4Animatic = "
        if not body.startswith(start) or not body.endswith(b";\n"):
            raise ValueError("Expected generated cue data")
        data = json.loads(body[len(start):-2])
        if len(data["shots"]) != len(plan["shots"]):
            raise ValueError("Shot count differs from locked plan")
        timed = self.verified_subtitles(manifest, plan) if self.retimed else None
        cues = []
        for shot, candidate in zip(plan["shots"], data["shots"], strict=True):
            end = candidate["captionEnd"]
            if type(end) not in (int, float) or not shot["start_frame"] / 24 <= end <= shot["end_frame"] / 24:
                raise ValueError("Caption out of bounds")
            number = shot["number"]
            cues.append({
                "number": number, "start": shot["start_frame"], "end": shot["end_frame"],
                "direction": shot["picture"], "image": f"shots/{number:02}.jpg", "captionEnd": end,
                "caption": "\n".join(line["text"] for line in shot["dialogue"]),
            })
            if timed is not None:
                segments = timed.get(str(number), [])
                expected_end = segments[-1]["end_ms"] / 1000 if segments else shot["start_frame"] / 24
                if candidate.get("subtitles") != segments or end != expected_end:
                    raise ValueError("Caption timings do not match the verified subtitles")
                cues[-1]["subtitles"] = segments
        result = {"fps": 24, "frames": 2112, "shots": cues, "endCard": plan["end_card"]}
        if self.retimed:
            result["retimed_subtitles"] = True
        if self.motion:
            result["motion"] = self.motion_cues(data["motion"], cues)
        if self.scored:
            result["scored_sound"] = True
            result["motion"]["closing_fade"] = True
        if self.lip_sync:
            raw = self.original_dialogue(manifest)
            mouths = expected_mouth_cues(raw, manifest["plan_sha256"])
            if data["motion"].get("mouth") != mouths:
                raise ValueError("Mouth poses do not match the verified dialogue")
            result["motion"]["mouth"] = mouths
        if self.reaction:
            if data["motion"].get("reaction") != REACTION_VERSION:
                raise ValueError("Reaction cue differs from the performance version")
            result["motion"]["reaction"] = REACTION_VERSION
        return result

    def motion_cues(self, data, cues):
        if data["shots"] != self.motion_shots or set(data["envelopes"]) != set(map(str, self.actors)):
            raise ValueError("Unexpected motion cues")
        for number in self.actors:
            shot = cues[number - 1]
            levels = data["envelopes"][str(number)]
            if (not isinstance(levels, list) or len(levels) != shot["end"] - shot["start"]
                    or not all(type(level) in (int, float) and 0 <= level <= 1 for level in levels)):
                raise ValueError("Unusable motion envelope")
        return {"shots": self.motion_shots, "envelopes": data["envelopes"]}

    def status(self):
        try:
            manifest, plan = self.manifest()
            self.cues(manifest, plan)
            for name in self.package_files:
                if name not in ("cues.js", "effects.wav"):
                    _, body = self.read(name, manifest)
                    if name == "dialogue.wav":
                        self.validate_audio(manifest, plan, body)
        except (OSError, ValueError, TypeError, KeyError, EOFError, wave.Error):
            return {"available": False}
        result = {"available": True, "status": "ANIMATIC_REVIEW", "frames": 2112, "fps": 24, "path": self.path}
        if self.motion:
            result["motion_shots"] = self.motion_shots
        return result

    def validate_audio(self, manifest, plan, body):
        if self.scored:
            self.verify_scored_sound(manifest, mixed=body)
            return
        with wave.open(BytesIO(body), "rb") as audio:
            if (audio.getparams()[:4] != (1, 2, 48_000, 4_224_000)
                    or len(audio.readframes(4_224_001)) != 8_448_000):
                raise ValueError("Invalid 88-second review audio")
        if self.motion:
            self.verify_source_sound(manifest, plan, body)

    def original_dialogue(self, manifest):
        original = self.data_dir / "VOAI-ep01-dialogue-review-v1" / "ep01-dialogue-review-88s.wav"
        raw = bounded_read(original, 9_000_000)
        if sha256(raw).hexdigest() != manifest["audio_review_sha256"]:
            raise ValueError("Original dialogue changed")
        return raw

    def verified_subtitles(self, manifest, plan, *, rendered=None):
        source = self.data_dir / "VOAI-ep01-dialogue-review-v1" / "ep01-dialogue-review.srt"
        original = bounded_read(source, 64_000)
        if sha256(original).hexdigest() != manifest["source_subtitle_sha256"]:
            raise ValueError("Original subtitle file changed")
        self.original_dialogue(manifest)
        expected, cues = retime_subtitles(original, plan, manifest["audio_review_sha256"])
        if rendered is None:
            _, rendered = self.read("dialogue.srt", manifest)
        if rendered != expected:
            raise ValueError("Retimed subtitles do not match the verified source")
        return cues

    def verify_scored_sound(self, manifest, *, mixed=None, effects=None):
        raw = self.original_dialogue(manifest)
        expected_mix, expected_effects, design = expected_scored_audio(raw, manifest["plan_sha256"])
        if mixed is None:
            _, mixed = self.read("dialogue.wav", manifest)
        if effects is None:
            _, effects = self.read("effects.wav", manifest)
        if (mixed, effects, manifest["sound_design"]) != (expected_mix, expected_effects, design):
            raise ValueError("Scored mix does not match its source")

    def verify_source_sound(self, manifest, plan, mixed):
        raw = self.original_dialogue(manifest)
        with wave.open(BytesIO(raw), "rb") as source, wave.open(BytesIO(mixed), "rb") as review:
            if source.getparams()[:4] != review.getparams()[:4]:
                raise ValueError("Motion review changes soundtrack format")
            for shot in plan["shots"]:
                frames = (shot["end_frame"] - shot["start_frame"]) * 2000
                original_samples = source.readframes(frames)
                review_samples = review.readframes(frames)
                if len(original_samples) != frames * 2:
                    raise ValueError("Incomplete original audio")
                if (original_samples != review_samples) != (shot["number"] in (8, 11)):
                    raise ValueError("Motion effects differ outside their declared shots")

    def serve(self, suffix):
        if suffix == "motion.js" and self.motion:
            return "text/javascript; charset=utf-8", (PRODUCTION / "animatic_motion.js").read_bytes()
        if suffix in TEMPLATES:
            name, mime = TEMPLATES[suffix]
            content = (PRODUCTION / name).read_bytes()
            if not suffix:
                if not self.status()["available"]:
                    raise FileNotFoundError("No verified review package")
                script = b'<script defer src="motion.js"></script>' if self.motion else b''
                content = content.replace(b'<script defer src="cues.js"></script>', script)
            return mime, content
        if suffix != "cues.json" and (suffix == "cues.js" or suffix not in self.package_files):
            raise FileNotFoundError("Resource is not in the review set")
        manifest, plan = self.manifest()
        if suffix == "cues.json":
            return "application/json; charset=utf-8", json.dumps(self.cues(manifest, plan), ensure_ascii=False).encode()
        mime, content = self.read(suffix, manifest)
        if suffix == "dialogue.wav":
            self.validate_audio(manifest, plan, content)
        if suffix == "effects.wav":
            self.verify_scored_sound(manifest, effects=content)
        if suffix == "dialogue.srt" and self.retimed:
            self.verified_subtitles(manifest, plan, rendered=content)
        return mime, content
