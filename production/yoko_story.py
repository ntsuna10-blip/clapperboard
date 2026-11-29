"""Read the confirmed local production inputs of a Yoko 0.1.46 episode."""
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
from stat import S_ISDIR
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from comfy_h3 import StoryVideoRoute, native_length, reference_slots, validate_prompt
from episode_animatic import bounded_read
from episode_assets import DIGEST, ReferenceProvenance, TEXT, YokoAdoption
from episode_library import plain_entry
from local_media_review import Check
from reference_image import MAX_BYTES
from story_draft import AssetId, Record, StoryDraft, check_story
from production.story_quality import LocalFile, StoryQuality, caption_srt, character_sheet


MANAGEMENT = "00-项目管理"
PROJECT_FILE = f"{MANAGEMENT}/工作台/project.json"
PLAN_FILE = f"{MANAGEMENT}/工作台/productionPlan.json"
ARTIFACT_FILE = f"{MANAGEMENT}/artifact-state.json"
RECIPE_FILE = "ls5/story.json"
MAX_METADATA = 8 * 1024 * 1024
KINDS = {"C": "character", "L": "scene", "P": "prop"}


class Reference(Record):
    slot_id: TEXT
    candidate_id: TEXT
    sha256: DIGEST
    generation: ReferenceProvenance
    rights: TEXT

    @model_validator(mode="after")
    def check_adoption(self):
        if isinstance(self.generation, YokoAdoption) and (
                self.generation.candidate_id, self.generation.sha256) != (self.candidate_id, self.sha256):
            raise ValueError("洋子採用來源須指向同一候選圖與雜湊")
        return self


class Sound(Record):
    soundtrack: LocalFile
    subtitles: LocalFile


class YokoStory(Record):
    version: Literal[1, 2]
    screenplay_sha256: DIGEST
    native_plan_sha256: DIGEST
    draft: StoryDraft
    references: dict[AssetId, Reference]
    keyframes: dict[str, Annotated[str, Field(min_length=501, max_length=4000)]]
    video_routes: dict[str, StoryVideoRoute] = Field(default_factory=dict)
    audio: Sound
    quality: StoryQuality | None = Field(default=None, exclude_if=lambda value: value is None)
    checks: Annotated[list[Check], Field(min_length=1, max_length=12)]

    @model_validator(mode="after")
    def check_inputs(self):
        if (self.version == 2) != (self.quality is not None):
            raise ValueError("新版配方須登記人物卡、逐句原音和試鏡")
        if issues := check_story(self.draft):
            raise ValueError("；".join(issues))
        if self.references.keys() != self.draft.assets.keys():
            raise ValueError("角色、場景及道具須各有已採用素材")
        if self.draft.aspect_ratio != "9:16":
            raise ValueError("目前核准的洋子製片工作流使用 9:16 直式")
        if self.video_routes.keys() - {str(shot.number) for shot in self.draft.shots}:
            raise ValueError("H3 路線指定了不存在的鏡頭")
        for shot in self.draft.shots:
            frames = shot.end_frame - shot.start_frame
            if route := self.video_routes.get(str(shot.number)):
                validate_prompt(route.mode, route.prompt, native_length(frames))
                if route.mode == "ref2va":
                    anchors = reference_slots(route.mode, shot.number, route.reference_assets)[:-1]
                    if set(anchors) - shot.assets.keys():
                        raise ValueError(f"第 {shot.number} 鏡缺少 H3 Ref2VA 登記的角色、場景或道具")
                    if self.quality is not None:
                        if set(anchors) != shot.assets.keys():
                            raise ValueError(f"第 {shot.number} 鏡 H3 Ref2VA 須綁定同鏡所有採用角色、場景與道具")
                        if shot.dialogue and "<Audio 1>" not in route.prompt:
                            raise ValueError(f"第 {shot.number} 鏡 H3 提示詞須引用原對白 <Audio 1>")
            elif frames < 16 or frames % 8 not in {0, 1}:
                raise ValueError("LTX 鏡頭至少需要 16 格，格數須為 8N 或 8N+1")
        references = {item.slot_id for item in self.references.values()}
        if len(references) != len(self.references):
            raise ValueError("同一洋子素材槽不能對應兩個製片素材槽")
        frames = {f"shot-{shot.number:02}-{edge}" for shot in self.draft.shots for edge in ("start", "end")}
        if self.keyframes.keys() != frames:
            raise ValueError("每鏡須有核准的首幀和尾幀提示詞")
        if any(check.frame >= self.draft.total_frames for check in self.checks):
            raise ValueError("驗片影格超出分鏡時間軸")
        if self.quality is not None:
            self.quality.check_story(self)
        return self


