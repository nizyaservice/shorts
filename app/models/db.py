from datetime import UTC, datetime
from typing import ClassVar
from uuid import uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now():
    return datetime.now(UTC)


def new_id():
    return uuid4().hex


class Base(DeclarativeBase):
    pass


class UserProfile(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    active_project_id: Mapped[str | None] = mapped_column(String(32))


class BrandProfile(Base):
    __tablename__ = "brand_profiles"
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), default="Nizya Studio")
    logos: Mapped[list] = mapped_column(JSON, default=list)
    palette: Mapped[list] = mapped_column(JSON, default=list)
    visual_style: Mapped[str] = mapped_column(Text, default="")
    product: Mapped[str] = mapped_column(
        Text, default="VPN-бренд; подробности ожидаются от владельца."
    )
    advertising_claims: Mapped[list] = mapped_column(JSON, default=list)
    creative_rules: Mapped[list] = mapped_column(JSON, default=list)
    previous_videos: Mapped[list] = mapped_column(JSON, default=list)


class Character(Base):
    __tablename__ = "characters"
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    appearance: Mapped[str] = mapped_column(Text)
    personality: Mapped[str] = mapped_column(Text, default="")
    speech_style: Mapped[str] = mapped_column(Text, default="")
    emotions: Mapped[list] = mapped_column(JSON, default=list)
    behavior_rules: Mapped[list] = mapped_column(JSON, default=list)
    voice_id: Mapped[str | None] = mapped_column(String(200))
    voice_settings: Mapped[dict] = mapped_column(JSON, default=dict)
    image_instructions: Mapped[str] = mapped_column(Text, default="")
    appearance_constraints: Mapped[str] = mapped_column(
        Text, default="Не менять каноническую внешность."
    )


class CharacterReference(Base):
    __tablename__ = "character_references"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    character_id: Mapped[str] = mapped_column(String(50))
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)
    approved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    idea: Mapped[str] = mapped_column(Text, default="")
    stage: Mapped[str] = mapped_column(String(30), default="idea")
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    concept_version: Mapped[int] = mapped_column(Integer, default=0)
    storyboard_version: Mapped[int] = mapped_column(Integer, default=0)
    row_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __mapper_args__: ClassVar[dict] = {"version_id_col": row_version}


class ConceptVersion(Base):
    __tablename__ = "concept_versions"
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    content: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Storyboard(Base):
    __tablename__ = "storyboards"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    concept_version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (UniqueConstraint("project_id", "version"),)


class Scene(Base):
    __tablename__ = "scenes"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    __table_args__ = (UniqueConstraint("project_id", "number"),)


class SceneVersion(Base):
    __tablename__ = "scene_versions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    scene_id: Mapped[str] = mapped_column(ForeignKey("scenes.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (UniqueConstraint("scene_id", "version"),)


class StoryboardScene(Base):
    __tablename__ = "storyboard_scenes"
    storyboard_id: Mapped[str] = mapped_column(
        ForeignKey("storyboards.id"), primary_key=True
    )
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    scene_version_id: Mapped[str] = mapped_column(ForeignKey("scene_versions.id"))


class Dialogue(Base):
    __tablename__ = "dialogues"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    scene_version_id: Mapped[str] = mapped_column(
        ForeignKey("scene_versions.id"), index=True
    )
    number: Mapped[int] = mapped_column(Integer)
    character_id: Mapped[str] = mapped_column(String(50))
    text: Mapped[str] = mapped_column(Text)
    delivery: Mapped[str] = mapped_column(Text)
    __table_args__ = (UniqueConstraint("scene_version_id", "number"),)


class Approval(Base):
    __tablename__ = "approvals"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    stage: Mapped[str] = mapped_column(String(30))
    version: Mapped[int] = mapped_column(Integer)
    approved_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (UniqueConstraint("project_id", "stage", "version"),)


