"""Trace the locked episode's review assets to their approved inputs."""
from hashlib import file_digest, sha256
from pathlib import Path
import re
from uuid import UUID

if __package__:
    from .lip_sync import VERSION as LIP_VERSION
    from .motion_profile import REACTION_VERSION, verify_reaction_layer
    from .review_subtitles import MEASURED_DRY_SHA256, VERSION as SUBTITLE_VERSION
else:
    from lip_sync import VERSION as LIP_VERSION
    from motion_profile import REACTION_VERSION, verify_reaction_layer
    from review_subtitles import MEASURED_DRY_SHA256, VERSION as SUBTITLE_VERSION


HERE = Path(__file__).resolve().parent
SOURCE_FILES = (
    "render_l01.py", "render_p01.py", "render_story_panels.py", "motion_assets.py", "motion_profile.py",
    "animatic_motion.js", "animatic_player.js", "animatic_player.html", "animatic_player.css",
    "episode_foley.py", "episode_score.py", "build_animatic.py", "source_inventory.py",
)
RIGHTS = {
    "picture_and_sound_effects": "LS4_PROJECT_ORIGINAL",
    "dialogue_source": "VOAI_SAVED_TRIALS",
    "publication_clearance": "PENDING_REVIEW",
}


def story_record(plan, plan_sha256):
    return {
        "title": plan["title"], "episode_title": plan["episode_title"], "version": plan["story_version"],
        "plan_sha256": plan_sha256, "video": plan["video"],
    }


def picture_record(plan):
    return {
        "source": "LS4_PROJECT_ORIGINAL", "reference_ids": sorted(plan["references"]),
        "shot_continuity_references": {str(shot["number"]): shot["references"] for shot in plan["shots"]},
        "type": "LIMITED_ANIMATION_REVIEW",
    }


def safe_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def check_points(trials, reported, cap):
    points = [item["used_points"] for item in trials]
    if (type(reported) is not int or type(cap) is not int or not 0 < reported <= cap <= 500
            or any(type(amount) is not int or amount <= 0 for amount in points)
            or sum(points) != reported):
        raise ValueError("VOAI trial charges differ from the review record")


def checked_clip(review, name, digest):
    if (not isinstance(name, str) or not name.lower().endswith(".wav") or len(name) > 160
            or any(character in name for character in "/\\:")):
        raise ValueError("Invalid VOAI trial filename")
    clip = review / name
    if clip.is_symlink() or clip.resolve().parent != review or not clip.is_file():
        raise ValueError("VOAI trial clip is missing or outside its review")
    if not 0 < clip.stat().st_size <= 3_000_000:
        raise ValueError("Unexpected VOAI trial clip size")
    with clip.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("VOAI trial clip does not match its receipt")


def source_inventory(review, plan, voice, voice_receipt, *, lip_sync=False, retimed=False):
    review = review.resolve()
    if voice["status"] != "LOCAL_CANDIDATE_REVIEW":
        raise ValueError("Expected the reviewed local VOAI source")
    shots = {shot["number"]: shot for shot in plan["shots"]}
    cast = {character: voice["voice_cast"][character] for character in ("C01", "C02")}
    if any(not isinstance(speaker, str) or not 0 < len(speaker) <= 64 for speaker in cast.values()):
        raise ValueError("Invalid original voice cast")
    trials = []
    for trial in sorted(voice["original_trials"], key=lambda item: item["shot"]):
        shot = shots[trial["shot"]]
        operation = UUID(trial["provider_trial_operation_id"])
        if operation.version != 4 or str(operation) != trial["provider_trial_operation_id"]:
            raise ValueError("Invalid original trial ID")
        checked_clip(review, trial["source_wav"], trial["source_sha256"])
        checked_clip(review, trial["preview_input"], trial["preview_input_sha256"])
        trials.append({
            "shot": shot["number"], "speakers": sorted({line["speaker"] for line in shot["dialogue"]}),
            "timecode_frames": [shot["start_frame"], shot["end_frame"]],
            "provider_trial_operation_id": str(operation), "used_points": trial["used_points"],
            "original_clip_sha256": trial["source_sha256"], "edited_clip_sha256": trial["preview_input_sha256"],
            "edit_status": "REVIEW_TIMING_EDIT" if trial["preview_input_sha256"] != trial["source_sha256"] else "ORIGINAL",
        })
    if trials and (len({item["provider_trial_operation_id"] for item in trials}) != len(trials)
                   or len({item["shot"] for item in trials}) != len(trials)):
        raise ValueError("Duplicate VOAI trial identity")
    check_points(trials, voice["confirmed_used_points"], voice["voai_episode_cap_points"])
    return {
        "schema_version": 1, "status": "ANIMATIC_REVIEW",
        "story": story_record(plan, voice["plan_sha256"]),
        "picture": picture_record(plan),
        "dialogue": {
            "provider": "VOAI", "cast": cast, "source_receipt_sha256": sha256(voice_receipt).hexdigest(),
            "dry_wav_sha256": voice["sha256"], "trials": trials,
            "confirmed_used_points": voice["confirmed_used_points"],
            "cap_points": voice["voai_episode_cap_points"],
        },
        "subtitles": {"language": "zh-TW", "srt_sha256": voice["subtitle_preview"]["sha256"]},
        "rights": RIGHTS.copy(),
        "renderer_sources_sha256": {name: sha256((HERE / name).read_bytes()).hexdigest()
                                    for name in SOURCE_FILES + (("lip_sync.py",) if lip_sync else ())
                                    + (("review_subtitles.py",) if retimed else ())},
    }


