"""Versioned, local-only handoff between Yoko directing and CINEDANCE."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
import re
from pathlib import Path, PureWindowsPath
from stat import S_ISDIR
import subprocess
import sys
from tempfile import NamedTemporaryFile
from time import monotonic, sleep
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from episode_animatic import bounded_read
from episode_library import plain_entry

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(__file__).with_name("director_bridge_data")
REGISTRY = "00-项目管理/artifact-state.json"
PROJECT = "00-项目管理/工作台/project.json"
STAGE = "09-镜头与视频提示词/镜头规划"
DIRECTOR_KIND = "导演方案"
SHOT_KIND = "镜头清单"
CURRENT = "已确认-当前"
DRAFT = "草稿待确认"
GUARD_SHA256 = "8522d17b391e1296d069425da46b6f65863015ebdc073441c909453bbd440ed6"
ID = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
SHA = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Text = Annotated[str, Field(min_length=1, max_length=3000)]
Version = Annotated[int, Field(ge=1, le=999)]
MAX_JSON = 8 * 1024 * 1024
YOKO_AUTHOR_SESSION = "00-项目管理/工作台/API语言会话.json"
YOKO_DIRECTOR_BLOCK = re.compile(
    r"^[ \t]*```ls5-director-plan[ \t]*\n(.*?)^[ \t]*```[ \t]*$", re.MULTILINE | re.DOTALL,
)
YOKO_JSON_BLOCK = re.compile(
    r"^[ \t]*```json[ \t]*\n(.*?)^[ \t]*```[ \t]*$", re.MULTILINE | re.DOTALL,
)


def director_blocks(document):
    text = document.replace("\r\n", "\n")
    return YOKO_DIRECTOR_BLOCK.findall(text) or YOKO_JSON_BLOCK.findall(text)


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Source(Record):
    path: Text
    sha256: SHA


class Asset(Record):
    asset_id: ID
    candidate_id: ID
    binding_version: Annotated[int, Field(ge=1)]
    sha256: SHA


class StyleProfile(Record):
    id: ID
    version: Version
    title: Text
    lens_mm: Annotated[list[Annotated[int, Field(ge=8, le=300)]], Field(min_length=1)]
    moves: Annotated[list[ID], Field(min_length=1)]
    light_kelvin: tuple[int, int]
    cut_ms: tuple[int, int]
    framing: Text
    light_direction: Text
    palette: Text
    edit: Text
    performance: Text
    sound: Text

    @model_validator(mode="after")
    def ranges(self):
        for low, high in (self.light_kelvin, self.cut_ms):
            if not 0 < low <= high:
                raise ValueError("invalid style range")
        return self


class Line(Record):
    speaker: Text
    text: Text


class Shot(Record):
    shot_id: ID
    beat: Text
    purpose: Text
    blocking: Text
    framing: Text
    lens_mm: Annotated[int, Field(ge=8, le=300)]
    move: ID
    lighting: Text
    kelvin: Annotated[int, Field(gt=0)]
    duration_ms: Annotated[int, Field(gt=0)]
    cut_reason: Text
    entry: Text
    exit: Text
    dialogue: list[Line]
    asset_ids: Annotated[list[ID], Field(min_length=1)]
    style_override_reason: Text | None = None


class DirectorPlan(Record):
    schema_version: Literal[1] = 1
    project_id: UUID
    episode_id: ID
    scene_id: ID
    version: Version
    script: Source
    screenplay_scene: Annotated[str, Field(pattern=r"^[0-9]+-[0-9]+$")]
    conflict: Text
    style: StyleProfile
    assets: Annotated[list[Asset], Field(min_length=1)]
    shots: Annotated[list[Shot], Field(min_length=1, max_length=100)]

    @model_validator(mode="after")
    def references(self):
        assets = {asset.asset_id for asset in self.assets}
        if len(assets) != len(self.assets) or len({shot.shot_id for shot in self.shots}) != len(self.shots):
            raise ValueError("duplicate shot or asset")
        for shot in self.shots:
            if set(shot.asset_ids) - assets:
                raise ValueError("shot references a missing asset")
            style = self.style
            if not shot.style_override_reason and (
                shot.lens_mm not in style.lens_mm or shot.move not in style.moves
                or not style.light_kelvin[0] <= shot.kelvin <= style.light_kelvin[1]
                or not style.cut_ms[0] <= shot.duration_ms <= style.cut_ms[1]
            ):
                raise ValueError(f"{shot.shot_id} violates style")
        return self


class ApprovalReceipt(Record):
    schema_version: Literal[1] = 1
    project_id: UUID
    episode_id: ID
    scene_id: ID
    version: Version
    approval_status: Literal["CONFIRMED"] = "CONFIRMED"
    plan_sha256: SHA
    style_sha256: SHA
    screenplay: Source
    native: Source
    confirmed_at: Text


class ShotPlan(Record):
    schema_version: Literal[1] = 1
    project_id: UUID
    episode_id: ID
    scene_id: ID
    version: Version
    director_version: Version
    director_sha256: SHA
    shots: list[Shot]


def json_bytes(value):
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def screenplay_excerpt(text, scene):
    """Read an exact scene from Yoko's short-drama screenplay format."""
    text = text.replace("\r\n", "\n")
    fenced = re.findall(r"^\s*```text[ \t]*\n(.*?)^\s*```[ \t]*$", text, re.MULTILINE | re.DOTALL)
    screenplay = "\n".join(fenced) if fenced else text
    headings = list(re.finditer(r"^([0-9]+-[0-9]+)\s+[^\n]+$", screenplay, re.MULTILINE))
    found = [index for index, match in enumerate(headings) if match[1] == scene]
    if len(found) != 1:
        raise ValueError("screenplay scene dialogue requires review: no unique Yoko short-drama scene")
    index = found[0]
    end = headings[index + 1].start() if index + 1 < len(headings) else len(screenplay)
    return screenplay[headings[index].start():end].strip()


