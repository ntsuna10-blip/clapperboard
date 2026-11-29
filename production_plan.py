"""Read the locked first-episode timing and production references."""
import hashlib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

PLAN_PATH = Path(__file__).resolve().parent / "production" / "first-episode-v1.json"


class PlanRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Video(PlanRecord):
    width: Literal[1080]
    height: Literal[1920]
    fps: Literal[24]
    frames: Literal[2112]
    codec: Literal["h264"]


class Reference(PlanRecord):
    kind: Literal["character", "location", "prop", "lighting"]
    name: str
    brief: str
    status: Literal["unbound"]


class Dialogue(PlanRecord):
    speaker: str
    text: str


class Shot(PlanRecord):
    number: int
    start_frame: int
    end_frame: int
    references: list[str]
    picture: str
    sound: str
    dialogue: list[Dialogue]


class ProductionPlan(PlanRecord):
    schema_version: Literal[1]
    episode_id: Literal["first-episode"]
    story_version: Literal["2.0"]
    title: str
    episode_title: str
    language: Literal["zh-TW"]
    video: Video
    trial_shots: list[int]
    style: str
    continuity: list[str]
    references: dict[str, Reference]
    end_card: list[str]
    shots: list[Shot]

    @model_validator(mode="after")
    def check_timeline(self):
        expected_references = {
            "C01": "character", "C02": "character", "L01": "location",
            "P01": "prop", "S01": "lighting",
        }
        if {key: ref.kind for key, ref in self.references.items()} != expected_references:
            raise ValueError("Invalid first-episode reference roster")
        if len(self.shots) != 15 or self.trial_shots != [8, 9, 11, 14]:
            raise ValueError("Invalid first-episode shot list")

        last_frame = 0
        for number, shot in enumerate(self.shots, 1):
            if (shot.number != number or shot.start_frame != last_frame
                    or shot.end_frame <= shot.start_frame):
                raise ValueError("Shots must be sequential and contiguous")
            last_frame = shot.end_frame
            shot_references = set(shot.references)
            if (len(shot_references) != len(shot.references)
                    or not shot_references <= self.references.keys()
                    or not {"L01", "S01"} <= shot_references):
                raise ValueError("Invalid shot references")
            for line in shot.dialogue:
                if (line.speaker not in shot_references
                        or self.references[line.speaker].kind != "character"
                        or not line.text.strip()):
                    raise ValueError("Invalid dialogue speaker or text")
        if last_frame != self.video.frames:
            raise ValueError("Timeline must cover every delivery frame")
        return self


def read_first_episode() -> dict:
    source = PLAN_PATH.read_bytes()
    plan = ProductionPlan.model_validate_json(source)
    return {"source_sha256": hashlib.sha256(source).hexdigest(), "plan": plan.model_dump()}
