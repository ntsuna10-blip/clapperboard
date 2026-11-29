"""Versioned prompt formats shared by the local workbench and Codex."""

from contextlib import closing, nullcontext
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, UUID4, field_validator

from comfy_h3 import native_length, reference_slots
from content_index import digest_json
from reference_image import MAX_BASE64, ReferenceImage
from story_production import current_asset, read_source


PROMPT_FORMAT_PATH = "/api/prompt-format"
FORMATS = {
    "h3-flex-fl2va-v1": {"model": "Pika H3 Flex / MiniMax H3", "workflow": "MiniMaxH3ImageToVideo",
                         "mode": "FL2VA"},
    "h3-flex-ref2va-v1": {"model": "Pika H3 Flex / MiniMax H3", "workflow": "MiniMaxH3ReferenceToVideo",
                          "mode": "Ref2VA"},
    "ltx25-i2v-v1": {"model": "LTX-2.5", "workflow": "LTXVImgToVideoInplace", "mode": "I2V"},
    "wan22-i2v-v1": {"model": "Wan2.2 I2V A14B", "workflow": "WanImageToVideo", "mode": "I2V"},
}

Text = Annotated[str, Field(max_length=1500)]
Slot = Annotated[str, Field(pattern=r"^(?:[CLP]\d{2}|shot-\d{2}-(?:start|end))$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class PromptInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class StoryReferences(PromptInput):
    operation_id: UUID4
    shot_number: int = Field(ge=1, le=30)
    slots: list[Slot] = Field(min_length=1, max_length=9)


class PromptInstructions(PromptInput):
    format_id: Annotated[str, Field(max_length=40)]
    action: Text
    scene: Text = ""
    camera: Text = ""
    continuity: Text = ""
    ending: Text = ""
    dialogue: Text = ""
    dialogue_language: str = Field(default="Chinese", pattern=r"^[A-Za-z][A-Za-z -]{0,39}$")
    soundscape: Text = ""
    music: Text = ""
    native_frames: int | None = Field(default=None, ge=5, le=3600)
    story_references: StoryReferences | None = None

    @field_validator("format_id")
    @classmethod
    def registered_format(cls, value):
        if value not in FORMATS:
            raise ValueError("未登記的提示詞格式。")
        return value


class PromptPreview(PromptInput):
    instructions: PromptInstructions
    reference_image: Annotated[str, Field(max_length=MAX_BASE64)] | None = None


class PromptAdoption(PromptInput):
    instructions: PromptInstructions
    preview_sha256: Digest


class StoryH3PromptPreview(PromptInput):
    story_operation_id: UUID4
    shot_number: int = Field(ge=1, le=30)
    mode: Literal["fl2va", "ref2va"]


def preview_story_h3(production, choice, *, connection=None):
    with (closing(production.connect("ro")) if connection is None else nullcontext(connection)) as db:
        if connection is None:
            db.execute("BEGIN")
        source, draft = read_source(db, str(choice.story_operation_id))
        if draft is None:
            raise ValueError(source["message"])
        shot = next((item for item in draft.shots if item.number == choice.shot_number), None)
        if shot is None:
            raise ValueError("查無該鏡。")
        length = shot.end_frame - shot.start_frame
        if (draft.aspect_ratio, draft.fps) != ("9:16", 24) or not 96 <= length <= 360:
            raise ValueError("目前 H3 工作流需要 4–15 秒、24 fps 的直式單鏡。")
        instructions = PromptInstructions(
            format_id=f"h3-flex-{choice.mode}-v1",
            action=shot.action, scene=shot.entry, camera=shot.camera, continuity=shot.lighting, ending=shot.exit,
            dialogue=shot.dialogue, soundscape=sentences(shot.audio, "" if shot.dialogue else "No dialogue"),
            native_frames=native_length(length),
            story_references=StoryReferences(operation_id=choice.story_operation_id, shot_number=shot.number,
                                             slots=list(reference_slots(choice.mode, shot.number))),
        )
        return preview_prompt(production, instructions, None, connection=db)


def format_catalog():
    return [{"format_id": key, **record} for key, record in FORMATS.items()]


def sentences(*parts):
    clean = [" ".join(part.split()) for part in parts if part.strip()]
    return " ".join(part if part.endswith((".", "!", "?", "。", "！", "？")) else part + "." for part in clean)


def sections(*pairs):
    return "\n\n".join(f"{label}:\n{value}" for label, value in pairs)


def format_prompt(spec, references):
    roles = [item["role"] for item in references]
    if not spec.action.strip():
        raise ValueError("請填入連續動作。")
    if spec.format_id == "wan22-i2v-v1":
        if roles != ["first_frame"]:
            raise ValueError("Wan2.2 I2V 需要且只接受一張首圖。")
        return sentences(spec.action, spec.camera)
    if "\r" in spec.dialogue or "\n" in spec.dialogue:
        raise ValueError("逐字對白請填在同一行。")
    if spec.format_id == "ltx25-i2v-v1":
        if roles not in (["first_frame"], ["first_frame", "last_frame"]):
            raise ValueError("LTX-2.5 I2V 需要首圖，可加一張尾圖。")
        return " ".join(part for part in (
            sentences(spec.scene, spec.action, spec.camera, spec.continuity, spec.ending),
            '"' + spec.dialogue + '"' if spec.dialogue.strip() else "",
            sentences(spec.soundscape, spec.music),
        ) if part)

    sound = (("overall_soundscape", " ".join(spec.soundscape.split()) or "N/A"),
             ("non_diegetic_music", " ".join(spec.music.split()) or "N/A"))
    description = sentences(spec.scene, spec.action, spec.camera, spec.continuity, spec.ending)
    if spec.dialogue.strip():
        description += f" <d>[{spec.dialogue_language}] {spec.dialogue}</d>"
    if spec.format_id == "h3-flex-fl2va-v1":
        if roles not in (["first_frame"], ["last_frame"], ["first_frame", "last_frame"]):
            raise ValueError("H3 FL2VA 需要首圖、尾圖或依序提供首尾兩圖。")
        if "last_frame" in roles and (spec.native_frames is None or (spec.native_frames - 5) % 17):
            raise ValueError("請填入尾圖所用的 H3 24 fps 原生影格數（5 + 17n）。")
        anchors = []
        if "first_frame" in roles:
            anchors.append("<Picture 1> (from [Shot 1]) aligns with the 0.00-second mark of the target video")
            description = "Begin from <Picture 1>. " + description
        if "last_frame" in roles:
            label = f"<Picture {len(roles)}>"
            timestamp = (spec.native_frames - 1) / 24
            anchors.append(f"{label} (from [Shot 1]) aligns with the {timestamp:.2f}-second mark of the target video")
            description += f" End with framing and subjects aligned with {label}."
        alignment = "How the reference pictures align with the target video — " + "; ".join(anchors) + "."
        return alignment + "\n\n" + sections(("integrated_multimodal_description", "[Shot 1] " + description), *sound)

    if not 1 <= len(roles) <= 9 or any(role not in {"identity", "setting", "prop", "composition"} for role in roles):
        raise ValueError("H3 Ref2VA 需要已保存的角色、場景、道具或構圖參考圖。")
    subjects, retention = [], []
    goals = {"identity": "the character's appearance", "setting": "the recognizable setting",
             "prop": "the prop's physical design", "composition": "the intended image layout"}
    for index, item in enumerate(references, 1):
        purpose = goals[item["role"]]
        description_for_ref = " ".join(item["description"].split())
        subjects.append(f"<Subject {index}> is {description_for_ref} from <Picture {index}> ({purpose}).")
        if item["role"] == "composition":
            retention.append(f"<Subject {index}>: attribute_transfer — use {purpose} to frame the shot.")
        else:
            retention.append(f"<Subject {index}>: fully_preserved — retain {purpose} throughout the shot.")
    return sections(("subject_definitions", "\n".join(subjects)),
                    ("summary", "[reference generation] " + sentences(spec.action)),
                    ("retention_analysis", "\n".join(retention)),
                    ("detailed_description", "[Shot 1] " + description), *sound)


def resolve_references(production, spec, image, *, connection=None):
    selected = spec.story_references
    if selected is None:
        return [{"role": "first_frame", "source": "upload", "sha256": image.metadata()["sha256"]}] if image else []
    if image is not None:
        raise ValueError("請選用一種素材來源。")
    if len(set(selected.slots)) != len(selected.slots):
        raise ValueError("素材欄位不可重複。")
    refs = []
    with (closing(production.connect("ro")) if connection is None else nullcontext(connection)) as db:
        if connection is None:
            db.execute("BEGIN")
        source, draft = read_source(db, str(selected.operation_id))
        if draft is None:
            raise ValueError(source["message"])
        shot = next((item for item in draft.shots if item.number == selected.shot_number), None)
        if shot is None:
            raise ValueError("查無該鏡。")
        start = f"shot-{shot.number:02}-start"
        end = f"shot-{shot.number:02}-end"
        for slot in selected.slots:
            if slot not in shot.assets and slot not in (start, end):
                raise ValueError("參考素材不屬於已選鏡頭。")
            try:
                receipt, _ = current_asset(db, source, slot)
                for anchor, operation in receipt.get("candidate", {}).get("anchors", {}).items():
                    anchor_receipt, _ = current_asset(db, source, anchor)
                    if anchor_receipt["operation_id"] != operation:
                        raise ValueError("Stale asset lineage")
            except (ValueError, TypeError, KeyError):
                raise ValueError(f"無法核對本鏡已保存的參考素材 {slot}。") from None
            if slot in shot.assets:
                role = {"C": "identity", "L": "setting", "P": "prop"}[slot[0]]
                description = draft.assets[slot].name
            elif spec.format_id == "h3-flex-ref2va-v1":
                role = "composition"
                description = "the opening composition" if slot == start else "the closing composition"
            else:
                role = "first_frame" if slot == start else "last_frame"
                description = "the opening frame" if slot == start else "the closing frame"
            refs.append({"role": role, "description": description, "slot": slot,
                         "operation_id": receipt["operation_id"], "sha256": receipt["asset"]["sha256"]})
    return refs


def preview_prompt(production, spec, image: ReferenceImage | None, *, connection=None):
    references = resolve_references(production, spec, image, connection=connection)
    prompt = format_prompt(spec, references)
    if len(prompt) > 8000:
        raise ValueError("提示詞超過 8000 字，請縮短後再預覽。")
    binding = {"format_id": spec.format_id, **FORMATS[spec.format_id], "references": references,
               "instruction_sha256": digest_json(spec.model_dump(mode="json"))}
    if spec.story_references is not None:
        binding["story_references"] = spec.story_references.model_dump(mode="json")
    if spec.native_frames is not None:
        binding["native_frames"] = spec.native_frames
    return {"prompt": prompt, "binding": binding, "preview_sha256": digest_json({"prompt": prompt, "binding": binding})}