def screenplay_dialogue(text, scene):
    lines = []
    for row in screenplay_excerpt(text, scene).splitlines()[1:]:
        row = row.strip()
        if not row or row.startswith(("△", "▲", "【", "#", "---")):
            continue
        match = re.fullmatch(r"([^：:]{1,80})[：:]\s*(.+)", row)
        if match is None:
            raise ValueError("screenplay scene dialogue requires review: unsupported short-drama line")
        if match[1] not in {"人物", "出場人物", "出场人物"}:
            lines.append(Line(speaker=match[1], text=match[2]))
    return lines


def render_plan(plan):
    return "# LS5 導演方案\n\n" + render_contract(plan)


def render_contract(record):
    text = json_bytes(record).decode("utf-8")
    return f"SHA-256: `{digest(text.encode('utf-8'))}`\n\n````json\n{text}````\n"


def publish_once(path, raw):
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        file.write(raw)
        file.flush()
        os.fsync(file.fileno())
    try:
        os.link(temp, path)
    except FileExistsError:
        return False
    finally:
        temp.unlink()
    return True


def immutable(path, raw):
    if not publish_once(path, raw) and bounded_read(path, MAX_JSON) != raw:
        raise ValueError(f"immutable version already exists: {path.name}")


class Bridge:
    def __init__(self, workspace):
        self.root = Path(workspace).absolute()
        if any(plain_entry(parent, S_ISDIR) is None for parent in (self.root, *self.root.parents)):
            raise ValueError("episode must use a plain local directory")

    def local(self, relative, *, create=False):
        path = PureWindowsPath(relative)
        if not path.parts or path.anchor or ".." in path.parts or any(":" in part for part in path.parts):
            raise ValueError("invalid episode-relative path")
        parent = self.root
        for part in path.parts[:-1]:
            parent /= part
            if create and not parent.exists():
                parent.mkdir(exist_ok=True)
            if plain_entry(parent, S_ISDIR) is None:
                raise ValueError("unsafe episode directory")
        return parent / path.name

    def read(self, relative, sha=None, *, limit=MAX_JSON):
        raw = bounded_read(self.local(relative), limit)
        if sha is not None and digest(raw) != sha:
            raise ValueError("registered content hash mismatch")
        return raw

    def confirmed(self, kind=None, *, scene=None):
        native = json.loads(self.read(REGISTRY))
        candidates = []
        for record in native.get("artifacts", ()):
            key = f"{record['kind']}::{record['scope']}::{record['model']}"
            current = native.get("current", {}).get(key, {})
            if record.get("status") != CURRENT or current.get("confirmed") != record.get("path"):
                continue
            if kind is None and record["kind"] in {"05 正式剧本", "05 作者锁定原稿"}:
                candidates.append(record)
            elif kind is not None and record["kind"] == kind and record["scope"] == scene and not record["model"]:
                candidates.append(record)
        if len(candidates) != 1:
            raise ValueError("no unique current confirmed artifact")
        return candidates[0]

    def check_sources(self, plan):
        script = self.confirmed()
        if (script["path"], script["sha256"]) != (plan.script.path, plan.script.sha256):
            raise ValueError("confirmed screenplay version changed")
        script_text = self.read(plan.script.path, plan.script.sha256).decode("utf-8-sig")
        project = self.project()
        if UUID(project["projectId"]) != plan.project_id:
            raise ValueError("wrong episode project")
        if self.episode_id(plan.project_id) != plan.episode_id:
            raise ValueError("wrong episode id")
        actual = self.adopted_assets(project, [asset.asset_id for asset in plan.assets])
        if [json_bytes(asset) for asset in actual] != [json_bytes(asset) for asset in plan.assets]:
            raise ValueError("missing or stale adopted asset")
        authored_lines = screenplay_dialogue(script_text, plan.screenplay_scene)
        if [(line.speaker, line.text) for shot in plan.shots for line in shot.dialogue] != [
            (line.speaker, line.text) for line in authored_lines
        ]:
            raise ValueError("director dialogue or speaker differs from confirmed screenplay scene")

    def project(self):
        project = json.loads(self.read(PROJECT))
        if project.get("schemaVersion") != 1:
            raise ValueError("unsupported Yoko project schema")
        return project

    def episode_id(self, project_id):
        marker = ".yokoEpisode.json"
        return json.loads(self.read(marker))["id"] if (self.root / marker).exists() else str(project_id)

    def adopted_assets(self, project, asset_ids):
        slots = {slot["id"]: slot for slot in project["slots"]}
        candidates = {item["id"]: item for item in project["candidates"]}
        assets = []
        for asset_id in asset_ids:
            slot = slots.get(asset_id, {})
            candidate_id = slot.get("currentCandidateId")
            item = candidates.get(candidate_id)
            if item is None or item.get("trashedAt") or item.get("purgedAt"):
                raise ValueError("missing or stale adopted asset")
            asset = Asset(asset_id=asset_id, candidate_id=candidate_id,
                          binding_version=slot.get("bindingVersion"), sha256=item.get("sha256"))
            self.read(item["path"], asset.sha256, limit=64 * 1024 * 1024)
            assets.append(asset)
        return assets

    def author_template(self, scene, screenplay_scene, version, asset_ids, style):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", scene) or not 1 <= version <= 999:
            raise ValueError("invalid director scene ID or version")
        if not asset_ids or len(set(asset_ids)) != len(asset_ids):
            raise ValueError("select unique adopted asset IDs")
        record = self.confirmed()
        script = Source(path=record["path"], sha256=record["sha256"])
        text = self.read(script.path, script.sha256).decode("utf-8-sig")
        excerpt = screenplay_excerpt(text, screenplay_scene)
        project = self.project()
        project_id = str(UUID(project["projectId"]))
        assets = self.adopted_assets(project, asset_ids)
        return {
            "instruction": (
                "依 scene_text 寫本場 09-A 導演方案。照錄 fixed_fields，新增 conflict 和 shots。"
                "conflict 至少一句，說明戲劇衝突。shots 使用 shot_fields，每鏡至少引用一項實際使用的已採用素材 ID。"
                "沿用主風格，沒有提案覆寫時 style_override_reason 為 null。"
                "按順序照錄 dialogue 的講者及原句各一次，無台詞鏡用空陣列。"
                "標題為導演方案。ls5-director-plan 標記只放在程式碼圍欄。"
                "圍欄內唯一的 JSON 物件頂層從 schema_version 開始，原樣帶入 fixed_fields 的每個欄位，"
                "同層加 conflict 及 shots。"
                f"文末逐行照錄 required_footer（含「{DRAFT}」）。等使用者審核，"
                "省略採用、yoko-shots 和影片派送。"
            ),
            "fixed_fields": {
                "schema_version": 1,
                "project_id": project_id,
                "episode_id": self.episode_id(project_id),
                "scene_id": scene,
                "version": version,
                "script": script.model_dump(mode="json"),
                "screenplay_scene": screenplay_scene,
                "style": style.model_dump(mode="json"),
                "assets": [asset.model_dump(mode="json") for asset in assets],
            },
            "scene_text": excerpt,
            "dialogue": [line.model_dump(mode="json") for line in screenplay_dialogue(text, screenplay_scene)],
            "shot_fields": list(Shot.model_fields),
            "required_footer": [f"版本：v{version:03d}", DRAFT],
        }

    @staticmethod
    def native_path(plan):
        return f"{STAGE}/{plan.scene_id}/director-plan-v{plan.version:03d}.md"

    @staticmethod
    def sidecar(scene, version, filename):
        return f"ls5/director/{scene}/v{version:03d}/{filename}"

    def author_request(self, request_id, *, require_template=False):
        request = str(request_id)
        session = self.read(YOKO_AUTHOR_SESSION)
        state = json.loads(session.decode("utf-8-sig"))
        messages = state.get("messages", ())
        if len(messages) < 2 or (messages[-2].get("id"), messages[-2].get("role"), messages[-1].get("role")) != (
            request, "user", "assistant"
        ):
            return {"status": "AUTHOR_UNKNOWN", "request_id": request}
        output = {"request_id": request, "assistant_id": messages[-1]["id"]}
        status = state.get("status")
        if status != "completed":
            phase = {"running": "AUTHORING", "failed": "AUTHOR_FAILED", "cancelled": "AUTHOR_CANCELLED"}
            return {**output, "status": phase.get(status, "AUTHOR_UNKNOWN")}
        path = state.get("outputPath")
        if not path:
            return {**output, "status": "AUTHOR_REVIEW_REQUIRED"}
        raw = self.read(path)
        if raw != messages[-1].get("content", "").encode("utf-8"):
            raise ValueError("saved file differs from the original native assistant reply")
        sha = digest(raw)
        project = json.loads(self.read(PROJECT))
        drafts = [draft for draft in project.get("stageDrafts", ())
                  if draft.get("path") == path and draft.get("stage") == "09" and draft.get("fileSha256") == sha]
        if self.read(YOKO_AUTHOR_SESSION) != session:
            return {**output, "status": "AUTHOR_UNKNOWN"}
        output.update(source={"path": path, "sha256": sha}, project_id=project["projectId"])
        if len(drafts) != 1:
            return {**output, "status": "AUTHOR_REVIEW_REQUIRED", "reason": "STAGE_DRAFT_MISSING"}
        output["draft_id"] = drafts[0]["id"]
        if (project.get("settings", {}).get("stage") != "09"
                or project.get("workflow", {}).get("mode", "guided") not in {"guided", "quick"}):
            return {**output, "status": "AUTHOR_REVIEW_REQUIRED", "reason": "STAGE_CONTEXT_CHANGED"}
        blocks = director_blocks(raw.decode("utf-8-sig"))
        if len(blocks) != 1:
            return {**output, "status": "AUTHOR_REVIEW_REQUIRED", "reason": "DIRECTOR_CONTRACT_MISSING"}
        try:
            plan = DirectorPlan.model_validate_json(blocks[0])
        except ValidationError as error:
            fields = [".".join(map(str, detail["loc"])) or "$" for detail in error.errors(include_input=False)]
            return {**output, "status": "AUTHOR_REVIEW_REQUIRED", "reason": "DIRECTOR_CONTRACT_INVALID",
                    "invalid_fields": fields}
        prompt = messages[-2].get("content", "").lstrip()
        template = None
        if prompt.startswith("{"):
            try:
                template = json.loads(prompt)
            except ValueError:
                pass
        fixed = template.get("fixed_fields") if isinstance(template, dict) else None
        if fixed is None and require_template:
            return {**output, "status": "AUTHOR_REVIEW_REQUIRED", "reason": "AUTHOR_TEMPLATE_MISSING"}
        if fixed is not None:
            if fixed != plan.model_dump(mode="json", exclude={"conflict", "shots"}):
                return {**output, "status": "AUTHOR_REVIEW_REQUIRED", "reason": "AUTHOR_TEMPLATE_CHANGED"}
            output["template_sha256"] = digest(json_bytes(template))
        return {**output, "status": "AUTHOR_DRAFT"}

    def wait_author_request(self, request_id, *, seconds, require_template):
        deadline = monotonic() + seconds
        result = self.author_request(request_id, require_template=require_template)
        while result["status"] == "AUTHORING":
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            sleep(min(5, remaining))
            result = self.author_request(request_id, require_template=require_template)
        return result

    def read_yoko_draft(self, scene, request_id):
        project = json.loads(self.read(PROJECT))
        records = [entry for entry in project.get("stageDrafts", ())
                   if entry.get("id") == str(request_id) and entry.get("stage") == "09"]
        if len(records) != 1:
            raise ValueError("no unique registered native stage 09 draft for the original request")
        record = records[0]
        source = Source(path=record["path"], sha256=record["fileSha256"])
        document = self.read(source.path, source.sha256).decode("utf-8-sig")
        blocks = director_blocks(document)
        if len(blocks) != 1:
            raise ValueError("native stage draft must contain one complete director plan JSON block")
        plan = DirectorPlan.model_validate_json(blocks[0])
        if plan.scene_id != scene:
            raise ValueError("native stage draft belongs to a different scene")
        self.check_sources(plan)
        return plan, {**source.model_dump(), "request_id": str(request_id), "plan_sha256": digest(json_bytes(plan))}

    def draft_source_note(self, plan):
        relative = self.sidecar(plan.scene_id, plan.version, "native_draft_source.json")
        if not self.local(relative).is_file():
            return ""
        stored = self.read(relative)
        receipt = json.loads(stored)
        authored, source = self.read_yoko_draft(plan.scene_id, UUID(receipt["request_id"]))
        if json_bytes(authored) != json_bytes(plan) or stored != json_bytes(source):
            raise ValueError("native draft source receipt differs from the director plan")
        return f"原生起稿來源收據 SHA-256: `{digest(stored)}`\n"

    def native_content(self, plan):
        note = self.draft_source_note(plan)
        return render_plan(plan) + (f"\n{note}" if note else "")

    def save_draft(self, plan, source=None):
        plan = DirectorPlan.model_validate(plan.model_dump())
        self.check_sources(plan)
        native = self.native_path(plan)
        native_file = self.local(native, create=True)
        json_path = self.sidecar(plan.scene_id, plan.version, "director_plan.json")
        if source is not None:
            receipt = self.sidecar(plan.scene_id, plan.version, "native_draft_source.json")
            receipt_file = self.local(receipt, create=True)
            if native_file.exists() and not receipt_file.exists():
                raise ValueError("native plan version is already owned by another source")
            immutable(receipt_file, json_bytes(source))
        immutable(self.local(json_path, create=True), json_bytes(plan))
        immutable(native_file, self.native_content(plan).encode("utf-8"))
        return native

    def current(self, scene):
        record = self.confirmed(DIRECTOR_KIND, scene=scene)
        native = Source(path=record["path"], sha256=record["sha256"])
        match = re.fullmatch(r"director-plan-v([0-9]{3})[.]md", PureWindowsPath(native.path).name)
        if not match or not record.get("confirmed_at"):
            raise ValueError("missing native confirmation metadata")
        version = int(match[1])
        raw = self.read(self.sidecar(scene, version, "director_plan.json"))
        plan = DirectorPlan.model_validate_json(raw)
        if (plan.scene_id, plan.version, self.native_path(plan)) != (scene, version, native.path):
            raise ValueError("director plan scope mismatch")
        body = self.read(native.path, native.sha256).decode("utf-8")
        if render_contract(plan) not in body or raw != json_bytes(plan):
            raise ValueError("confirmed director plan hash mismatch")
        receipt_note = self.draft_source_note(plan)
        if ("原生起稿來源收據 SHA-256:" in body) != bool(receipt_note) or receipt_note not in body:
            raise ValueError("confirmed native draft source receipt changed")
        if plan.script.path not in record.get("depends_on", ()):
            raise ValueError("missing native screenplay dependency")
        self.check_sources(plan)
        return plan, ApprovalReceipt(
            project_id=plan.project_id, episode_id=plan.episode_id, scene_id=scene, version=version,
            plan_sha256=digest(raw), style_sha256=digest(json_bytes(plan.style)), screenplay=plan.script,
            native=native, confirmed_at=record["confirmed_at"],
        )

    def shot_version(self, plan):
        records = json.loads(self.read(REGISTRY)).get("artifacts", ())
        native = self.native_path(plan)
        versions = []
        for record in records:
            if record["kind"] != SHOT_KIND or record["scope"] != plan.scene_id or record["model"]:
                continue
            match = re.fullmatch(r"shot-plan-v([0-9]{3})[.]md", PureWindowsPath(record["path"]).name)
            if match is None:
                continue
            version = int(match[1])
            if native in record.get("depends_on", ()) and record.get("status") in {CURRENT, DRAFT}:
                return version
            versions.append(version)
        directory = self.local(native).parent
        for file in directory.glob("shot-plan-v*.md"):
            if match := re.fullmatch(r"shot-plan-v([0-9]{3})[.]md", file.name):
                versions.append(int(match[1]))
        return max(versions, default=0) + 1

    def handoff(self, scene, *, version=None):
        plan, receipt = self.current(scene)
        immutable(self.local(self.sidecar(scene, plan.version, "approval_receipt.json")), json_bytes(receipt))
        return ShotPlan(
            project_id=plan.project_id, episode_id=plan.episode_id, scene_id=scene,
            version=version if version is not None else self.shot_version(plan),
            director_version=plan.version, director_sha256=receipt.plan_sha256, shots=plan.shots,
        )

    def validate_shots(self, shots):
        expected = self.handoff(shots.scene_id)
        if shots != expected:
            recovered = self.sidecar(shots.scene_id, shots.director_version, f"shot_plan-v{shots.version:03d}.json")
            try:
                same_saved_input = self.read(recovered) == json_bytes(shots)
            except (FileNotFoundError, ValueError):
                same_saved_input = False
            if not same_saved_input or shots != expected.model_copy(update={"version": shots.version}):
                raise ValueError("CINEDANCE changed locked shots or their sources")
        return shots

    def save_shots(self, shots):
        self.validate_shots(shots)
        path = self.sidecar(shots.scene_id, shots.director_version, f"shot_plan-v{shots.version:03d}.json")
        immutable(self.local(path, create=True), json_bytes(shots))
        native = f"{STAGE}/{shots.scene_id}/shot-plan-v{shots.version:03d}.md"
        immutable(self.local(native, create=True), ("# CINEDANCE 鏡頭清單\n\n" + render_contract(shots)).encode("utf-8"))
        return native

    def confirmed_shots(self, scene):
        record = self.confirmed(SHOT_KIND, scene=scene)
        match = re.fullmatch(r"shot-plan-v([0-9]{3})[.]md", PureWindowsPath(record["path"]).name)
        if match is None:
            raise ValueError("invalid native shot plan version")
        shots = self.handoff(scene, version=int(match[1]))
        expected = f"{STAGE}/{scene}/shot-plan-v{shots.version:03d}.md"
        director, receipt = self.current(scene)
        body = self.read(record["path"], record["sha256"]).decode("utf-8")
        if (record["path"] != expected or not record.get("confirmed_at") or render_contract(shots) not in body
                or not {receipt.native.path, director.script.path}.issubset(record.get("depends_on", ()))
                or self.read(self.sidecar(scene, shots.director_version, f"shot_plan-v{shots.version:03d}.json")) != json_bytes(shots)):
            raise ValueError("confirmed CINEDANCE shot plan is stale or inconsistent")
        return shots

    @staticmethod
    def impact(previous, current):
        if (previous.project_id, previous.episode_id, previous.scene_id) != (
            current.project_id, current.episode_id, current.scene_id
        ):
            raise ValueError("cannot compare plans across scopes")
        old, new = ([shot.shot_id for shot in plan.shots] for plan in (previous, current))

        def neighbors(order, index):
            return order[index - 1] if index else None, order[index + 1] if index + 1 < len(order) else None

        previous_shots = {shot.shot_id: shot for shot in previous.shots}
        old_assets = {asset.asset_id: asset for asset in previous.assets}
        new_assets = {asset.asset_id: asset for asset in current.assets}
        anchors = {
            shot.shot_id for shot in current.shots
            if previous_shots.get(shot.shot_id) != shot
            or any(old_assets.get(key) != new_assets[key] for key in shot.asset_ids)
        } | (set(old) - set(new))
        if (previous.style, previous.script, previous.screenplay_scene) != (
            current.style, current.script, current.screenplay_scene
        ):
            return new
        affected = set(anchors)
        for order in (old, new):
            for index, shot_id in enumerate(order):
                before, after = neighbors(order, index)
                if before in anchors or after in anchors:
                    affected.add(shot_id)
        for index, shot_id in enumerate(new):
            if shot_id in old and neighbors(old, old.index(shot_id)) != neighbors(new, index):
                affected.add(shot_id)
        return [shot_id for shot_id in new if shot_id in affected]


