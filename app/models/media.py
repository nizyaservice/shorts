from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from app.models.schemas import ChatResult, Schema


class FrameRequest(Schema):
    provider: Literal["mock", "openai", "gemini"] | None = None
    variants: int = Field(default=1, ge=1, le=4)
    instruction: str = Field(default="", max_length=4000)
    base_version: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_edit(self):
        if self.base_version is not None and not self.instruction:
            raise ValueError("Укажите инструкцию редактирования кадра")
        return self


class JobView(Schema):
    id: str
    project_id: str
    scene_number: int
    status: str
    operation: str
    provider: str
    model: str
    prompt: str
    reference_ids: list[str]
    base_version_id: str | None
    estimate_cents: int
    actual_cents: int | None
    attempts: int
    external_request_id: str | None
    error: str | None
    version_id: str | None
    created_at: datetime


class FrameVersionView(Schema):
    id: str
    project_id: str
    version: int
    scene_number: int
    provider: str
    model: str
    width: int | None
    height: int | None
    prompt: str
    reference_ids: list[str]
    parent_version_id: str | None
    current: bool
    approved: bool
    previously_approved: bool
    created_at: datetime


class SceneFrames(Schema):
    scene_number: int
    approved_version: int | None
    versions: list[FrameVersionView]


class FrameStatus(Schema):
    project_id: str
    stage: str
    scenes: list[SceneFrames]


class ImageCosts(Schema):
    project_reserved_cents: int
    month_reserved_cents: int
    project_budget_cents: int
    monthly_budget_cents: int


class FrameChatResult(ChatResult):
    jobs: list[JobView] = Field(default_factory=list)
    frames: FrameStatus | None = None
    frame: FrameVersionView | None = None
