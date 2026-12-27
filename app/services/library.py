from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.db import BrandProfile, Character, CharacterReference, UserProfile
from app.services.branding import end_card


def ensure_library(session: Session, owner: int) -> UserProfile:
    user = session.get(UserProfile, owner)
    if user is not None:
        return user
    user = UserProfile(id=owner)
    session.add(user)
    session.flush()
    session.add(
        BrandProfile(
            owner_id=owner,
            creative_rules=[
                "Без неподтверждённых рекламных утверждений.",
                "Референсы владельца определяют канон.",
            ],
        )
    )
    session.add_all(
        [
            Character(
                owner_id=owner,
                id="nizya",
                name="Низя",
                appearance="Стилизованный женский персонаж. Короткие чёрные волосы с салатово-жёлтыми прядями, жёлтые очки, чёрная толстовка с фиолетовыми шнурками, тёмно-синие джинсы, чёрная обувь с цветными акцентами.",
                image_instructions="Оригинальные изображения владельца — главный источник внешности.",
            ),
            Character(
                owner_id=owner,
                id="mozhna",
                name="Можна",
                appearance="Оригинальный персонаж бренда, визуальный стиль связан с Низей. Детали ожидаются от владельца.",
                image_instructions="Описание и референсы пока отсутствуют; не закреплять выдуманные детали.",
            ),
        ]
    )
    session.flush()
    return user


def library_context(session: Session, owner: int) -> dict:
    brand = session.get(BrandProfile, owner)
    characters = session.scalars(
        select(Character).where(Character.owner_id == owner).order_by(Character.id)
    ).all()
    refs = session.scalars(
        select(CharacterReference).where(
            CharacterReference.owner_id == owner, CharacterReference.approved.is_(True)
        )
    ).all()
    fields = (
        "id",
        "name",
        "appearance",
        "personality",
        "speech_style",
        "emotions",
        "behavior_rules",
        "image_instructions",
        "appearance_constraints",
    )
    result = {
        "brand": {
            key: getattr(brand, key)
            for key in (
                "name",
                "palette",
                "visual_style",
                "product",
                "advertising_claims",
                "creative_rules",
                "previous_videos",
                "logos",
            )
        },
        "characters": [
            {
                **{key: getattr(character, key) for key in fields},
                "reference_ids": [
                    ref.id for ref in refs if ref.character_id == character.id
                ],
            }
            for character in characters
        ],
    }

    card = end_card(session, owner)
    result["brand"]["end_card"] = card
    result["brand"]["max_story_seconds"] = 60 - (
        card["duration_seconds"] if card else 0
    )
    return result


class Library:
    def __init__(self, sessions, storage):
        self.sessions = sessions
        self.storage = storage

    def get(self, owner: int) -> dict:
        with self.sessions.begin() as session:
            ensure_library(session, owner)
            result = library_context(session, owner)
            for item in result["characters"]:
                character = session.get(Character, (owner, item["id"]))
                item["voice_id"] = character.voice_id
                item["voice_settings"] = character.voice_settings
            return result

    def upload_reference(self, owner: int, character_id: str, content: bytes) -> str:
        from app.workflow.engine import NotFound

        key = None
        try:
            with self.sessions.begin() as session:
                ensure_library(session, owner)
                if session.get(Character, (owner, character_id)) is None:
                    raise NotFound("Персонаж не найден.")
                key = self.storage.save_reference(owner, content)
                reference = CharacterReference(
                    owner_id=owner, character_id=character_id, storage_key=key
                )
                session.add(reference)
                session.flush()
                return reference.id
        except Exception:
            if key is not None:
                self.storage.delete(key)
            raise

    def approve_reference(self, owner: int, reference_id: str) -> None:
        from app.workflow.engine import NotFound

        with self.sessions.begin() as session:
            reference = session.get(CharacterReference, reference_id)
            if reference is None or reference.owner_id != owner:
                raise NotFound("Референс не найден.")
            reference.approved = True

    def set_voice(self, owner, character_id, request):
        from app.models.db import (
            Asset,
            Project,
            SceneVersion,
            Storyboard,
            StoryboardScene,
        )
        from app.models.media import VoiceRequest
        from app.models.schemas import SceneContent
        from app.services.budget import lock_budget
        from app.workflow.engine import NotFound, Stage, WorkflowError
        from app.workflow.media import invalidate_scene_assets

        request = VoiceRequest.model_validate(request.model_dump())
        if not request.confirmed:
            raise WorkflowError("Подтвердите изменение постоянного голоса персонажа.")
        settings = request.settings.model_dump(exclude_none=True)
        with self.sessions.begin() as session:
            lock_budget(session)
            ensure_library(session, owner)
            character = session.get(Character, (owner, character_id))
            if character is None:
                raise NotFound("Персонаж не найден.")
            if (
                character.voice_id == request.voice_id
                and character.voice_settings == settings
            ):
                return {
                    "character_id": character_id,
                    "voice_id": character.voice_id,
                    "voice_settings": settings,
                }
            character.voice_id = request.voice_id
            character.voice_settings = settings
            projects = session.scalars(
                select(Project)
                .where(Project.owner_id == owner, Project.storyboard_version > 0)
                .with_for_update()
            ).all()
            for project in projects:
                versions = session.scalars(
                    select(SceneVersion)
                    .join(
                        StoryboardScene,
                        StoryboardScene.scene_version_id == SceneVersion.id,
                    )
                    .join(Storyboard, Storyboard.id == StoryboardScene.storyboard_id)
                    .where(
                        Storyboard.project_id == project.id,
                        Storyboard.version == project.storyboard_version,
                    )
                ).all()
                changed = False
                for version in versions:
                    content = SceneContent.model_validate(version.content)
                    slots = {
                        index
                        for index, line in enumerate(content.dialogues, 1)
                        if line.character_id == character_id
                    }
                    if not slots:
                        continue
                    assets = session.scalars(
                        select(Asset).where(
                            Asset.scene_id == version.scene_id,
                            Asset.kind.in_([f"audio:{index}" for index in slots]),
                        )
                    ).all()
                    if assets:
                        invalidate_scene_assets(
                            session,
                            project.id,
                            version.scene_id,
                            ["audio", "animatic", "subtitles", "lip_sync", "render"],
                            slots,
                        )
                        changed = True
                if changed:
                    project.row_version += 1
                    if project.stage in {
                        Stage.AUDIO_REVIEW,
                        Stage.ANIMATIC_REVIEW,
                        Stage.ANIMATIC_APPROVED,
                        Stage.VIDEO_REVIEW,
                        Stage.VIDEO_APPROVED,
                    }:
                        project.stage = Stage.AUDIO_REVIEW
            return {
                "character_id": character_id,
                "voice_id": character.voice_id,
                "voice_settings": settings,
            }
