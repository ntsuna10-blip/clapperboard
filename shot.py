from typing import Annotated, Literal

from pydantic import UUID4, AfterValidator, BaseModel, ConfigDict, Field


from styles import StyleProfile


def require_text(value: str) -> str:
    if not any(char.isprintable() and not char.isspace() for char in value):
        raise ValueError("請填入文字。")
    return value


class Variant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    language: Annotated[str, Field(max_length=40), AfterValidator(require_text)]
    aspect_ratio: Literal["16:9", "9:16"]


class ShotSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    story: Annotated[str, Field(max_length=10_000), AfterValidator(require_text)]
    shot: Annotated[str, Field(max_length=4_000), AfterValidator(require_text)]
    prompt: Annotated[str, Field(max_length=8_000), AfterValidator(require_text)] | None = None
    style: StyleProfile | None = None
    variant: Variant


class OperationArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID4


class PrepareShotArgs(OperationArgs):
    snapshot: ShotSnapshot
