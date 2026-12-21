import shutil
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError

from app.workflow.engine import WorkflowError

MAX_REFERENCE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_BYTES = 40 * 1024 * 1024
MAX_MEDIA_BYTES = 100 * 1024 * 1024
MAX_UPLOAD_BYTES = 50 * 1024 * 1024


class Storage(Protocol):
    def save_reference(self, owner: int, content: bytes) -> str: ...
    def save_frame(
        self, project_id: str, scene_number: int, version_id: str, content: bytes
    ) -> tuple[str, int, int]: ...
    def save_media(
        self,
        project_id: str,
        scene_number: int,
        version_id: str,
        kind: str,
        extension: str,
        content: bytes,
    ) -> str: ...
    def save_project_input(
        self, project_id: str, media_id: str, extension: str, content: bytes
    ) -> tuple[str, dict]: ...
    def copy_to(self, key: str, destination: Path) -> None: ...
    def publish_tree(self, key: str, directory: Path) -> None: ...
    def delete_tree(self, key: str) -> None: ...
    def size(self, key: str) -> int: ...
    def iter_bytes(self, key: str): ...
    def read(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


class LocalStorage:
    def __init__(self, root: Path):
        self.root = root.resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):
            raise WorkflowError("Недопустимый путь хранения.")
        return path

    def _save_image(
        self, key: str, content: bytes, max_bytes: int, *, portrait: bool = False
    ) -> tuple[str, int, int]:
        if not content or len(content) > max_bytes:
            raise WorkflowError(
                f"Размер изображения должен быть не более {max_bytes // (1024 * 1024)} МБ."
            )
        path = self._path(key)
        try:
            with Image.open(BytesIO(content)) as image:
                if (
                    image.format not in {"JPEG", "PNG", "WEBP"}
                    or image.width * image.height > 24_000_000
                    or getattr(image, "is_animated", False)
                ):
                    raise WorkflowError(
                        "Поддерживаются статичные JPEG, PNG и WebP до 24 Мп."
                    )
                normalized = ImageOps.exif_transpose(image).convert("RGBA")
                if portrait and normalized.height <= normalized.width:
                    raise WorkflowError(
                        "Провайдер вернул кадр в неподходящей ориентации; требуется вертикальный кадр."
                    )
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as output:
                    try:
                        normalized.save(output, format="PNG")
                    except Exception:
                        path.unlink(missing_ok=True)
                        raise
                return key, normalized.width, normalized.height
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise WorkflowError(
                "Файл не является корректным изображением или не сохранён."
            ) from exc

    def save_reference(self, owner: int, content: bytes) -> str:
        key, _, _ = self._save_image(
            f"references/{owner}/{uuid4().hex}.png", content, MAX_REFERENCE_BYTES
        )
        return key

    def save_frame(
        self, project_id: str, scene_number: int, version_id: str, content: bytes
    ) -> tuple[str, int, int]:
        key = (
            f"projects/{project_id}/scenes/{scene_number:03}/keyframes/{version_id}.png"
        )
        return self._save_image(key, content, MAX_IMAGE_BYTES, portrait=True)

    def save_media(
        self, project_id, scene_number, version_id, kind, extension, content
    ):
        if (
            kind not in {"audio", "video", "animatic"}
            or extension not in {"mp3", "wav", "mp4"}
            or not content
            or len(content) > MAX_MEDIA_BYTES
        ):
            raise WorkflowError("Недопустимый формат или размер медиаматериала.")
        prefix = (
            f"projects/{project_id}/scenes/{scene_number:03}/{kind}"
            if kind != "animatic"
            else f"projects/{project_id}/animatic"
        )
        key = f"{prefix}/{version_id}.{extension}"
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("xb") as output:
                try:
                    output.write(content)
                except OSError:
                    path.unlink(missing_ok=True)
                    raise
        except OSError as exc:
            raise WorkflowError("Не удалось сохранить медиаматериал.") from exc
        return key

    def save_project_input(self, project_id, media_id, extension, content):
        key = f"projects/{project_id}/inputs/{media_id}.{extension}"
        if extension == "png":
            stored, width, height = self._save_image(key, content, MAX_REFERENCE_BYTES)
            return stored, {"width": width, "height": height}
        if (
            extension not in {"mp3", "wav"}
            or not content
            or len(content) > MAX_UPLOAD_BYTES
        ):
            raise WorkflowError(
                "Поддерживаются MP3/WAV до 50 МБ и изображения логотипа до 10 МБ."
            )
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            try:
                output.write(content)
            except OSError:
                path.unlink(missing_ok=True)
                raise
        return key, {}

    def copy_to(self, key, destination):
        source = self._path(key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as incoming, destination.open("xb") as output:
            try:
                shutil.copyfileobj(incoming, output, length=1024 * 1024)
            except OSError:
                destination.unlink(missing_ok=True)
                raise

    def publish_tree(self, key, directory):
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise WorkflowError("Каталог версии уже существует.")
        with TemporaryDirectory(
            prefix=".render-staging-", dir=target.parent
        ) as staging:
            copied = Path(staging) / "files"
            shutil.copytree(directory, copied)
            copied.rename(target)

    def delete_tree(self, key):
        path = self._path(key)
        if path.is_dir():
            shutil.rmtree(path)

    def size(self, key):
        try:
            return self._path(key).stat().st_size
        except OSError as exc:
            raise WorkflowError("Файл недоступен.") from exc

    def iter_bytes(self, key):
        with self._path(key).open("rb") as source:
            while chunk := source.read(1024 * 1024):
                yield chunk

    def read(self, key: str) -> bytes:
        path = self._path(key)
        try:
            if path.stat().st_size > (
                MAX_IMAGE_BYTES if path.suffix == ".png" else MAX_MEDIA_BYTES
            ):
                raise WorkflowError("Файл превышает допустимый размер.")
            return path.read_bytes()
        except OSError as exc:
            raise WorkflowError("Файл недоступен.") from exc

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


def preview_jpeg(content: bytes) -> bytes:
    with Image.open(BytesIO(content)) as image:
        rgb = image.convert("RGB")
        rgb.thumbnail((1080, 1920))
        output = BytesIO()
        rgb.save(output, format="JPEG", quality=88)
        return output.getvalue()
