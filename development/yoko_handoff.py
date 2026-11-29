"""Make a local script handoff for YangZi from an adopted LS4 story."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from stat import S_ISDIR
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

from development.local_comfy_trial import write_new
from episode_animatic import bounded_read
from episode_library import plain_entry
from story_candidate import operation_id
from reference_image import MAX_BYTES
from story_production import StoryProduction, current_asset, read_source


def handoff_payload(database, original, asset_slots, emit_asset):
    slots = tuple(sorted(asset_slots or ()))
    if len(slots) != len(set(slots)) or any(
        not re.fullmatch(r"(?:[CLP][0-9]{2}|shot-[0-9]{2}-(?:start|end))", slot) for slot in slots
    ):
        raise ValueError("請指定不重複的故事素材槽位。")
    entries = []
    with closing(sqlite3.connect(database.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        source, draft = read_source(db, original)
        if draft is None:
            raise ValueError(source["message"])
        body = (draft.script.rstrip() + "\n").encode("utf-8")
        if asset_slots is None or slots:
            evidence = StoryProduction.preflight(db, original)
            if asset_slots is None:
                slots = tuple(sorted(evidence["assets"]))
            elif any(slot not in evidence["assets"] for slot in slots):
                raise ValueError("所選素材缺件、損毀或依賴已改版。")
        for slot in slots:
            pin, content = current_asset(db, source, slot)
            media = pin["asset"]
            suffix = {"image/png": "png", "image/jpeg": "jpg"}.get(media["media_type"])
            if suffix is None or len(content) > MAX_BYTES:
                raise ValueError("故事素材格式或尺寸超出交接範圍。")
            filename = f"import/media/{slot}.{suffix}"
            emit_asset(filename, content)
            entries.append({"slot": slot, "operation_id": pin["operation_id"], "revision": pin["revision"],
                            "sha256": media["sha256"], "file": filename})
    digest = sha256(body).hexdigest()
    receipt = {"status": "LOCAL_HANDOFF_READY", "story_operation_id": original,
               "story_revision": source["revision"], "story_sha256": source["story_sha256"],
               "script_sha256": digest, "script": "import/story.txt"}
    if entries:
        receipt["assets"] = entries
    return receipt, body


def write_zip(database, original, output):
    with ZipFile(output, "w") as package:
        def emit(name, content):
            package.writestr(ZipInfo(name), content)

        receipt, script = handoff_payload(database, original, None, emit)
        emit(receipt["script"], script)
        emit("receipt.json", json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8"))


def export_script(database, original, directory, *, asset_slots=()):
    assets = {}
    receipt, body = handoff_payload(database, original, asset_slots, assets.__setitem__)
    entries = receipt.get("assets", ())
    digest = receipt["script_sha256"]
    directory = directory.absolute()
    if any(plain_entry(path, S_ISDIR) is None for path in directory.parents):
        raise ValueError("請選用既存的本機資料夾。")
    with TemporaryDirectory(prefix=".ls4-yoko-", dir=directory.parent) as staging:
        bundle = Path(staging) / "bundle"
        bundle.mkdir()
        (bundle / "import").mkdir()
        (bundle / receipt["script"]).write_bytes(body)
        if assets:
            (bundle / "import" / "media").mkdir()
            for filename, content in assets.items():
                (bundle / filename).write_bytes(content)
        write_new(bundle / "receipt.json", receipt)
        try:
            bundle.rename(directory)
        except FileExistsError:
            if any(plain_entry(path, S_ISDIR) is None for path in (directory, directory / "import")):
                raise ValueError("無法核對原交接目錄。") from None
            if assets and plain_entry(directory / "import" / "media", S_ISDIR) is None:
                raise ValueError("無法核對原交接素材目錄。") from None
            stored = json.loads(bounded_read(directory / "receipt.json", 32768))
            if stored != receipt or sha256(bounded_read(directory / receipt["script"], 128_000)).hexdigest() != digest:
                raise ValueError("原交接包不同。請另存新目錄。") from None
            for entry in entries:
                media = bounded_read(directory / entry["file"], MAX_BYTES)
                if sha256(media).hexdigest() != entry["sha256"]:
                    raise ValueError("原交接素材已變更。請另存新目錄。") from None
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("story", type=operation_id)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--asset-slot", action="append", default=[], help="Copy a selected approved local image")
    args = parser.parse_args()
    try:
        result = export_script(args.data_dir / "receipts.sqlite3", args.story, args.output, asset_slots=args.asset_slot)
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