def local_path(root, relative):
    part = PureWindowsPath(relative)
    if part.anchor or not part.parts or ".." in part.parts or any(":" in name for name in part.parts):
        raise ValueError("洋子資料必須位於本機分集工作區")
    path = root.joinpath(*part.parts)
    if any(plain_entry(parent, S_ISDIR) is None for parent in path.parents):
        raise ValueError("洋子資料必須位於一般本機目錄")
    return path


def read_file(root, relative, limit, wanted=None):
    body = bounded_read(local_path(root, relative), limit)
    if wanted is not None and sha256(body).hexdigest() != wanted:
        raise ValueError("洋子已確認的來源、素材或音軌雜湊已變更")
    return body


def read_json(root, path):
    value = json.loads(read_file(root, path, MAX_METADATA))
    if not isinstance(value, dict):
        raise ValueError("洋子工作區登記資料格式不符")
    return value


def confirmed_script(workspace):
    registry = read_json(workspace, ARTIFACT_FILE)
    current, = (value["confirmed"] for key, value in registry.get("current", {}).items()
                if key.startswith("05 正式剧本::") and value.get("status") == "已确认-当前" and value.get("confirmed"))
    record, = (item for item in registry.get("artifacts", ())
               if (item.get("kind"), item.get("status"), item.get("path")) == ("05 正式剧本", "已确认-当前", current))
    return LocalFile(path=current, sha256=record["sha256"])


def confirmed_plan(workspace, project, plan):
    source = LocalFile.model_validate(plan["source"])
    stage = project.get("workflow", {}).get("completed", {}).get("09", {})
    if (stage.get("path"), stage.get("sha256")) != (source.path, source.sha256):
        raise ValueError("請先確認洋子第 09 階段與原鏡頭表")
    read_file(workspace, source.path, MAX_METADATA, source.sha256)
    return source