def known_guard():
    return (Path(os.environ["LOCALAPPDATA"]) / "Programs/AIStudioYoko/Resources/app/yokoSkills"
            / "ai-film-router/scripts/artifact_guard.py")


@contextmanager
def native_writer(bridge, scene, guard):
    owner = f"ls5-director-{uuid4()}"

    def run(action, *arguments):
        subprocess.run([sys.executable, "-X", "utf8", str(guard), action, "--project", str(bridge.root),
                        "--owner", owner, *arguments], check=True, stdout=sys.stderr)

    run("acquire-lock", "--scope", scene)
    try:
        yield
    finally:
        run("release-lock")


def register(bridge, path, kind, scene, dependencies, guard):
    records = json.loads(bridge.read(REGISTRY)).get("artifacts", ())
    for record in records:
        if record["path"] != path:
            continue
        if (record["kind"], record["scope"], record["model"], set(record.get("depends_on", ()))) != (
            kind, scene, "", set(dependencies)
        ):
            raise ValueError("native artifact already has a different registration")
        bridge.read(path, record["sha256"])
        return
    subprocess.run([
        sys.executable, "-X", "utf8", str(guard), "register-draft", "--project", str(bridge.root),
        "--kind", kind, "--scope", scene, "--path", path,
        *[arg for item in dependencies for arg in ("--depends-on", item)],
    ], check=True, stdout=sys.stderr)


