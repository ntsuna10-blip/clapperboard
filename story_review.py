"""Read the original local review bundle emitted by adopted-story assembly."""
from hashlib import sha256
import json
from pathlib import Path
import re
from stat import S_ISDIR, S_ISREG

from comfy_reconcile import canonical_id
from content_index import digest_json
from episode_animatic import bounded_read
from episode_library import plain_entry
from episode_review import webvtt
from media_runtime import MAX_VIDEO_BYTES


STORY_REVIEW_PATH = "/api/story-reviews"
REVIEW_DIR = "story-reviews"
VIDEO_NAME = "story.mp4"
AUDIO_NAME = "soundtrack.wav"
SUBTITLE_NAME = "sound-captions.srt"
PHONE_NAME = "story-phone.mp4"
ASS_NAME = "sound-captions.ass"
DIALOGUE_NAME = "dialogue.wav"
FILES = {
    VIDEO_NAME: ("video/mp4", MAX_VIDEO_BYTES),
    AUDIO_NAME: ("audio/wav", 60 * 1024 * 1024),
    SUBTITLE_NAME: ("application/x-subrip; charset=utf-8", 128 * 1024),
}
STYLED_FILES = FILES | {
    ASS_NAME: ("text/plain; charset=utf-8", 256 * 1024),
    DIALOGUE_NAME: FILES[AUDIO_NAME],
}


def bundle_dir(data, operation):
    return Path(data).absolute() / REVIEW_DIR / canonical_id(operation)


def phone_review_dir(data, receipt):
    return Path(data).absolute() / "story-phone-reviews" / digest_json(receipt)


def story_phone_fields(data, receipt):
    bundle = phone_review_dir(data, receipt)
    if any(plain_entry(folder, S_ISDIR) is None for folder in (bundle, *bundle.parents)):
        raise FileNotFoundError("Phone review file is unavailable")
    proof = json.loads(bounded_read(bundle / "receipt.json", 8192))
    if (proof["bundle_sha256"], proof["source_mp4_sha256"], proof["source_srt_sha256"],
            proof["av_copy_verified"], proof["caption_round_trip"], proof["full_decode"]) != (
            digest_json(receipt), receipt["files"][VIDEO_NAME], receipt["files"][SUBTITLE_NAME], True, "PASS", "PASS"):
        raise ValueError("Phone review proof differs from the original bundle")
    file = bundle / PHONE_NAME
    if (not re.fullmatch(r"[a-f0-9]{64}", proof["sha256"])
            or type(proof["bytes"]) is not int or not 0 < proof["bytes"] <= MAX_VIDEO_BYTES):
        raise ValueError("Phone review bytes differ from their receipt")
    return file, proof


def read_story_phone(data, receipt, *, check_only=False):
    file, proof = story_phone_fields(data, receipt)
    if check_only:
        info = plain_entry(file, S_ISREG)
        if info is None or info.st_nlink != 1 or info.st_size != proof["bytes"] or not 0 < info.st_size <= MAX_VIDEO_BYTES:
            raise ValueError("Phone review bytes differ from their receipt")
        return True
    body = bounded_read(file, MAX_VIDEO_BYTES)
    if body[4:8] != b"ftyp" or len(body) != proof["bytes"] or sha256(body).hexdigest() != proof["sha256"]:
        raise ValueError("Phone review bytes differ from their receipt")
    return "video/mp4", body


def story_video_file(data, operation, name, receipt):
    if name == PHONE_NAME:
        file, proof = story_phone_fields(data, receipt)
        return file, proof["sha256"], proof["bytes"]
    if name == VIDEO_NAME:
        return bundle_dir(data, operation) / VIDEO_NAME, receipt["files"][VIDEO_NAME], None
    raise ValueError("Unknown story video")


def read_receipt(data, operation):
    bundle = bundle_dir(data, operation)
    if any(plain_entry(folder, S_ISDIR) is None for folder in (bundle, *bundle.parents)):
        raise FileNotFoundError("Original review bundle is unavailable")
    receipt = json.loads(bounded_read(bundle / "receipt.json", 512 * 1024))
    if ((receipt.get("review_operation_id"), receipt.get("status"), receipt.get("full_decode"))
            != (operation, "ASSEMBLED_FOR_REVIEW", "PASS")
            or set(receipt["files"]) != (STYLED_FILES if receipt.get("caption_style") == "white-v1" else FILES).keys()
            or any(not re.fullmatch(r"[a-f0-9]{64}", digest) for digest in receipt["files"].values())):
        raise ValueError("Review receipt does not match the original bundle")
    canonical_id(receipt["cut_operation_id"])
    canonical_id(receipt["story_operation_id"])
    return receipt


def read_file(data, operation, name, *, receipt=None):
    if name == "captions.vtt":
        _, subtitles = read_file(data, operation, SUBTITLE_NAME, receipt=receipt)
        return "text/vtt; charset=utf-8", webvtt(subtitles)
    receipt = read_receipt(data, operation) if receipt is None else receipt
    if name not in receipt["files"] or name not in STYLED_FILES:
        raise ValueError("Unknown review artifact")
    mime, limit = STYLED_FILES[name]
    body = bounded_read(bundle_dir(data, operation) / name, limit)
    if sha256(body).hexdigest() != receipt["files"][name]:
        raise ValueError("Review artifact bytes changed")
    return mime, body
