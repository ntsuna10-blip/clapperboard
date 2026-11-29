"""Build a local delivery inventory from the versioned cut and its immutable asset receipts."""

from contextlib import closing
from hashlib import sha256
import json
import sqlite3

from content_index import digest_json
from episode_assets import checked_reference
from episode_audio import complete_track
from episode_review import COMFY_REVIEW, MP4_NAME, SOURCES_NAME
from production_plan import read_first_episode


DELIVERY_MANIFEST = "ep01-delivery-inventory.json"


def usage(snapshot):
    return {"recorded_source": snapshot["source"], "recorded_rights": snapshot["rights"],
            "local_use_confirmed": snapshot["local_use_confirmed"] is True}


def delivery_manifest(root, review, record):
    if record["status"] != COMFY_REVIEW:
        raise ValueError("The inventory requires a verified Comfy cut")
    _, contents = review.read(SOURCES_NAME, record)
    sources = json.loads(contents)
    episode = read_first_episode()
    plan = episode["plan"]
    if (sources["source_sha256"] != episode["source_sha256"]
            or set(sources["reference_bindings"]) != set(plan["references"])
            or [(s["shot"], s["start_frame"], s["end_frame"]) for s in sources["segments"]]
            != [(s["number"], s["start_frame"], s["end_frame"]) for s in plan["shots"]]):
        raise ValueError("The delivery inventory requires the complete locked episode")
    reference_records = []
    voice_records = []
    uri = (root / "receipts.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("BEGIN")
        for slot, binding in sources["reference_bindings"].items():
            row = db.execute("""SELECT operation_id, revision, receipt_json, media
                              FROM first_episode_assets WHERE operation_id=?""", (binding["operation_id"],)).fetchone()
            if row is None or checked_reference(row, source_sha256=episode["source_sha256"], slot=slot) != binding:
                raise ValueError("The pinned reference receipt did not match")
            snapshot = json.loads(row[2])["snapshot"]
            reference_records.append({"slot": slot, **binding, **usage(snapshot)})

        pin = sources["dialogue_track"]
        track, _ = complete_track(db, pin["operation_id"], episode)
        if track != pin:
            raise ValueError("The pinned dialogue track did not match")
        raw = db.execute("SELECT receipt_json FROM episode_dialogue_tracks WHERE operation_id=?",
                         (pin["operation_id"],)).fetchone()[0]
        for cue in json.loads(raw)["selection"]["cues"]:
            pinned = cue["asset"]
            if pinned is None:
                continue
            row = db.execute("SELECT receipt_json,media FROM first_episode_assets WHERE operation_id=?",
                             (pinned["operation_id"],)).fetchone()
            snapshot = pinned["snapshot"]
            if (row is None or json.loads(row[0]) != pinned or pinned["status"] != "SAVED"
                    or snapshot["source_sha256"] != episode["source_sha256"]
                    or snapshot["slot"] != f'audio-{cue["shot"]:02}'
                    or snapshot["local_use_confirmed"] is not True
                    or sha256(row[1]).hexdigest() != snapshot["asset"]["sha256"]):
                raise ValueError("A pinned dialogue clip did not match its receipt")
            voice_records.append({"shot": cue["shot"], "operation_id": pinned["operation_id"],
                                  "sha256": snapshot["asset"]["sha256"], **usage(snapshot)})

    shots = [{"shot": s["shot"], "job_id": s["job_id"], "provider_job_id": s["provider_job_id"],
              "sha256": s["sha256"], "graph_sha256": s["graph_sha256"],
              "frame_range": [s["start_frame"], s["end_frame"]],
              "comfy_version": s["render_provenance"]["version"],
              "weight_filenames": s["render_provenance"]["weight_filenames"]}
             for s in sources["segments"]]
    return {
        "schema_version": 1, "bundle_sha256": digest_json(record), "story": sources["story"],
        "production_operation_id": record["operation_id"], "files_sha256": record["files"],
        "references": reference_records, "dialogue_track": track, "dialogue_clips": voice_records,
        "shots": shots, "sound_design": sources["sound_design"], "end_card": sources.get("end_card"),
        "audio_video_sha256": record["files"][MP4_NAME],
        "external_release_clearance": "NOT_VERIFIED",
    }
