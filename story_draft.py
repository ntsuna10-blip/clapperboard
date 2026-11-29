"""Text-only short drama candidates for the LS4 workflow template store."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, UUID4


Text = Annotated[str, Field(min_length=1, max_length=4000)]
AssetId = Annotated[str, Field(pattern=r"^[CLP]\d{2}$")]


class Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)


class Asset(Record):
    name: Text
    identity: Text
    reference_status: Literal["pending"]


class ShotCard(Record):
    number: int = Field(ge=1, le=30)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    assets: dict[AssetId, Text] = Field(min_length=1, max_length=20)
    entry: Text
    exit: Text
    action: Text
    camera: Text
    gaze: Text
    lighting: Text
    audio: Text
    dialogue: str = Field(default="", max_length=4000)
    prompt: Text


class StoryDraft(Record):
    version: Literal[1]
    story_id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,79}$")]
    revision: int = Field(ge=1)
    source_operation_id: UUID4 | None = None
    language: Literal["zh-TW"]
    aspect_ratio: Literal["9:16", "16:9", "1:1"]
    fps: Literal[24]
    total_frames: int = Field(ge=1, le=14400)
    script: Text
    prompt_target: Text
    assets: dict[AssetId, Asset] = Field(min_length=1, max_length=20)
    shots: list[ShotCard] = Field(min_length=1, max_length=30)


def check_story(draft: StoryDraft) -> list[str]:
    issues = []
    if (draft.revision == 1) != (draft.source_operation_id is None):
        issues.append("首版不帶來源操作 ID，後續修訂須指定上一版操作 ID。")
    kinds = {key[0] for key in draft.assets}
    if kinds != {"C", "L", "P"}:
        issues.append("草稿須列出角色（C）、場景（L）與道具（P）。")
    next_frame = 0
    previous_pose = None
    used = set()
    for index, shot in enumerate(draft.shots, 1):
        label = f"第 {index} 鏡"
        if shot.number != index or shot.start_frame != next_frame or shot.end_frame <= shot.start_frame:
            issues.append(f"{label}的鏡號或時間範圍不連續。")
        if previous_pose is not None and shot.entry != previous_pose:
            issues.append(f"{label}的起勢與前鏡收勢不符。")
        for asset_id, identity in shot.assets.items():
            asset = draft.assets.get(asset_id)
            if asset is None or asset.identity != identity:
                issues.append(f"{label} {asset_id} 與素材定規不符。")
        used.update(shot.assets)
        next_frame = shot.end_frame
        previous_pose = shot.exit
    if next_frame != draft.total_frames:
        issues.append("分鏡終點與總影格數不符。")
    if draft.assets.keys() - used:
        issues.append("素材清單有未用於分鏡的項目。")
    return issues
