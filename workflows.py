from collections import Counter, defaultdict, deque
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, UUID4, model_validator

from content_index import digest_json
from shot import require_text
from story_draft import StoryDraft, check_story
from styles import StyleProfile


Capability = Literal["script", "board", "image", "edit", "camera", "video", "voice", "music", "compose"]
PORTS = {
    "script": ("劇本", {}, {"script": "script"}),
    "board": ("分鏡", {"script": ("script", True)}, {"shots": "shot_list"}),
    "image": ("圖片生成", {"shots": ("shot_list", True)}, {"image": "image"}),
    "edit": ("圖片編輯", {"image": ("image", True)}, {"image": "image"}),
    "camera": ("鏡頭", {"shots": ("shot_list", True)}, {"camera": "camera"}),
    "video": ("影片", {"shots": ("shot_list", True), "image": ("image", False),
                      "camera": ("camera", False)}, {"video": "video"}),
    "voice": ("語音", {"script": ("script", True)}, {"voice": "voice"}),
    "music": ("音樂", {"script": ("script", True)}, {"music": "music"}),
    "compose": ("後製", {"video": ("video", True), "voice": ("voice", False),
                         "music": ("music", False)}, {"film": "film"}),
}
PORT_NAMES = {
    "script": "劇本", "shots": "分鏡", "image": "圖片", "camera": "運鏡",
    "video": "影片", "voice": "對白", "music": "配樂", "film": "成片",
}


class DraftModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Node(DraftModel):
    id: UUID4
    kind: Capability
    title: Annotated[str, Field(max_length=100), AfterValidator(require_text)]
    prompt: Annotated[str, Field(max_length=4000)] = ""
    x: int = Field(default=16, ge=0, le=900)
    y: int = Field(default=16, ge=0, le=900)
    comfy_image_operation_id: UUID4 | None = Field(default=None, exclude_if=lambda value: value is None)
    apply_image_style: bool = Field(default=False, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def check_image_source(self):
        if self.comfy_image_operation_id is not None and self.kind not in {"image", "edit"}:
            raise ValueError("Only an image node can bind a Comfy image operation")
        if self.apply_image_style and (self.kind not in {"image", "edit"} or self.comfy_image_operation_id
                                       or not self.prompt.strip()):
            raise ValueError("Image style needs a new image or edit node with a base prompt")
        return self


Port = Literal["script", "shots", "image", "camera", "video", "voice", "music", "film"]


class Edge(DraftModel):
    source: UUID4
    output: Port
    target: UUID4
    input: Port


class Workflow(DraftModel):
    version: Literal[1]
    title: Annotated[str, Field(max_length=120), AfterValidator(require_text)]
    nodes: list[Node] = Field(max_length=30)
    edges: list[Edge] = Field(max_length=90)
    style: StyleProfile | None = None
    story_draft: StoryDraft | None = Field(default=None, exclude_if=lambda value: value is None)


class SaveWorkflow(DraftModel):
    operation_id: UUID4
    workflow: Workflow


def get_workflow_catalog() -> dict:
    return {
        "version": 1,
        "capabilities": {
            kind: {
                "label": name,
                "inputs": {port: {"label": PORT_NAMES[port], "type": dtype, "required": required}
                           for port, (dtype, required) in inputs.items()},
                "outputs": {port: {"label": PORT_NAMES[port], "type": dtype}
                            for port, dtype in outputs.items()},
            }
            for kind, (name, inputs, outputs) in PORTS.items()
        },
    }


def validate_workflow(workflow: Workflow, *, trial=False) -> dict:
    errors = []
    blockers = []
    if workflow.story_draft is not None:
        errors = check_story(workflow.story_draft)
        if workflow.nodes or workflow.edges or workflow.style is not None:
            errors.append("文字草稿須獨立保存，請先另開製作流程再接拼圖及風格。")
        return {
            "errors": errors, "blockers": ["文字草稿需另行核准製作後才能排入佇列。"],
            "order": [], "plan_sha256": plan_fingerprint(workflow), "can_submit": False,
            "authorization": "可保存文字草稿。素材仍待核准。",
        }
    nodes = {node.id: node for node in workflow.nodes}
    if workflow.style is None and any(node.apply_image_style for node in workflow.nodes):
        errors.append("套用圖片風格前，請先選擇並保存配方。")
    if len(nodes) != len(workflow.nodes):
        errors.append("拼圖 ID 必須唯一。")
    inputs = Counter()
    downstream = defaultdict(list)
    upstream = defaultdict(list)
    indegree = dict.fromkeys(nodes, 0)
    for edge in workflow.edges:
        if edge.source not in nodes or edge.target not in nodes:
            errors.append("有連線指向不存在的拼圖。")
            continue
        source_type = PORTS[nodes[edge.source].kind][2].get(edge.output)
        target_port = PORTS[nodes[edge.target].kind][1].get(edge.input)
        if source_type is None or target_port is None or source_type != target_port[0]:
            errors.append("連線兩端的資料型別不相容。")
            continue
        key = (edge.target, edge.input)
        inputs[key] += 1
        if inputs[key] > 1:
            errors.append("同一個輸入口只接受一條連線。")
            continue
        downstream[edge.source].append(edge.target)
        upstream[edge.target].append(edge.source)
        indegree[edge.target] += 1

    outstanding = deque(node_id for node_id, degree in indegree.items() if degree == 0)
    order = []
    while outstanding:
        node_id = outstanding.popleft()
        order.append(str(node_id))
        for target in downstream[node_id]:
            indegree[target] -= 1
            if indegree[target] == 0:
                outstanding.append(target)
    if len(order) != len(nodes):
        errors.append("流程含有循環。")

    outputs = [node.id for node in nodes.values() if node.kind == ("video" if trial else "compose")]
    if len(outputs) != 1:
        blockers.append("試鏡須有唯一影片出口。" if trial else "請保留一個後製成品出口。")
    if trial and ({node.kind for node in nodes.values()} != {"script", "board", "video"}
                  or len(nodes) != 3 or any(node.prompt.strip() for node in nodes.values()) or workflow.style):
        blockers.append("試鏡需要留空提示詞的劇本、分鏡與影片拼圖各一塊。")
    reachable = set()
    outstanding = deque(outputs)
    while outstanding:
        node_id = outstanding.popleft()
        if node_id in reachable:
            continue
        reachable.add(node_id)
        outstanding.extend(upstream[node_id])
    for node_id, node in nodes.items():
        for name, (_, required) in PORTS[node.kind][1].items():
            if required and not inputs[node_id, name]:
                blockers.append(f"「{node.title}」缺少{PORT_NAMES[name]}輸入。")
        if node_id not in reachable:
            blockers.append(f"「{node.title}」未連到成品出口。")

    return {"errors": list(dict.fromkeys(errors)), "blockers": blockers,
            "order": [] if errors else order, "plan_sha256": plan_fingerprint(workflow), "can_submit": False,
            "authorization": "執行仍需核准模型、工作流與素材使用權。"}


def plan_fingerprint(workflow: Workflow) -> str:
    plan = workflow.model_dump(mode="json")
    for node in plan["nodes"]:
        del node["x"], node["y"]
    return digest_json(plan)


class Workflows:
    def __init__(self, db_uri: str):
        self.db_uri = db_uri
        with closing(self.connect()) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS workflow_templates_v1 (
                    operation_id TEXT PRIMARY KEY NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)

    def connect(self):
        return sqlite3.connect(f"{self.db_uri}?mode=rw", uri=True)

    def save(self, args: SaveWorkflow) -> dict:
        operation_id = str(args.operation_id)
        payload = json.dumps(args.workflow.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
        created = datetime.now(timezone.utc).isoformat()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("""
                SELECT payload, created_at FROM workflow_templates_v1 WHERE operation_id=?
            """, (operation_id,)).fetchone()
            if prior is not None:
                saved, created = prior
                if saved != payload:
                    return {"status": "CONFLICT", "operation_id": operation_id,
                            "message": "原操作 ID 已保存其他內容，請查詢原模板。"}
            else:
                draft = args.workflow.story_draft
                if draft is not None:
                    errors = validate_workflow(args.workflow)["errors"]
                    if errors:
                        return {"status": "INVALID_DRAFT", "operation_id": operation_id,
                                "message": "請先修正文字草稿。", "errors": errors}
                    head_id, head_revision = self.story_head(db, draft.story_id) or (None, 0)
                    source_id = str(draft.source_operation_id) if draft.source_operation_id is not None else None
                    if draft.revision != head_revision + 1 or source_id != head_id:
                        message = (f"來源修訂已變更。請查回第 {head_revision} 版後建立新草稿。"
                                   if head_id else "查無來源修訂，請先採用首版草稿。")
                        return {"status": "STALE", "operation_id": operation_id, "message": message,
                                "current_operation_id": head_id, "current_revision": head_revision or None}
                db.execute("INSERT INTO workflow_templates_v1 VALUES (?, ?, ?)", (operation_id, payload, created))
                saved = payload
        return {"status": "SAVED", "operation_id": operation_id, "created_at": created,
                "workflow": json.loads(saved)}

    @staticmethod
    def story_head(db: sqlite3.Connection, story_id: str) -> tuple[str, int] | None:
        return db.execute("""
            SELECT operation_id, json_extract(payload, '$.story_draft.revision') AS revision
            FROM workflow_templates_v1
            WHERE json_extract(payload, '$.story_draft.story_id') = ?
            ORDER BY revision DESC LIMIT 1
        """, (story_id,)).fetchone()

    def get(self, operation_id: str) -> dict:
        with closing(self.connect()) as db:
            row = db.execute("""
                SELECT payload, created_at FROM workflow_templates_v1 WHERE operation_id=?
            """, (operation_id,)).fetchone()
        if row is None:
            return {"status": "UNKNOWN", "operation_id": operation_id, "message": "查無流程模板。"}
        return {"status": "SAVED", "operation_id": operation_id, "created_at": row[1],
                "workflow": json.loads(row[0])}

    def list(self) -> dict:
        with closing(self.connect()) as db:
            rows = db.execute("""
                SELECT operation_id, json_extract(payload, '$.title'), created_at
                FROM workflow_templates_v1 ORDER BY created_at DESC, operation_id DESC LIMIT 100
            """).fetchall()
        return {"templates": [{"operation_id": operation_id, "title": title, "created_at": created}
                              for operation_id, title, created in rows]}
