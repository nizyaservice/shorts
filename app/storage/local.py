from io import BytesIO
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError

from app.workflow.engine import WorkflowError

MAX_REFERENCE_BYTES = 10 * 1024 * 1024


class Storage(Protocol):
    def save_reference(self, owner: int, content: bytes) -> str: ...
    def delete(self, key: str) -> None: ...


class LocalStorage:
    def __init__(self, root: Path):
        self.root = root.resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):
            raise WorkflowError("Недопустимый путь хранения.")
        return path

    def save_reference(self, owner: int, content: bytes) -> str:
        if not content or len(content) > MAX_REFERENCE_BYTES:
            raise WorkflowError("Размер изображения должен быть не более 10 МБ.")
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
                key = f"references/{owner}/{uuid4().hex}.png"
                path = self._path(key)
                path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with path.open("xb") as output:
                        normalized.save(output, format="PNG")
                except OSError:
                    path.unlink(missing_ok=True)
                    raise
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise WorkflowError("Файл не является корректным изображением.") from exc
        return key

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)
