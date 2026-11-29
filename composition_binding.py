"""Verify and bind an existing, complete native assembly to a workflow."""

import json
import re

from content_index import digest_json
from episode_review import ComfyEpisodeReview, FILES, SOURCES_NAME, WAV_NAME


COMPOSE_PATH = "/api/production/first-episode/compositions"
PACKAGES = "EP01-compositions"
SUBTITLE = "ep01-dialogue-review.srt"
FONT = "NotoSansTC-VF.ttf"


def checked_bundle(root, row):
    package = ComfyEpisodeReview(root, directory=root / PACKAGES / row["operation_id"])
    record = package.package_manifest()
    snapshot = json.loads(row["snapshot_json"])
    if record.get("assembly_request") != {"operation_id": row["operation_id"], "snapshot_sha256": digest_json(snapshot)}:
        raise ValueError("Composition bundle does not match the scheduled request")
    if record["files"][WAV_NAME] != snapshot["dialogue_track"]["sha256"]:
        raise ValueError("The independent dialogue does not match the frozen track")
    for name in record["files"]:
        package.read(name, record)
    _, inventory = package.read(SOURCES_NAME, record)
    sources = json.loads(inventory)
    if any(sources.get(key) != value for key, value in snapshot.items() if key != "composition_inputs"):
        raise ValueError("Composition output differs from its frozen source receipts")
    inputs = snapshot["composition_inputs"]
    if (sources["input_subtitle_sha256"], sources["end_card"]["font_sha256"]) != (inputs[SUBTITLE], inputs[FONT]):
        raise ValueError("Composition styling inputs differ from the original request")
    return package, record


def read_score_binding(package, manifest, episode):
    _, inventory = package.read(SOURCES_NAME, manifest)
    sources = json.loads(inventory)
    cue = sources["sound_design"]["music"]
    mixed = sources["mixed_audio_sha256"]
    shot, = (item for item in episode["plan"]["shots"] if item["number"] == cue["shot"])
    if (any(type(cue[key]) is not int for key in ("shot", "start_frame", "end_frame"))
            or not shot["start_frame"] <= cue["start_frame"] < cue["end_frame"] <= shot["end_frame"]
            or not re.fullmatch(r"[a-f0-9]{64}", mixed)):
        raise ValueError("Invalid original score binding")
    return {"cue": cue, "mixed_audio_sha256": mixed}


def pin_existing_composition(db, root, operation, snapshot):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='episode_compositions_v1'").fetchone():
        return None
    row = db.execute("""
        SELECT * FROM episode_compositions_v1 WHERE operation_id=? AND status='SUCCEEDED'
    """, (operation,)).fetchone()
    if row is None:
        return None
    try:
        cut = json.loads(row["snapshot_json"])
        episode = snapshot["episode"]
        if ((cut["source_sha256"], cut["video"], cut["reference_bindings"], cut["dialogue_track"]) != (
                episode["source_sha256"], episode["plan"]["video"], snapshot["reference_bindings"],
                snapshot["dialogue_track"])
                or cut["status"] != "READY_FOR_ASSEMBLY" or cut["blockers"] or cut["missing_frames_by_shot"]
                or len(cut["segments"]) != len(episode["plan"]["shots"])):
            return None
        package, manifest = checked_bundle(root, row)
        if (digest_json(manifest) != row["bundle_sha256"] or set(manifest["files"]) != set(FILES)
                or manifest["technical_checks"]["full_decode"] != "PASS"):
            return None
        binding = {
            "operation_id": operation, "bundle_sha256": row["bundle_sha256"], "source_operation_id": cut["operation_id"],
            "cut_sha256": digest_json(cut), "segments": cut["segments"], "files": manifest["files"],
        }
        if any(node["kind"] == "music" for node in snapshot.get("workflow", {}).get("nodes", ())):
            binding["music"] = read_score_binding(package, manifest, episode)
        return binding
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def composition_pin_matches(db, root, snapshot):
    binding = snapshot.get("composition_binding")
    return bool(binding and pin_existing_composition(db, root, binding["operation_id"], snapshot) == binding)


def queue_bound_composition(db, operation, binding):
    row = db.execute("""
        SELECT request_json, snapshot_json FROM episode_compositions_v1
        WHERE operation_id=? AND status='SUCCEEDED' AND bundle_sha256=?
    """, (binding["operation_id"], binding["bundle_sha256"])).fetchone()
    if row is None or digest_json(json.loads(row["snapshot_json"])) != binding["cut_sha256"]:
        raise ValueError("Native composition source changed")
    request = json.loads(row["request_json"])
    if request["operation_id"] != binding["operation_id"] or request["source_operation_id"] != binding["source_operation_id"]:
        raise ValueError("Native composition source changed")
    request["operation_id"] = operation
    db.execute("INSERT INTO episode_compositions_v1 VALUES (?,?,?,'QUEUED',NULL,NULL)",
               (operation, json.dumps(request), row["snapshot_json"]))
