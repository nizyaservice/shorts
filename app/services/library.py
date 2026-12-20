from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.db import BrandProfile, Character, CharacterReference, UserProfile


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
    return {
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
