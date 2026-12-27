from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from app.models.schemas import ChatResult, Schema


class FrameRequest(Schema):
    provider: Literal["mock", "openai", "gemini"] | None = None
    slot: Literal["start", "end"] = "start"
    variants: int = Field(default=1, ge=1, le=4)
    instruction: str = Field(default="", max_length=4000)
    base_version: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_edit(self):
        if self.base_version is not None and not self.instruction:
            raise ValueError("Укажите инструкцию редактирования кадра")
        return self


class JobView(Schema):
    video_settings: dict | None = None
    id: str
    project_id: str
    scene_number: int
    batch_id: str | None = None
    asset_kind: str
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
    confirmed_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    poll_attempts: int = 0
    cancel_requested: bool = False


class FrameVersionView(Schema):
    id: str
    project_id: str
    version: int
    slot: Literal["start", "end"] = "start"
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
    end_approved_version: int | None = None
    end_versions: list[FrameVersionView] = Field(default_factory=list)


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


class VoiceSettings(Schema):
    stability: float | None = Field(default=None, ge=0, le=1)
    similarity_boost: float | None = Field(default=None, ge=0, le=1)
    style: float | None = Field(default=None, ge=0, le=1)
    use_speaker_boost: bool | None = None
    speed: float | None = Field(default=None, ge=0.7, le=1.2)


class VoiceRequest(Schema):
    voice_id: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_-]+$")
    settings: VoiceSettings = Field(default_factory=VoiceSettings)
    confirmed: bool = False


class AudioRequest(Schema):
    provider: Literal["mock", "elevenlabs"] | None = None
    line: int | None = Field(default=None, gt=0)


class VideoRequest(Schema):
    provider: Literal["mock", "fal"] | None = None
    instruction: str = Field(default="", max_length=2000)
    use_end_frame: bool = False
    duration: int | None = Field(default=None, ge=3, le=15)
    generate_audio: bool | None = None
    negative_prompt: str | None = Field(default=None, max_length=2500)
    cfg_scale: float | None = Field(default=None, ge=0, le=1)


class AssetView(Schema):
    id: str
    project_id: str
    scene_number: int
    kind: str
    version: int
    provider: str
    model: str
    mime_type: str
    duration_seconds: float | None = None
    current: bool
    approved: bool
    details: dict = Field(default_factory=dict)
    created_at: datetime


class ProductionStatus(Schema):
    project_id: str
    stage: str
    audio: list[AssetView]
    animatics: list[AssetView]
    videos: list[AssetView]
    missing_audio: list[dict]
    missing_videos: list[int]


class CostView(Schema):
    project_cents: int
    monthly_cents: int
    project_limit_cents: int | None
    monthly_limit_cents: int | None
    records: list[dict]


class ProductionChatResult(ChatResult):
    jobs: list[JobView] = Field(default_factory=list)
    media: ProductionStatus | None = None


class AudioAlignment(Schema):
    characters: list[str]
    character_start_times_seconds: list[float]
    character_end_times_seconds: list[float]

    @model_validator(mode="after")
    def valid_times(self):
        import math

        if len(self.characters) != len(self.character_start_times_seconds) or len(
            self.characters
        ) != len(self.character_end_times_seconds):
            raise ValueError("Несогласованные массивы временной разметки")
        previous = 0.0
        for start, end in zip(
            self.character_start_times_seconds,
            self.character_end_times_seconds,
            strict=True,
        ):
            if (
                not math.isfinite(start)
                or not math.isfinite(end)
                or start < previous - 0.001
                or end < start
            ):
                raise ValueError("Некорректная временная разметка")
            previous = start
        return self
