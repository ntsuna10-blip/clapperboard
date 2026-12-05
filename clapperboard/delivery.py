"""Discover formal deliveries and record user decisions against immutable receipts."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys

from clapperboard import audio_check, integrity, visual, work
from clapperboard.produce import ProduceError, sha256, write_json

HASH = re.compile(r"[0-9a-f]{64}")
WORK = r"[a-z0-9]+(?:-[a-z0-9]+)*"
TAKE = r"[a-zA-Z0-9_-]+"
SCHEMA = "clapperboard-user-delivery-review/1"
DECISIONS = {"ACCEPT": "ACCEPTED", "REJECT": "REJECTED"}


def receipt_paths():
    runs = work.ROOT.resolve() / "runs"
    for path in runs.glob("works/*/*/delivery/receipt.json"):
        owner, take = path.parts[-4:-2]
        if re.fullmatch(WORK, owner) and re.fullmatch(TAKE, take):
            yield owner, path
    for path in runs.glob("works/*/assembly/*/cut.edit/*/receipt.json"):
        owner, _, cut, _, edit = path.parts[-6:-1]
        if re.fullmatch(WORK, owner) and HASH.fullmatch(cut) and HASH.fullmatch(edit):
            yield owner, path
    for path in runs.glob("*-delivery/receipt.json"):
        yield None, path


def artifact(folder, item, suffixes, check):
    path = Path(check["path"])
    if path.parent != folder or path.suffix.lower() not in suffixes or path.resolve() != path:
        raise ValueError("Invalid delivery media path")
    return {**item, "path": str(path), "available": check["state"] == "COMPLETED"}


def review_path(row):
    return Path(row["receipt"]).with_name(f'user-review-{row["id"]}.json')


def pins(row):
    return {f"{kind}_sha256": item["sha256"] for kind, item in row["outputs"].items()}


def history(row):
    path = review_path(row)
    if path.resolve() != path:
        raise ValueError("Invalid user review location")
    if not path.exists():
        return []
    record = json.loads(path.read_bytes())
    events = record["history"]
    if (record["schema"] != SCHEMA or record["receipt_sha256"] != row["id"]
            or record["work"] != row["work"] or record["outputs"] != pins(row)
            or not isinstance(events, list)
            or any(item["actor"] != "USER" or item["status"] not in DECISIONS.values() for item in events)):
        raise ValueError("User review does not match this delivery")
    return events


def acceptance(row, legacy):
    events = history(row)
    if events:
        return events[-1], events
    if (isinstance(legacy, dict) and legacy.get("status") in DECISIONS.values()
            and all(legacy.get(key) == checksum for key, checksum in pins(row).items())):
        return legacy, events
    return {"status": "PENDING"}, events


def summary(row):
    video = row["outputs"].get("video", {})
    path = Path(row["receipt"]).with_name("audio-check.json")
    if not video.get("available"):
        return "UNVERIFIED", None
    try:
        if path.resolve() != path:
            return "UNVERIFIED", None
        if not path.is_file():
            return "MISSING", None
        record = json.loads(path.read_bytes())
        if (record["schema"] != "clapperboard-audio-check/1" or record["basis"] != "decoded_delivery"
                or Path(record["source"]) != Path(video["path"])):
            return "UNVERIFIED", None
        source = record.get("source_sha256")
        if not isinstance(source, str) or not HASH.fullmatch(source.lower()):
            return "UNVERIFIED", None
        if source.lower() != video["sha256"].lower():
            return "STALE", None
        metrics = {key: record[key] for key in ("integrated_lufs", "true_peak_dbtp")}
        if any(value is not None and (type(value) not in (int, float) or not math.isfinite(value))
               for value in metrics.values()):
            return "UNVERIFIED", None
        warnings = record["warnings"]
        if isinstance(warnings, list) and all(isinstance(item, str) for item in warnings):
            return "VERIFIED", metrics | {"warnings": warnings}
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        pass
    return "UNVERIFIED", None


def describe(owner, path):
    if path.resolve() != path or not path.is_file():
        raise ValueError("Unconfined delivery receipt")
    raw = path.read_bytes()
    data = json.loads(raw)
    if owner is None:
        owner = data.get("work") or ""
        prefix = owner + "-"
        suffix = "-delivery"
        name = path.parent.name
        if (not re.fullmatch(WORK, owner) or not name.startswith(prefix)
                or not re.fullmatch(TAKE, name[len(prefix):-len(suffix)])):
            raise ValueError("Unexpected legacy delivery receipt")
    if (data["schema"] != "clapperboard-receipt/1" or data.get("work") not in (None, owner)
            or type(data["technical_qc"]["pass"]) is not bool):
        raise ValueError("Unexpected delivery receipt")
    outputs = data["outputs"]
    checks = dict(zip(outputs, integrity.check_entries(path.parent, outputs.values(), delivery=True)))
    status = integrity.delivery_status(path.parent, data, checks=checks.values())
    row = {**status, "id": hashlib.sha256(raw).hexdigest(), "receipt": str(path), "work": owner,
           "job_id": data["job_id"], "created_at": data["created_at"], "technical_qc": data["technical_qc"],
           "outputs": {kind: artifact(path.parent, outputs[kind], suffixes, checks[kind])
                       for kind, suffixes in (("video", {".mp4"}), ("cover", {".jpg", ".jpeg", ".png"}))
                       if kind in outputs}}
    try:
        row["acceptance"], row["history"] = acceptance(row, data.get("user_acceptance"))
    except (OSError, ValueError, KeyError, TypeError):
        row["acceptance"] = {"status": "UNVERIFIED"}
    try:
        row["latest_attempt"] = work.latest_delivery_failure(path.parent)
    except (OSError, ValueError, TypeError, ProduceError) as exc:
        row["latest_attempt"] = {"state": "UNVERIFIED", "last_stage": "technical_qc", "first_error": str(exc)}
    row["audio_check_status"], row["audio_check"] = summary(row)
    return row


def catalog(owner=None):
    rows = []
    for work_id, path in receipt_paths():
        if owner is not None and work_id not in (None, owner):
            continue
        try:
            row = describe(work_id, path)
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if owner is None or row["work"] == owner:
            rows.append(row)
    return sorted(rows, key=lambda row: (row["created_at"], row["work"], row["id"]), reverse=True)


def find(checksum):
    if not HASH.fullmatch(checksum):
        raise ValueError("Expected the full delivery receipt SHA-256")
    # Locate the selected receipt before streaming any media bytes.
    matches = []
    for owner, path in receipt_paths():
        if path.resolve() == path and sha256(path) == checksum:
            row = describe(owner, path)
            if row["id"] == checksum:
                matches.append(row)
    if len(matches) != 1:
        raise ValueError("Delivery receipt is missing or ambiguous")
    return matches[0]


def checked_media(row, kind):
    item = row["outputs"].get(kind)
    if item is None:
        raise ValueError(f"Delivery does not contain {kind}")
    path = Path(item["path"])
    if path.resolve() != path:
        raise ValueError("Invalid delivery output location")
    check = integrity.verify_file(path, item["sha256"], size=item.get("size_bytes", item.get("size")))
    if check["reason"]:
        raise ValueError(check["reason"])
    return path


def measure(row):
    report = audio_check.measure(checked_media(row, "video"))
    if report["source_sha256"] != row["outputs"]["video"]["sha256"].lower():
        raise ValueError("Measured audio does not match the delivery's video SHA-256")
    return report


def with_audio(row, *, force=False):
    """Measure on the selected delivery only. Catalog and sidecars stay read-only."""
    if not force and (row["audio_check_status"] != "UNVERIFIED" or not row["outputs"].get("video", {}).get("available")):
        return row
    try:
        report = measure(row)
    except (OSError, ValueError, TypeError, KeyError, ProduceError, subprocess.SubprocessError) as exc:
        if force:
            raise
        return row | {"audio_check_error": str(exc)}
    return row | {"audio_check_status": "MEASURED", "audio_check": report}


def review(checksum, decision, reviewer, note):
    reviewer, note = reviewer.strip(), note.strip()
    if (decision not in DECISIONS or not reviewer or len(reviewer) > 100 or len(note) > 2000
            or not note):
        raise ValueError("Choose ACCEPT or REJECT and supply the user's name and a note")
    row = find(checksum)
    if row["state"] != "COMPLETED":
        raise ValueError(row["first_error"])
    path = review_path(row)
    with visual.exclusive(path.with_suffix(".lock")):
        decisions = history(row)
        for kind in row["outputs"]:
            checked_media(row, kind)
        if sha256(Path(row["receipt"])) != checksum:
            raise ValueError("Delivery receipt changed since opening it")
        result = {"status": DECISIONS[decision], "actor": "USER", "by": reviewer, "note": note,
                  "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        write_json(path, {"schema": SCHEMA, "work": row["work"], "receipt_sha256": checksum,
                          "outputs": pins(row), "history": decisions + [result]})
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog="clapperboard delivery")
    commands = parser.add_subparsers(required=True, dest="action")
    commands.add_parser("list").add_argument("--work")
    show = commands.add_parser("show")
    show.add_argument("receipt_sha256")
    show.add_argument("--measure", action="store_true", help="Measure the delivered MP4 without writing a report")
    commands.add_parser("review").add_argument("receipt_sha256")
    args = parser.parse_args(argv)
    try:
        if args.action == "list":
            result = catalog(args.work)
        else:
            result = find(args.receipt_sha256)
            if args.action == "review":
                if not sys.stdin.isatty() or not sys.stdout.isatty():
                    raise ValueError("User review requires an interactive terminal")
                print(f'{result["work"]} · {result["job_id"]} · {result["id"]}')
                print(result["outputs"]["video"]["path"])
                decision = input("User decision (ACCEPT/REJECT, blank cancels): ").strip()
                if not decision:
                    return 0
                result = review(result["id"], decision, input("Your name: "), input("Review note: "))
            else:
                result = with_audio(result, force=args.measure)
    except (OSError, ValueError, TypeError, KeyError, EOFError, ProduceError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"delivery: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