class Revision(Base):
    __tablename__ = "revisions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    storyboard_version: Mapped[int] = mapped_column(Integer)
    scene_number: Mapped[int] = mapped_column(Integer)
    previous_scene_version: Mapped[int] = mapped_column(Integer)
    new_scene_version: Mapped[int] = mapped_column(Integer)
    instruction: Mapped[str] = mapped_column(Text)
    invalidated: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class UserMessage(Base):
    __tablename__ = "user_messages"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    user_id: Mapped[int] = mapped_column(BigInteger)
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Asset(Base):
    __tablename__ = "assets"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("scenes.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    epoch: Mapped[int] = mapped_column(Integer, default=1)
    approved_version: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (UniqueConstraint("scene_id", "kind"),)


class GenerationJob(Base):
    __tablename__ = "generation_jobs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    batch_id: Mapped[str | None] = mapped_column(String(32), index=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id"), index=True)
    source_scene_version_id: Mapped[str] = mapped_column(
        ForeignKey("scene_versions.id")
    )
    epoch: Mapped[int] = mapped_column(Integer)
    operation: Mapped[str] = mapped_column(String(30))
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(200))
    parameters: Mapped[dict] = mapped_column(JSON)
    prompt: Mapped[str] = mapped_column(Text)
    reference_ids: Mapped[list] = mapped_column(JSON)
    base_version_id: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(30), default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    estimate_cents: Mapped[int] = mapped_column(Integer, default=0)
    actual_cents: Mapped[int | None] = mapped_column(Integer)
    external_request_id: Mapped[str | None] = mapped_column(String(300))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[str | None] = mapped_column(String(32))
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    poll_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    notify_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notification_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )


class AssetVersion(Base):
    __tablename__ = "asset_versions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    epoch: Mapped[int] = mapped_column(Integer)
    invalidated: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    source_scene_version_id: Mapped[str] = mapped_column(
        ForeignKey("scene_versions.id")
    )
    job_id: Mapped[str | None] = mapped_column(
        ForeignKey("generation_jobs.id"), unique=True
    )
    parent_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("asset_versions.id")
    )
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)
    mime_type: Mapped[str] = mapped_column(String(100))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    details: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (UniqueConstraint("asset_id", "version"),)


class AssetApproval(Base):
    __tablename__ = "asset_approvals"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    asset_version_id: Mapped[str] = mapped_column(
        ForeignKey("asset_versions.id"), index=True
    )
    approved_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AssetDependency(Base):
    __tablename__ = "asset_dependencies"
    upstream_version_id: Mapped[str] = mapped_column(
        ForeignKey("asset_versions.id"), primary_key=True
    )
    downstream_version_id: Mapped[str] = mapped_column(
        ForeignKey("asset_versions.id"), primary_key=True
    )


class BudgetLock(Base):
    """One transactional lock for checking and reserving the shared budget."""

    __tablename__ = "budget_lock"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)


class CostRecord(Base):
    __tablename__ = "cost_records"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    job_id: Mapped[str | None] = mapped_column(
        ForeignKey("generation_jobs.id"), unique=True
    )
    provider: Mapped[str] = mapped_column(String(30))
    operation: Mapped[str] = mapped_column(String(30))
    estimate_cents: Mapped[int] = mapped_column(Integer)
    actual_cents: Mapped[int | None] = mapped_column(Integer)
    usage: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectMedia(Base):
    __tablename__ = "project_media"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(150))
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)
    mime_type: Mapped[str] = mapped_column(String(100))
    details: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Render(Base):
    __tablename__ = "renders"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("generation_jobs.id"), unique=True)
    asset_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("asset_versions.id"), unique=True
    )
    artifacts: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DirectorNote(Base):
    __tablename__ = "director_notes"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    revision_id: Mapped[str | None] = mapped_column(ForeignKey("revisions.id"))
    text: Mapped[str] = mapped_column(String(400))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BrandChange(Base):
    """Immutable proposal. Only the addressed version can be confirmed once."""

    __tablename__ = "brand_changes"
    __table_args__ = (Index("ix_brand_active", "owner_id", "kind", "confirmed_at"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(15))
    previous_id: Mapped[str | None] = mapped_column(String(32))
    name: Mapped[str | None] = mapped_column(String(100))
    storage_key: Mapped[str | None] = mapped_column(String(500))
    seconds: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