def read_confirmed_story(workspace, *, verify_media=True, recipe=None):
    workspace = Path(workspace).absolute()
    project = read_json(workspace, PROJECT_FILE)
    plan = read_json(workspace, PLAN_FILE)
    if project.get("schemaVersion") != 1:
        raise ValueError("洋子工作區版本未驗證")
    project_id = str(UUID(project["projectId"]))
    try:
        episode_id = read_json(workspace, ".yokoEpisode.json")["id"]
    except FileNotFoundError:
        episode_id = project_id
    if not isinstance(episode_id, str) or not episode_id:
        raise ValueError("查無洋子分集識別")
    script = confirmed_script(workspace)
    screenplay = read_file(workspace, script.path, MAX_METADATA, script.sha256)
    native = confirmed_plan(workspace, project, plan)
    source_data = read_file(workspace, RECIPE_FILE, MAX_METADATA) if recipe is None else recipe
    source = LocalFile(path=RECIPE_FILE, sha256=sha256(source_data).hexdigest())
    story = YokoStory.model_validate_json(source_data)
    if story.native_plan_sha256 != native.sha256:
        raise ValueError("LS5 分鏡配接對應另一份洋子鏡頭表")
    if story.screenplay_sha256 != script.sha256:
        raise ValueError("分鏡對應另一版正式劇本")
    if story.draft.script not in screenplay.decode("utf-8-sig").replace("\r\n", "\n"):
        raise ValueError("分鏡中的劇本原文與正式定稿不符")
    format_settings = plan["format"]
    ratio = {"9:16": (9, 16), "16:9": (16, 9), "1:1": (1, 1)}[story.draft.aspect_ratio]
    if (str(format_settings["fps"]) != str(story.draft.fps)
            or format_settings["width"] * ratio[1] != format_settings["height"] * ratio[0]):
        raise ValueError("洋子分鏡的畫幅或影格率與定稿不符")
    if len(plan["shots"]) != len(story.draft.shots):
        raise ValueError("洋子鏡頭表須包含所有已確認鏡頭")
    ids = []
    for row, shot in zip(plan["shots"], story.draft.shots, strict=True):
        slot_ids = {story.references[slot].slot_id for slot in shot.assets}
        if (not row.get("id") or row.get("promptStatus") != "compiled" or row.get("prompt") != shot.prompt
                or row.get("ratio") != story.draft.aspect_ratio or row.get("duration") * story.draft.fps
                != shot.end_frame - shot.start_frame or set(row.get("assetIds", ())) != slot_ids):
            raise ValueError(f"第 {shot.number} 鏡與洋子已登記的鏡頭不符")
        ids.append(row["id"])
    if len(set(ids)) != len(ids):
        raise ValueError("洋子鏡頭 ID 重複")
    slots = {item["id"]: item for item in project["slots"]}
    candidates = {item["id"]: item for item in project["candidates"]}
    material = {}
    for code, ref in story.references.items():
        selected = slots.get(ref.slot_id, {})
        item = candidates.get(ref.candidate_id, {})
        if (selected.get("kind") != KINDS[code[0]] or selected.get("currentCandidateId") != ref.candidate_id
                or selected.get("bindingVersion", 0) < 1 or item.get("sha256") != ref.sha256
                or item.get("trashedAt") or item.get("purgedAt")):
            raise ValueError(f"{code} 素材採用版已變更")
        path = item["path"]
        if verify_media:
            body = read_file(workspace, path, MAX_BYTES, ref.sha256)
            if any(route.mode == "ref2va" and code in reference_slots(route.mode, int(number), route.reference_assets)
                   for number, route in story.video_routes.items()):
                if not body.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError(f"H3 Ref2VA 的 {code} 須採用 PNG")
        material[code] = {"path": path, "sha256": ref.sha256, "binding_version": selected["bindingVersion"]}
    if verify_media:
        if story.quality is not None:
            story.quality.verify_media(story, lambda pin, limit: read_file(
                workspace, pin.path, limit, pin.sha256), MAX_BYTES)
        for name, audio in story.audio:
            limit = story.draft.total_frames * 4000 + 4096 if name == "soundtrack" else 128 * 1024
            read_file(workspace, audio.path, limit, audio.sha256)
    return {"project_id": project_id, "episode_id": episode_id, "script": script.model_dump(), "source": source.model_dump(),
            "native_plan": native.model_dump(), "shot_ids": ids, "references": material}



