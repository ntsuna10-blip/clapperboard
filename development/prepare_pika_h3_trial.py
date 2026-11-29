"""Prepare both local Pika H3 Flex probe graphs from the current story assets."""
import argparse
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from comfy_h3 import api_graph as native_graph, expand_reference_schema
from comfy_reconcile import ComfyReadback, json_sha256
from comfy_submit import check_node_inputs
from development.local_comfy_trial import write_new
from story_production import current_asset, read_source


MODE_INPUTS = {
    "ref2va": ("C01", "L01", "P01", "shot-06-start"),
    "fl2va": ("shot-06-start", "shot-06-end"),
}
LENS = "Locked vertical close-up, 50 mm lens, deep enough to keep the lamp base and paper rim sharp."
ACTION = (
    "The young adult apprentice keeps her left hand on the wooden base. She slowly turns only the paper shade "
    "clockwise a few degrees with her right thumb and index finger, maintaining the same contact point. "
    "She stops without releasing the rim. The complete wooden base and its contact shadow remain fixed. "
    "The frosted window is out of shot, with no visible star projection. Warm tabletop light and cool wall reflections "
    "remain stable. Real skin, paper, wood and cloth, with no extra hands, text or camera movement."
)



def prompt(mode):
    sound = "overall_soundscape:\nGentle paper rubbing and distant rain. No speech.\nnon_diegetic_music:\nNone."
    if mode == "fl2va":
        return ("How the reference pictures align with the target video — Picture 1 (from Shot 1) aligns with "
                "the 0.00-second mark of the target video, and Picture 2 (from Shot 1) aligns with the 5.13-second "
                "mark of the target video.\n\nintegrated_multimodal_description:\n" + LENS + " " + ACTION + "\n" + sound)
    return (
        "subject_definitions:\n<Subject 1> is the 18-year-old adult apprentice in <Picture 1>, wearing her indigo "
        "work apron. <Subject 2> is the wooden lamp in <Picture 3>. <Picture 2> is her shop. <Picture 4> is the "
        "close-up layout and hand-contact reference.\nsummary:\nThe apprentice adjusts a paper lampshade in a quiet shop.\n"
        "retention_analysis:\nPreserve the apprentice's workwear, natural skin and dark hair; keep the shop layout "
        "and the single wooden base, rim and shade. Follow the close-up composition in <Picture 4>.\n"
        "detailed_description:\n" + LENS + " " + ACTION + "\n" + sound
    )


def api_graph(mode, images, operation):
    return native_graph(mode, images, operation, prompt(mode), 124)


def check_native_graph(graph, catalog):
    for node in graph.values():
        kind = node["class_type"]
        meta = catalog.get(kind)
        if meta is None or meta.get("api_node"):
            raise ValueError(f"Missing native node: {kind}")
        schema = meta["input"]
        if kind == "MiniMaxH3ReferenceToVideo":
            schema = expand_reference_schema(schema)
        if kind != "LoadImage" and (reason := check_node_inputs(graph, node["inputs"], schema)):
            raise ValueError(f"{kind} rejected by local schema: {reason}")


def prepare(root, operation, output, port):
    with closing(HTTPConnection("127.0.0.1", port, timeout=8)) as conn:
        catalog = ComfyReadback.get(conn, "/object_info")
        stats = ComfyReadback.get(conn, "/system_stats")
    uri = (root / "receipts.sqlite3").resolve(strict=True).as_uri()
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        source, draft = read_source(db, operation)
        if draft is None:
            raise ValueError(source["message"])
        pins = {slot: current_asset(db, source, slot) for slots in MODE_INPUTS.values() for slot in slots}
    output.mkdir(exist_ok=False)
    for mode, slots in MODE_INPUTS.items():
        destination = output / mode
        destination.mkdir()
        original_id = uuid4()
        references = []
        for slot in slots:
            receipt, media = pins[slot]
            digest = sha256(media).hexdigest()
            if receipt["asset"]["media_type"] != "image/png" or digest != receipt["asset"]["sha256"]:
                raise ValueError(f"Invalid PNG asset: {slot}")
            filename = f"ls4-pika-{digest}.png"
            with (destination / filename).open("xb") as file:
                file.write(media)
            references.append({"filename": filename, "sha256": digest, "slot": slot,
                               "asset_operation_id": receipt["operation_id"]})
        graph = api_graph(mode, [item["filename"] for item in references], original_id)
        check_native_graph(graph, catalog)
        result = {**source, "status": "PREPARED_NOT_SUBMITTED", "mode": mode, "shot": 6,
                  "operation_id": str(original_id), "graph_sha256": json_sha256(graph), "references": references,
                  "comfyui_version": stats["system"]["comfyui_version"], "width": 288, "height": 512,
                  "native_frames": 124, "fps": 24, "seed": 20261119}
        write_new(destination / "graph.json", graph)
        write_new(destination / "plan.json", result)
        print(json.dumps({key: result[key] for key in ("status", "mode", "operation_id", "graph_sha256")}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation")
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--port", type=int, choices=(18716, 18717, 18718), default=18718)
    args = parser.parse_args()
    prepare(args.data_dir, args.operation, args.output, args.port)