def advance(bridge, scene, guard, *, plan=None, shots=None, yoko_draft=None, expected_author=None,
            require_author_template=False,
            review_store=None, claude=None, gemini=None):
    def reviews(candidate):
        if review_store is None:
            return None
        from production.director_review import review_fixture, run_configured

        if json_bytes(candidate) != json_bytes(review_fixture()):
            return None
        return run_configured(candidate, review_store, claude=claude, gemini=gemini)

    def add_reviews(result, candidate):
        if (status := reviews(candidate)) is not None:
            result["reviews"] = status
        return result

    if plan is not None or yoko_draft is not None:
        with native_writer(bridge, scene, guard):
            source = None
            replay_confirmed = False
            if yoko_draft is not None:
                plan, source = bridge.read_yoko_draft(scene, yoko_draft)
            if expected_author is not None:
                latest = bridge.author_request(expected_author["request_id"], require_template=require_author_template)
                if (latest != expected_author or source["request_id"] != expected_author["draft_id"]
                        or any(source[key] != expected_author["source"][key] for key in ("path", "sha256"))):
                    return {"status": "AUTHOR_UNKNOWN", "request_id": expected_author["request_id"]}
            if plan.scene_id != scene:
                raise ValueError("incoming director plan has wrong scene")
            if source is not None:
                registry = json.loads(bridge.read(REGISTRY))
                entry = registry.get("current", {}).get(f"{DIRECTOR_KIND}::{scene}::", {})
                versions = [int(match[1]) for key in ("draft", "confirmed")
                            if (match := re.fullmatch(r"director-plan-v([0-9]{3})[.]md",
                                                      PureWindowsPath(entry.get(key) or "").name))]
                if versions and plan.version < max(versions):
                    raise ValueError("native authored draft would supersede a newer LS5 plan")
                replay_confirmed = entry.get("confirmed") == bridge.native_path(plan) and not entry.get("draft")
            path = bridge.save_draft(plan, source)
            if expected_author is not None and bridge.author_request(
                expected_author["request_id"], require_template=require_author_template,
            ) != expected_author:
                return {"status": "AUTHOR_UNKNOWN", "request_id": expected_author["request_id"]}
            register(bridge, path, DIRECTOR_KIND, scene, [plan.script.path], guard)
        if replay_confirmed:
            return advance(bridge, scene, guard, review_store=review_store, claude=claude, gemini=gemini)
        result = {"status": "REVIEW_REQUIRED", "native": path, "sha256": digest(json_bytes(plan))}
        if source is not None:
            result["source_draft"] = source
        return add_reviews(result, plan)
    if shots is not None:
        if shots.scene_id != scene:
            raise ValueError("incoming CINEDANCE plan has wrong scene")
        director, _ = bridge.current(scene)
        status = reviews(director)
        if status is not None and any(review["status"] != "COMPLETE" for review in status):
            return {"status": "REVIEW_REQUIRED", "reviews": status}
        with native_writer(bridge, scene, guard):
            _, receipt = bridge.current(scene)
            if receipt.plan_sha256 != digest(json_bytes(director)):
                raise ValueError("director plan changed during review")
            path = bridge.save_shots(shots)
            register(bridge, path, SHOT_KIND, scene, [director.script.path, receipt.native.path], guard)
        return {"status": "REVIEW_REQUIRED", "native": path}
    registry = json.loads(bridge.read(REGISTRY))
    entries = registry.get("current", {})
    director_entry = entries.get(f"{DIRECTOR_KIND}::{scene}::", {})
    shot_entry = entries.get(f"{SHOT_KIND}::{scene}::", {})
    if (draft := director_entry.get("draft")) and director_entry.get("status") == DRAFT:
        result = {"status": "REVIEW_REQUIRED", "native": draft}
        match = re.fullmatch(r"director-plan-v([0-9]{3})[.]md", PureWindowsPath(draft).name)
        if match is not None and review_store is not None:
            candidate = DirectorPlan.model_validate_json(bridge.read(
                bridge.sidecar(scene, int(match[1]), "director_plan.json")))
            if render_contract(candidate) not in bridge.read(draft).decode("utf-8"):
                raise ValueError("director draft hash mismatch")
            bridge.check_sources(candidate)
            return add_reviews(result, candidate)
        return result
    if shot_entry.get("draft") and shot_entry.get("status") == DRAFT:
        return {"status": "REVIEW_REQUIRED", "native": shot_entry["draft"]}
    if not director_entry.get("confirmed"):
        script = bridge.confirmed()
        bridge.read(script["path"], script["sha256"])
        return {"status": "DIRECTOR_REQUIRED", "screenplay": {"path": script["path"], "sha256": script["sha256"]}}
    candidate, _ = bridge.current(scene)
    status = reviews(candidate)
    if status is not None and any(review["status"] != "COMPLETE" for review in status):
        return {"status": "REVIEW_REQUIRED", "reviews": status}
    if shot_entry.get("status") == CURRENT:
        status, shot_plan = "SHOTS_CONFIRMED", bridge.confirmed_shots(scene)
    else:
        status, shot_plan = "CINEDANCE_READY", bridge.handoff(scene)
    if shot_plan.director_sha256 != digest(json_bytes(candidate)):
        raise ValueError("director plan changed during review")
    return {"status": status, "shot_plan": shot_plan.model_dump(mode="json")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--episode", type=Path)
    parser.add_argument("--guard", type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("schema")
    commands.add_parser("style")
    commands.add_parser("current").add_argument("scene")
    author_template = commands.add_parser("author-template")
    author_template.add_argument("scene")
    author_template.add_argument("--screenplay-scene", required=True)
    author_template.add_argument("--version", type=int, required=True)
    author_template.add_argument("--asset", action="append", required=True)
    author_template.add_argument("--style-profile", type=Path, default=DATA / "taiwan-warm-realism.json")
    commands.add_parser("impact").add_argument("inputs", type=Path, nargs=2)
    resume = commands.add_parser("advance")
    resume.add_argument("scene")
    incoming = resume.add_mutually_exclusive_group()
    incoming.add_argument("--plan", type=Path)
    incoming.add_argument("--from-yoko-draft", type=UUID, metavar="DRAFT_ID")
    incoming.add_argument("--from-yoko-request", type=UUID, metavar="REQUEST_ID")
    incoming.add_argument("--shots", type=Path)
    resume.add_argument("--require-author-template", action="store_true")
    resume.add_argument("--wait-author", type=int, default=0, metavar="SECONDS",
                        help="observe the original native request for up to this many seconds")
    resume.add_argument("--review-store", type=Path)
    resume.add_argument("--claude", type=Path)
    resume.add_argument("--gemini", type=Path)
    resume.add_argument("--sync-yoko", type=Path, metavar="MCP_RUNTIME_JSON")
    args = parser.parse_args()
    if args.action == "schema":
        result = {
            "style_profile": StyleProfile.model_json_schema(),
            "director_plan": DirectorPlan.model_json_schema(),
            "shot_plan": ShotPlan.model_json_schema(),
            "approval_receipt": ApprovalReceipt.model_json_schema(),
        }
    elif args.action == "style":
        result = StyleProfile.model_validate_json((DATA / "taiwan-warm-realism.json").read_bytes())
    elif args.action == "impact":
        result = Bridge.impact(*(DirectorPlan.model_validate_json(path.read_bytes()) for path in args.inputs))
    else:
        if not args.episode:
            parser.error("--episode is required")
        bridge = Bridge(args.episode)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", args.scene):
            parser.error("invalid scene ID")
        if args.action == "author-template":
            style = StyleProfile.model_validate_json(args.style_profile.read_bytes())
            result = bridge.author_template(args.scene, args.screenplay_scene, args.version, args.asset, style)
            prompt = json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            sys.stdout.buffer.write((prompt + "\n").encode("utf-8"))
            return
        elif args.action == "advance":
            guard = args.guard or known_guard()
            if args.guard is None and digest(guard.read_bytes()) != GUARD_SHA256:
                raise ValueError("installed Yoko version guard hash changed; recheck native contract")
            local_config = ROOT / "data/director-review.json"
            config = json.loads(local_config.read_bytes()) if local_config.is_file() else {}
            configured = {
                name: getattr(args, name) or (Path(config[name]) if config.get(name) else None)
                for name in ("review_store", "claude", "gemini")
            }
            if args.wait_author < 0:
                parser.error("--wait-author must be nonnegative")
            if (args.require_author_template or args.wait_author) and args.from_yoko_request is None:
                parser.error("--require-author-template and --wait-author require --from-yoko-request")
            author = bridge.wait_author_request(
                args.from_yoko_request, seconds=args.wait_author, require_template=args.require_author_template,
            ) if args.from_yoko_request else None
            if author is not None and author["status"] != "AUTHOR_DRAFT":
                sys.stdout.buffer.write(json_bytes(author))
                return
            result = advance(
                bridge, args.scene, guard,
                plan=DirectorPlan.model_validate_json(args.plan.read_bytes()) if args.plan else None,
                shots=ShotPlan.model_validate_json(args.shots.read_bytes()) if args.shots else None,
                yoko_draft=UUID(author["draft_id"]) if author else args.from_yoko_draft,
                expected_author=author,
                require_author_template=args.require_author_template,
                **configured,
            )
            if author is not None:
                result["author"] = author
            runtime = args.sync_yoko or (Path(config["yoko_runtime"]) if config.get("yoko_runtime") else None)
            if runtime is not None and result["status"] == "SHOTS_CONFIRMED":
                import asyncio
                from production.director_yoko import sync_native

                result["yoko_sync"] = asyncio.run(sync_native(bridge, args.scene, runtime))
            elif (runtime is not None and result.get("native") and len(result.get("reviews", ())) == 2
                  and all(review["status"] == "COMPLETE" for review in result["reviews"])):
                import asyncio
                from production.director_yoko import present_native_reviews

                result["yoko_review"] = asyncio.run(
                    present_native_reviews(bridge, args.scene, result["native"], result["reviews"], runtime)
                )
        else:
            guard = args.guard or known_guard()
            _, result = bridge.current(args.scene)
    sys.stdout.buffer.write(json_bytes(result))


if __name__ == "__main__":
    main()
