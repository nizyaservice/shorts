from datetime import datetime
from typing import Literal

from pydantic import Field

from app.models.media import JobView
from app.models.schemas import ChatResult, Schema


class EffectPlacement(Schema):
    media_id: str = Field(min_length=1, max_length=32)
    scene_number: int = Field(gt=0)
    offset_seconds: float = Field(default=0.1, ge=0, le=60, allow_inf_nan=False)
    gain_db: float | None = Field(default=None, ge=-60, le=12, allow_inf_nan=False)


class RenderRequest(Schema):
    music_id: str | None = Field(default=None, max_length=32)
    logo_id: str | None = Field(default=None, max_length=32)
    music_enabled: bool = True
    logo_enabled: bool = True
    auto_effects: bool = True
    effects: list[EffectPlacement] = Field(default_factory=list, max_length=100)
    voice_gain_db: float = Field(default=0, ge=-60, le=12, allow_inf_nan=False)
    music_gain_db: float = Field(default=-22, ge=-60, le=6, allow_inf_nan=False)
    effects_gain_db: float = Field(default=-12, ge=-60, le=12, allow_inf_nan=False)
    loudness_lufs: float = Field(default=-14, ge=-24, le=-10, allow_inf_nan=False)
    burn_subtitles: bool = True
    fit: Literal["pad", "crop"] = "pad"


class MixChange(Schema):
    voice_gain_db: float | None = Field(ge=-60, le=12, allow_inf_nan=False)
    music_gain_db: float | None = Field(ge=-60, le=6, allow_inf_nan=False)
    effects_gain_db: float | None = Field(ge=-60, le=12, allow_inf_nan=False)
    burn_subtitles: bool | None
    music_enabled: bool | None
    logo_enabled: bool | None
    auto_effects: bool | None
    fit: Literal["pad", "crop"] | None
    reply: str


class ProjectMediaView(Schema):
    id: str
    project_id: str
    kind: Literal["music", "sfx", "logo"]
    name: str
    mime_type: str
    details: dict
    created_at: datetime


class RenderView(Schema):
    id: str
    project_id: str
    job_id: str
    asset_version_id: str | None
    version: int | None
    status: str
    current: bool
    approved: bool
    previously_approved: bool = False
    settings: RenderRequest
    warnings: list[str]
    music_id: str | None = None
    logo_id: str | None = None
    end_card_id: str | None = None
    end_card_seconds: int = 0
    effects_count: int = 0
    metrics: dict = Field(default_factory=dict)
    duration_seconds: float
    files: list[str]
    created_at: datetime
    finished_at: datetime | None


class RenderChatResult(ChatResult):
    jobs: list[JobView] = Field(default_factory=list)
    renders: list[RenderView] = Field(default_factory=list)
