"""Frame-aligned, versioned dialogue preview for the first episode."""
from array import array
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import sqlite3
import sys
import wave

from pydantic import UUID4

from episode_assets import DIGEST, EpisodeAssets
from production_plan import PlanRecord, read_first_episode

AUDIO_PATH = "/api/production/first-episode/dialogue-track"
RATE = 48000


class TrackRequest(PlanRecord):
    operation_id: UUID4
    selection_sha256: DIGEST
    allow_gaps: bool


class TrackConflict(ValueError):
    pass


def decode_clip(content: bytes, expected: dict) -> array:
    if sha256(content).hexdigest() != expected["sha256"]:
        raise ValueError("Recorded audio hash mismatch")
    with wave.open(BytesIO(content), "rb") as source:
        channels, width, rate, frames = source.getparams()[:4]
        if (width != 2 or channels not in (1, 2) or not 16000 <= rate <= RATE or frames <= 0
                or (channels, rate, frames) != (
                    expected["channels"], expected["sample_rate"], expected["sample_frames"],
                )):
            raise ValueError("Recorded WAV properties mismatch")
        raw = source.readframes(frames + 1)
        if len(raw) != frames * channels * 2:
            raise ValueError("Recorded WAV samples are incomplete")
    samples = array("h")
    samples.frombytes(raw)
    if sys.byteorder != "little":
        samples.byteswap()
    if channels == 2:
        samples = array("h", ((samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples), 2)))
    if rate == RATE:
        return samples

    resampled = array("h")
    for index in range((frames * RATE + rate - 1) // rate):
        left, frac = divmod(index * rate, RATE)
        right = min(left + 1, frames - 1)
        resampled.append((samples[left] * (RATE - frac) + samples[right] * frac) // RATE)
    return resampled


def complete_track(db, operation, episode):
    row = db.execute("SELECT receipt_json, audio FROM episode_dialogue_tracks WHERE operation_id=?", (operation,)).fetchone()
    if row is None:
        raise ValueError("No saved dialogue track")
    receipt = json.loads(row[0])
    audio = row[1]
    selection, metadata = receipt["selection"], receipt["audio"]
    expected_selection = sha256(json.dumps({key: value for key, value in selection.items() if key != "selection_sha256"},
                                           sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    plan = episode["plan"]
    if ((receipt["operation_id"], receipt["status"], selection["source_sha256"], selection["missing_dialogue"],
         selection["fps"], selection["frames"], selection["sample_rate"], selection["channels"],
         selection["sample_width"], metadata["media_type"]) != (
        operation, "DIALOGUE_PREVIEW", episode["source_sha256"], [], plan["video"]["fps"], plan["video"]["frames"], RATE, 1, 2, "audio/wav",
    ) or len(selection["cues"]) != len(plan["shots"])
        or selection["selection_sha256"] != expected_selection or receipt["request"]["selection_sha256"] != expected_selection):
        raise ValueError("Dialogue track has missing cues or belongs to another episode")
    for cue, shot in zip(selection["cues"], plan["shots"], strict=True):
        if ((cue["shot"], cue["start_frame"], cue["end_frame"], cue["spoken"], cue["asset"] is not None) != (
                shot["number"], shot["start_frame"], shot["end_frame"], bool(shot["dialogue"]), bool(shot["dialogue"]),
        )):
            raise ValueError("Dialogue cue is outside the locked timeline")
    frames = selection["frames"] * RATE // selection["fps"]
    if type(audio) is not bytes or len(audio) != metadata["size_bytes"] or sha256(audio).hexdigest() != metadata["sha256"]:
        raise ValueError("Saved dialogue track bytes changed")
    try:
        with wave.open(BytesIO(audio), "rb") as clip:
            samples = clip.readframes(frames + 1)
            if clip.getparams()[:4] != (1, 2, RATE, frames) or len(samples) != frames * 2:
                raise ValueError("Saved dialogue track WAV does not span the episode")
    except (wave.Error, EOFError) as error:
        raise ValueError("Saved dialogue track WAV is damaged") from error
    scale = RATE // selection["fps"] * 2
    if any(cue["spoken"] and not any(samples[cue["start_frame"] * scale:cue["end_frame"] * scale]) for cue in selection["cues"]):
        raise ValueError("Saved dialogue track has a silent spoken cue")
    return {"operation_id": operation, "sha256": metadata["sha256"], "duration_frames": selection["frames"],
            "selection_sha256": expected_selection}, audio


class EpisodeAudio:
    def __init__(self, assets: EpisodeAssets):
        self.assets = assets
        self.db_uri = assets.db_uri
        with closing(self.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS episode_dialogue_tracks (
                    operation_id TEXT PRIMARY KEY NOT NULL,
                    receipt_json TEXT NOT NULL,
                    audio BLOB NOT NULL
                )
            """)

    def connect(self, mode="rw"):
        return sqlite3.connect(f"{self.db_uri}?mode={mode}", uri=True)

    def preview(self):
        source = read_first_episode()
        source_hash = source["source_sha256"]
        plan = source["plan"]
        assets = self.assets.current(source_hash)
        cues = []
        missing = []
        for shot in plan["shots"]:
            number = shot["number"]
            asset = assets.get(f"audio-{number:02}") if shot["dialogue"] else None
            if asset is None and shot["dialogue"]:
                missing.append(number)
            cues.append({
                "shot": number, "start_frame": shot["start_frame"], "end_frame": shot["end_frame"],
                "spoken": bool(shot["dialogue"]), "asset": asset,
            })
        selection = {
            "source_sha256": source_hash, "fps": plan["video"]["fps"], "frames": plan["video"]["frames"],
            "sample_rate": RATE, "channels": 1, "sample_width": 2,
            "cues": cues, "missing_dialogue": missing,
        }
        digest = sha256(json.dumps(selection, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        return {**selection, "selection_sha256": digest}

    @staticmethod
    def find(db, operation):
        row = db.execute("SELECT receipt_json FROM episode_dialogue_tracks WHERE operation_id=?", (operation,)).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def replay(original, request):
        if original["request"] != request:
            raise TrackConflict("這個操作 ID 已保存不同的音軌，請查原收據。")
        return original

    def get(self, operation):
        with closing(self.connect("ro")) as db:
            return self.find(db, operation) or {"operation_id": operation, "status": "UNKNOWN"}

    def media(self, operation):
        with closing(self.connect("ro")) as db:
            row = db.execute(
                "SELECT receipt_json, audio FROM episode_dialogue_tracks WHERE operation_id=?", (operation,),
            ).fetchone()
        if row is None:
            return None
        receipt, audio = row
        if sha256(audio).hexdigest() != json.loads(receipt)["audio"]["sha256"]:
            raise ValueError("Saved audio track hash mismatch")
        return audio

    def build(self, request: TrackRequest):
        operation = str(request.operation_id)
        settings = request.model_dump(mode="json", exclude={"operation_id"})
        original = self.get(operation)
        if original["status"] != "UNKNOWN":
            return self.replay(original, settings)

        selection = self.preview()
        if selection["selection_sha256"] != request.selection_sha256:
            raise TrackConflict("素材版本已變更，請重新預檢音軌。")
        if not any(cue["asset"] for cue in selection["cues"]):
            raise TrackConflict("請先採用至少一段逐鏡音檔。")
        if selection["missing_dialogue"] and not request.allow_gaps:
            raise TrackConflict("仍缺逐鏡台詞音檔。可明確選擇輸出含靜音的試聽草稿。")
        audio = self.assemble(selection)
        result = {
            "operation_id": operation,
            "status": "PARTIAL_AUDIO_PREVIEW" if selection["missing_dialogue"] else "DIALOGUE_PREVIEW",
            "request": settings, "selection": selection,
            "audio": {
                "media_type": "audio/wav", "sha256": sha256(audio).hexdigest(), "size_bytes": len(audio),
            },
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            original = self.find(db, operation)
            if original:
                return self.replay(original, settings)
            db.execute("INSERT INTO episode_dialogue_tracks VALUES (?, ?, ?)", (
                operation, json.dumps(result, ensure_ascii=False), audio,
            ))
        return result

    def assemble(self, selection):
        scale = RATE // selection["fps"]
        samples = array("h", [0]) * (selection["frames"] * scale)
        for cue in selection["cues"]:
            asset = cue["asset"]
            if not asset:
                continue
            media = self.assets.media(asset["operation_id"])
            if media is None or media[0] != "audio/wav":
                raise ValueError("Audio asset unavailable")
            clip = decode_clip(media[1], asset["snapshot"]["asset"])
            start = cue["start_frame"] * scale
            if start + len(clip) > cue["end_frame"] * scale:
                raise ValueError("Audio asset extends beyond frozen cue")
            samples[start:start + len(clip)] = clip

        if sys.byteorder != "little":
            samples.byteswap()
        stream = BytesIO()
        with wave.open(stream, "wb") as output:
            output.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            output.writeframes(samples.tobytes())
        return stream.getvalue()