def register_recipe(workspace, approved):
    """Bind an explicit production recipe to the currently confirmed native files."""
    from os import replace
    from tempfile import NamedTemporaryFile

    workspace = Path(workspace).absolute()
    script = confirmed_script(workspace)
    native = confirmed_plan(workspace, read_json(workspace, PROJECT_FILE), read_json(workspace, PLAN_FILE))
    value = json.loads(bounded_read(Path(approved), MAX_METADATA))
    if not isinstance(value, dict):
        raise ValueError("製片配方須為 JSON 物件")
    for key, pin in (("screenplay_sha256", script.sha256), ("native_plan_sha256", native.sha256)):
        if key in value and value[key] != pin:
            raise ValueError("配方已綁定其他原生版本")
        value[key] = pin
    body = json.dumps(value, ensure_ascii=False).encode("utf-8")
    snapshot = read_confirmed_story(workspace, recipe=body)
    directory = local_path(workspace, "ls5")
    directory.mkdir(exist_ok=True)
    target = local_path(workspace, RECIPE_FILE)
    temporary = None
    try:
        with NamedTemporaryFile(dir=directory, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(body)
        replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return {key: snapshot[key] for key in ("project_id", "episode_id", "script", "native_plan", "source")}


def save_review(workspace, supplied):
    from tempfile import NamedTemporaryFile

    workspace = Path(workspace).absolute()
    status = read_json(workspace, "ls5/status.json")["receipt"]
    gate = status.get("review_gate")
    if not gate or status.get("status") not in {"WAITING_FOR_PILOT_REVIEW", "WAITING_FOR_HUMAN_REVIEW"}:
        raise ValueError("原操作目前沒有待確認的審片")
    value = json.loads(bounded_read(supplied, 64 * 1024))
    if (value.get("binding_sha256") != gate["binding_sha256"]
            or not isinstance(value.get("reviewer"), str) or not value["reviewer"].strip()
            or not isinstance(value.get("passed"), bool)
            or (value["passed"] and sorted(value.get("checks", [])) != sorted(gate["required_checks"]))):
        raise ValueError("審片版本、審片者或逐項檢查與原操作不符")
    reviews = local_path(workspace, "ls5/reviews")
    reviews.mkdir(exist_ok=True)
    target = local_path(workspace, gate["path"])
    # Windows rename atomically publishes a new file and refuses to replace an existing review.
    with NamedTemporaryFile(dir=reviews, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))
    try:
        temporary.rename(target)
    finally:
        temporary.unlink(missing_ok=True)
    return {"operation_id": status["operation_id"], "stage": gate["stage"], "path": str(target)}


def register_recipe_cli(commands):
    commands.add_parser("schema")
    register = commands.add_parser("register")
    register.add_argument("workspace", type=Path)
    register.add_argument("approved", type=Path)
    register.add_argument("--legacy", action="store_true", help="登記既有第 1 版配方")
    captions = commands.add_parser("captions", help="由已確認的逐句發聲節拍產出 SRT")
    captions.add_argument("approved", type=Path)
    captions.add_argument("output", type=Path)
    sheet = commands.add_parser("character-sheet", help="用三張已選定定裝圖組成洋子人物槽參考")
    for name in ("frontal", "three_quarter", "full_body", "output"):
        sheet.add_argument(name, type=Path)


def run_recipe_cli(args, parser):
    if args.command == "character-sheet":
        try:
            views = [bounded_read(getattr(args, name), MAX_BYTES)
                     for name in ("frontal", "three_quarter", "full_body")]
            with args.output.open("xb") as stream:
                stream.write(character_sheet(views))
        except (OSError, ValueError) as error:
            parser.error(str(error).partition(chr(10))[0])
        return
    if args.command == "captions":
        try:
            value = json.loads(bounded_read(args.approved, MAX_METADATA))
            quality = StoryQuality.model_validate_json(json.dumps(value["quality"]))
            with args.output.open("xb") as stream:
                stream.write(caption_srt(quality.dialogue))
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.error(str(error).partition(chr(10))[0])
        return
    if args.command == "schema":
        result = YokoStory.model_json_schema()
    else:
        try:
            if not args.legacy and read_json(args.approved.parent.absolute(), args.approved.name).get("version") != 2:
                raise ValueError("新作請使用第 2 版配方，登記人物卡與試鏡")
            result = register_recipe(args.workspace, args.approved)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            parser.error((str(error).partition(chr(10))[0] or type(error).__name__))
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    register_recipe_cli(commands)
    return run_recipe_cli(parser.parse_args(), parser)


if __name__ == "__main__":
    main()

