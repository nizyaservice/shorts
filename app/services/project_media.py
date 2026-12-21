from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import select

from app.models.db import ProjectMedia
from app.models.render import ProjectMediaView
from app.rendering.ffmpeg import probe_path
from app.storage.local import MAX_REFERENCE_BYTES, MAX_UPLOAD_BYTES
from app.workflow.engine import NotFound, WorkflowError


def media_view(row):
    return ProjectMediaView.model_validate(row, from_attributes=True)


class ProjectMediaLibrary:
    def __init__(self, studio, storage):
        self.studio = studio
        self.sessions = studio.sessions
        self.storage = storage

    def upload(self, owner, project_id, kind, name, content):
        if (
            kind not in {"music", "sfx", "logo"}
            or not name.strip()
            or len(name.strip()) > 150
        ):
            raise WorkflowError(
                "Укажите тип music, sfx или logo и название длиной до 150 символов."
            )
        if not content or len(content) > (
            MAX_REFERENCE_BYTES if kind == "logo" else MAX_UPLOAD_BYTES
        ):
            raise WorkflowError("Размер файла превышает лимит загрузки.")
        with self.sessions() as session:
            project = self.studio._project(session, owner, project_id)
        identifier = uuid4().hex
        details = {}
        if kind == "logo":
            extension, mime = "png", "image/png"
        else:
            if content[:4] == b"RIFF" and content[8:12] == b"WAVE":
                extension, mime = "wav", "audio/wav"
            elif content[:3] == b"ID3" or (
                len(content) >= 2 and content[0] == 255 and content[1] & 224 == 224
            ):
                extension, mime = "mp3", "audio/mpeg"
            else:
                raise WorkflowError("Загрузите аудиофайл MP3 или WAV.")
            with TemporaryDirectory(prefix="nizya-upload-") as folder:
                path = Path(folder) / f"input.{extension}"
                path.write_bytes(content)
                details = probe_path(
                    path,
                    "audio",
                    max_duration=600 if kind == "music" else 60,
                    input_format=extension,
                )
        key = None
        try:
            key, image_details = self.storage.save_project_input(
                project.id, identifier, extension, content
            )
            details.update(image_details)
            with self.sessions.begin() as session:
                self.studio._project(session, owner, project.id)
                row = ProjectMedia(
                    id=identifier,
                    project_id=project.id,
                    kind=kind,
                    name=name.strip(),
                    storage_key=key,
                    mime_type=mime,
                    details=details,
                )
                session.add(row)
                session.flush()
                return media_view(row)
        except Exception:
            if key:
                with self.sessions() as session:
                    if session.get(ProjectMedia, identifier) is None:
                        self.storage.delete(key)
            raise

    def list(self, owner, project_id=None):
        with self.sessions() as session:
            project = self.studio._project(session, owner, project_id)
            return [
                media_view(row)
                for row in session.scalars(
                    select(ProjectMedia)
                    .where(ProjectMedia.project_id == project.id)
                    .order_by(ProjectMedia.created_at, ProjectMedia.id)
                )
            ]

    def get(self, owner, media_id):
        with self.sessions() as session:
            row = session.get(ProjectMedia, media_id)
            if row is None:
                raise NotFound("Исходный материал проекта не найден.")
            self.studio._project(session, owner, row.project_id)
            return media_view(row), row.storage_key
