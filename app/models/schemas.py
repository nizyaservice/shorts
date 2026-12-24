from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Concept(Schema):
    title: str = Field(min_length=1, max_length=200)
    hook: str = Field(min_length=1)
    plot: str = Field(min_length=1)
    duration_seconds: int = Field(ge=15, le=60)
    characters: list[str] = Field(min_length=1)
    brand_integration: str = Field(min_length=1)


class Line(Schema):
    character_id: str
    text: str = Field(min_length=1)
    delivery: str


class SceneContent(Schema):
    duration_seconds: int = Field(ge=3, le=5)
    characters: list[str] = Field(min_length=1)
    action: str = Field(min_length=1)
    environment: str = Field(min_length=1)
    camera: str = Field(min_length=1)
    dialogues: list[Line]
    sound_effects: list[str]
    image_prompt: str = Field(min_length=1)
    video_prompt: str = Field(min_length=1)

    @model_validator(mode="after")
    def check_dialogues(self):
        if any(line.character_id not in self.characters for line in self.dialogues):
            raise ValueError("Реплика персонажа, отсутствующего в сцене")
        return self


class Script(Schema):
    scenes: list[SceneContent] = Field(min_length=3, max_length=20)


class Intent(Schema):
    action: Literal[
        "idea",
        "revise_concept",
        "revise_scene",
        "approve",
        "next",
        "restore",
        "status",
        "clarify",
        "generate_frame",
        "edit_frame",
        "restore_frame",
        "approve_frame",
        "frames",
        "generate_audio",
        "generate_animatic",
        "generate_video",
        "production",
        "render_video",
        "revise_render",
        "renders",
        "approve_render",
        "restore_render",
    ]
    scene_number: int | None
    instruction: str
    version: int | None
    reply: str


class SceneView(SceneContent):
    number: int
    scene_id: str
    version: int


class StoryboardView(Schema):
    project_id: str
    version: int
    approved: bool
    scenes: list[SceneView]

    @property
    def duration_seconds(self) -> int:
        return sum(scene.duration_seconds for scene in self.scenes)


class ProjectView(Schema):
    id: str
    title: str
    idea: str
    stage: str
    paused: bool
    concept_version: int
    storyboard_version: int
    row_version: int


class NoteView(Schema):
    id: str
    project_id: str
    project_title: str
    revision_id: str | None
    text: str
    status: Literal["draft", "active", "disabled"]
    created_at: datetime
    confirmed_at: datetime | None
    disabled_at: datetime | None


class ChatResult(Schema):
    note: NoteView | None = None
    approved_revisions: dict[int, str] = Field(default_factory=dict)
    message: str
    project: ProjectView
    concept: Concept | None = None
    storyboard: StoryboardView | None = None
