from sqlalchemy import select, update

from app.models.db import (
    Approval,
    DirectorNote,
    Project,
    Revision,
    Scene,
    SceneVersion,
    Storyboard,
    StoryboardScene,
    UserProfile,
    now,
)
from app.models.schemas import NoteView
from app.workflow.engine import Conflict, NotFound, WorkflowError


def approved_revisions(owner):
    """Match the exact scene version, including edits carried into later boards."""
    return (
        select(Revision)
        .join(Project, Project.id == Revision.project_id)
        .join(
            Scene,
            (Scene.project_id == Project.id) & (Scene.number == Revision.scene_number),
        )
        .join(
            SceneVersion,
            (SceneVersion.scene_id == Scene.id)
            & (SceneVersion.version == Revision.new_scene_version),
        )
        .join(StoryboardScene, StoryboardScene.scene_version_id == SceneVersion.id)
        .join(Storyboard, Storyboard.id == StoryboardScene.storyboard_id)
        .join(
            Approval,
            (Approval.project_id == Storyboard.project_id)
            & (Approval.version == Storyboard.version),
        )
        .where(
            Project.owner_id == owner,
            Storyboard.project_id == Project.id,
            Approval.stage == "script",
            Approval.approved_by == owner,
        )
    )


def notes_for(owner):
    return (
        select(DirectorNote, Project.title)
        .join(Project, Project.id == DirectorNote.project_id)
        .where(Project.owner_id == owner)
        .order_by(DirectorNote.created_at.desc(), DirectorNote.id)
    )


def project_notes(session, project):
    rows = session.execute(
        notes_for(project.owner_id).where(
            DirectorNote.confirmed_at < project.created_at,
            DirectorNote.disabled_at.is_(None),
        )
    )
    return [note.text for note, _ in rows]


def view(note, title):
    return NoteView(
        id=note.id,
        project_id=note.project_id,
        project_title=title,
        revision_id=note.revision_id,
        text=note.text,
        created_at=note.created_at,
        confirmed_at=note.confirmed_at,
        disabled_at=note.disabled_at,
        status="disabled"
        if note.disabled_at
        else "active"
        if note.confirmed_at
        else "draft",
    )


class Memory:
    def __init__(self, studio):
        self.studio = studio

    def propose(self, owner, project_id=None, text=None, revision_id=None):
        with self.studio.sessions.begin() as session:
            if revision_id is not None:
                revision = session.scalar(
                    select(Revision)
                    .join(Project)
                    .where(Project.owner_id == owner, Revision.id == revision_id)
                )
                if revision is None or (
                    project_id is not None and project_id != revision.project_id
                ):
                    raise NotFound("Правка не найдена.")
                project_id = revision.project_id
                approved = session.scalar(
                    approved_revisions(owner).where(Revision.id == revision_id).limit(1)
                )
                if not approved:
                    raise Conflict("Сначала согласуйте сценарий с этой версией сцены.")
                if text is None:
                    text = revision.instruction
                    if len(text) > 400:
                        raise WorkflowError(
                            f"Сократите замечание до 400 символов: /remember_from {revision_id} ТЕКСТ"
                        )
            project = self.studio._project(session, owner, project_id)
            text = (text or "").strip()
            if not 1 <= len(text) <= 400 or any(
                ord(c) < 32 and c != "\n" for c in text
            ):
                raise WorkflowError(
                    "Сформулируйте правило для следующих роликов в 1–400 символах."
                )
            note = DirectorNote(
                project_id=project.id, text=text, revision_id=revision_id
            )
            session.add(note)
            session.flush()
            return view(note, project.title)

    def history(self, owner):
        with self.studio.sessions() as session:
            return [view(*row) for row in session.execute(notes_for(owner))]

    def _change(self, owner, identifier, confirm):
        with self.studio.sessions.begin() as session:
            # Serialize confirmations per owner, including the duplicate and size checks.
            session.execute(
                update(UserProfile)
                .where(UserProfile.id == owner)
                .values(active_project_id=UserProfile.active_project_id)
            )
            row = session.execute(
                notes_for(owner).where(DirectorNote.id == identifier)
            ).first()
            if not row:
                raise NotFound("Замечание не найдено.")
            note, title = row
            if not confirm:
                if not note.disabled_at:
                    note.disabled_at = now()
            elif note.disabled_at:
                raise Conflict("Замечание отключено. Подготовьте новый вариант.")
            elif not note.confirmed_at:
                active = session.scalars(
                    notes_for(owner).where(
                        DirectorNote.confirmed_at.is_not(None),
                        DirectorNote.disabled_at.is_(None),
                    )
                ).all()
                if len(active) >= 20:
                    raise Conflict("Уже действует 20 замечаний. Отключите лишние.")

                def normalize(value):
                    return " ".join(value.casefold().split())

                if any(normalize(item.text) == normalize(note.text) for item in active):
                    raise Conflict("Такое замечание уже действует.")
                note.confirmed_at = now()
            return view(note, title)

    def confirm(self, owner, identifier):
        return self._change(owner, identifier, True)

    def disable(self, owner, identifier):
        return self._change(owner, identifier, False)
