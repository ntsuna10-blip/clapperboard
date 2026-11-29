"""Export a local planning board from the locked LS4 episode and selected Comfy receipts."""

import argparse
from datetime import UTC, datetime
from io import BytesIO
import json
from pathlib import Path
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image

from image_node_evidence import ImageNodeEvidenceArgs, read_image_for_use
from production_plan import read_first_episode


BOARD_PATH = "/api/production/first-episode/canvas-board"


def make_board(data_dir=None, candidates=()):
    source = read_first_episode()
    plan = source["plan"]
    now = datetime.now(UTC).isoformat()
    title = f"{plan['title']}｜{plan['episode_title']}｜LS4 分鏡"
    nodes, files = [], []
    contents = {}
    positions = {}

    def add(kind, label, x, y, width, height, metadata):
        node = {"id": str(uuid4()), "type": kind, "title": label, "position": {"x": x, "y": y},
                "width": width, "height": height, "metadata": metadata}
        nodes.append(node)

    for index, shot in enumerate(plan["shots"]):
        number = shot["number"]
        x, y = index % 3 * 460 + 40, index // 3 * 690 + 40
        positions[number] = x, y
        start, end = shot["start_frame"], shot["end_frame"]
        lines = [f"影格 {start}–{end}（尾端不含）", shot["picture"], shot["sound"],
                 "參考素材 " + "、".join(shot["references"]), "故事版本 " + source["source_sha256"][:12]]
        add("text", f"第 {number:02} 鏡", x, y, 400, 200, {"content": "\n\n".join(lines)})

    for candidate in candidates:
        evidence, content = read_image_for_use(data_dir, candidate)
        number = evidence.get("shot")
        if (evidence["status"] != "VERIFIED" or evidence.get("source_sha256") != source["source_sha256"]
                or number not in positions):
            raise ValueError("Select at most one verified Comfy frame per shot in the locked episode")
        x, y = positions.pop(number)
        operation = evidence["image_operation_id"]
        key = "image:" + operation
        path = f"files/{operation}.png"
        with Image.open(BytesIO(content)) as image:
            width, height = image.size
        contents[path] = content
        files.append({"storageKey": key, "path": path, "mimeType": "image/png", "bytes": len(content)})
        add("image", f"第 {number:02} 鏡 Comfy 候選", x, y + 225, 225, 400,
            {"content": key, "storageKey": key, "status": "success", "mimeType": "image/png",
             "naturalWidth": width, "naturalHeight": height, "bytes": len(content)})
        add("text", "LS4 收據", x + 245, y + 225, 155, 220,
            {"content": f"圖片原操作 ID\n{operation}\n\nPNG SHA-256\n{evidence['png_sha256']}"})

    project = {"id": str(uuid4()), "title": title, "createdAt": now, "updatedAt": now,
               "nodes": nodes, "connections": [], "chatSessions": [], "activeChatId": None,
               "backgroundMode": "lines", "showImageInfo": False, "viewport": {"x": 0, "y": 0, "k": 0.8}}
    board = {"app": "infinite-canvas", "version": 3, "exportedAt": now,
             "projects": [{"project": project, "files": files}]}
    export = BytesIO()
    with ZipFile(export, "w", ZIP_DEFLATED) as package:
        package.writestr("projects.json", json.dumps(board, ensure_ascii=False))
        for path, content in contents.items():
            package.writestr(path, content)
    return export.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--candidate", type=UUID, action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.candidate and args.data_dir is None:
        parser.error("--data-dir is required with --candidate")
    media = [ImageNodeEvidenceArgs(image_operation_id=operation) for operation in args.candidate]
    export = make_board(args.data_dir, media)
    with args.output.open("xb") as result:
        result.write(export)


if __name__ == "__main__":
    main()