def validate_inventory(data, source, plan, voice_sha, srt_sha, files_allowed):
    if set(data) != {
        "schema_version", "status", "story", "picture", "dialogue", "subtitles", "rights",
        "renderer_sources_sha256", "sound", "review_files_sha256",
    } or (data["schema_version"], data["status"], data["story"], data["picture"], data["rights"]) != (
        1, "ANIMATIC_REVIEW", story_record(plan, source["plan_sha256"]), picture_record(plan), RIGHTS,
    ):
        raise ValueError("Invalid inventory contract")
    sound = source["sound_design"]
    if data["sound"] != {"source": "LS4_PROJECT_ORIGINAL", "effects_version": sound["version"],
                         "score_version": sound["music"]["version"]} or not re.fullmatch(
        r"ep01-foley-v[0-9]+", sound["version"]
    ) or not re.fullmatch(r"ep01-closing-score-v[0-9]+", sound["music"]["version"]):
        raise ValueError("Invalid sound provenance")
    subtitles = {"language": "zh-TW", "srt_sha256": srt_sha}
    if source.get("subtitle_timing") == SUBTITLE_VERSION:
        if (source.get("lip_sync") != LIP_VERSION or voice_sha != MEASURED_DRY_SHA256
                or not safe_digest(source.get("source_subtitle_sha256"))):
            raise ValueError("Invalid original subtitle provenance")
        subtitles.update({"retiming": SUBTITLE_VERSION, "source_srt_sha256": source["source_subtitle_sha256"]})
    elif "subtitle_timing" in source:
        raise ValueError("Unknown retiming version")
    if "reaction" in source:
        if source["reaction"] != REACTION_VERSION or source.get("subtitle_timing") != SUBTITLE_VERSION:
            raise ValueError("Invalid reaction performance provenance")
        verify_reaction_layer(source["files"])
    if data["subtitles"] != subtitles:
        raise ValueError("Invalid subtitle provenance")
    renderer_files = data["renderer_sources_sha256"]
    asset_files = data["review_files_sha256"]
    expected_assets = {name: digest for name, digest in source["files"].items() if name != "sources.json"}
    lip_version = source.get("lip_sync")
    renderer_names = set(SOURCE_FILES) | ({"lip_sync.py"} if lip_version == LIP_VERSION else set())
    if source.get("subtitle_timing") == SUBTITLE_VERSION:
        renderer_names.add("review_subtitles.py")
    if (lip_version not in {None, LIP_VERSION} or set(renderer_files) != renderer_names or set(asset_files) != files_allowed
            or asset_files != expected_assets
            or not all(safe_digest(digest) for digest in (*renderer_files.values(), *asset_files.values()))):
        raise ValueError("Invalid source file provenance")
    dialogue = data["dialogue"]
    if set(dialogue) != {
        "provider", "cast", "source_receipt_sha256", "dry_wav_sha256", "trials", "confirmed_used_points", "cap_points",
    } or dialogue["provider"] != "VOAI" or dialogue["dry_wav_sha256"] != voice_sha:
        raise ValueError("Invalid original dialogue provenance")
    cast = dialogue["cast"]
    if (set(cast) != {"C01", "C02"}
            or any(not isinstance(name, str) or not 0 < len(name) <= 64 or any(c in name for c in "/\\:")
                   or any(ord(c) < 32 for c in name) for name in cast.values())
            or not safe_digest(dialogue["source_receipt_sha256"])):
        raise ValueError("Invalid original cast")
    spoken = {shot["number"]: shot for shot in plan["shots"] if shot["dialogue"]}
    trials = dialogue["trials"]
    if ([item["shot"] for item in trials] != sorted(spoken)
            or len({item["provider_trial_operation_id"] for item in trials}) != len(spoken)):
        raise ValueError("A spoken shot lacks its original trial")
    for item in trials:
        shot = spoken[item["shot"]]
        operation = str(UUID(item["provider_trial_operation_id"], version=4))
        if set(item) != {
            "shot", "speakers", "timecode_frames", "provider_trial_operation_id", "used_points",
            "original_clip_sha256", "edited_clip_sha256", "edit_status",
        } or (item["speakers"], item["timecode_frames"], item["provider_trial_operation_id"]) != (
            sorted({line["speaker"] for line in shot["dialogue"]}), [shot["start_frame"], shot["end_frame"]],
            source["trial_operation_ids"][str(item["shot"])],
        ) or operation != item["provider_trial_operation_id"]:
            raise ValueError("Invalid trial identity or timing")
        original, edited = item["original_clip_sha256"], item["edited_clip_sha256"]
        if not safe_digest(original) or not safe_digest(edited) or item["edit_status"] != (
            "ORIGINAL" if original == edited else "REVIEW_TIMING_EDIT"
        ):
            raise ValueError("Invalid trial clip provenance")
    if dialogue["confirmed_used_points"] != source["confirmed_used_points"]:
        raise ValueError("Inventory charges differ from the source")
    check_points(trials, dialogue["confirmed_used_points"], dialogue["cap_points"])
