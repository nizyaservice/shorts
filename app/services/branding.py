from datetime import UTC, timedelta

from sqlalchemy import select, update

from app.models.db import BrandChange, BrandProfile, UserProfile, now
from app.workflow.engine import Conflict, NotFound, WorkflowError


def latest(session, owner, kind):
    return session.scalar(
        select(BrandChange)
        .where(
            BrandChange.owner_id == owner,
            BrandChange.kind == kind,
            BrandChange.confirmed_at.is_not(None),
        )
        .order_by(BrandChange.confirmed_at.desc(), BrandChange.id.desc())
        .limit(1)
    )


def end_card(session, owner):
    row = latest(session, owner, "endcard")
    if row and row.storage_key:
        return {"id": row.id, "duration_seconds": row.seconds}
    return None


def check_length(seconds, card):
    if card and seconds + card["duration_seconds"] > 60:
        raise WorkflowError(
            f"Сюжет {seconds:g} с и заставка {card['duration_seconds']} с превышают 60 с. "
            f"Сократите сюжет до {60 - card['duration_seconds']} с или выберите более короткую заставку."
        )


def _view(row):
    return {
        "id": row.id,
        "kind": row.kind,
        "name": row.name,
        "duration_seconds": row.seconds,
        "confirmed": row.confirmed_at is not None,
    }


class Branding:
    def __init__(self, sessions, storage):
        self.sessions = sessions
        self.storage = storage

    def _propose(self, owner, kind, **values):
        from app.services.library import ensure_library

        with self.sessions.begin() as session:
            ensure_library(session, owner)
            previous = latest(session, owner, kind)
            row = BrandChange(
                owner_id=owner,
                kind=kind,
                previous_id=previous.id if previous else None,
                **values,
            )
            session.add(row)
            session.flush()
            return _view(row)

    def rename(self, owner, name):
        name = name.strip()
        if not 1 <= len(name) <= 100 or not name.isprintable():
            raise WorkflowError(
                "Укажите название бренда в одну строку, от 1 до 100 символов."
            )
        return self._propose(owner, "name", name=name)

    def upload(self, owner, content, seconds=2):
        if type(seconds) is not int or not 1 <= seconds <= 5:
            raise WorkflowError("Длительность заставки — от 1 до 5 целых секунд.")
        key = self.storage.save_reference(owner, content)
        try:
            return self._propose(owner, "endcard", storage_key=key, seconds=seconds)
        except Exception:
            self.storage.delete(key)
            raise

    def remove(self, owner):
        return self._propose(owner, "endcard", seconds=0)

    @staticmethod
    def _owned(session, owner, identifier):
        row = session.get(BrandChange, identifier)
        if not row or row.owner_id != owner:
            raise NotFound("Изменение бренда не найдено.")
        return row

    def image(self, owner, identifier):
        with self.sessions() as session:
            row = self._owned(session, owner, identifier)
            if not row.storage_key:
                raise NotFound("Изображение отсутствует.")
            return self.storage.read(row.storage_key)

    def confirm(self, owner, identifier):
        with self.sessions.begin() as session:
            session.execute(
                update(UserProfile)
                .where(UserProfile.id == owner)
                .values(active_project_id=UserProfile.active_project_id)
            )
            row = self._owned(session, owner, identifier)
            active = latest(session, owner, row.kind)
            if row.confirmed_at or row.previous_id != (active.id if active else None):
                if active and active.id == row.id:
                    return _view(row)
                raise Conflict(
                    "Настройки уже изменились. Подготовьте новый вариант через /brand."
                )
            if row.kind == "name":
                session.get(BrandProfile, owner).name = row.name
            elif row.storage_key:
                self.storage.size(row.storage_key)
            row.confirmed_at = now()
            if active and row.confirmed_at <= active.confirmed_at.replace(tzinfo=UTC):
                row.confirmed_at = active.confirmed_at.replace(tzinfo=UTC) + timedelta(
                    microseconds=1
                )
            return _view(row)
