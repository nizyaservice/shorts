from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ImageInput:
    name: str
    data: bytes
    mime_type: str = "image/png"


@dataclass(frozen=True)
class ImageResult:
    data: bytes
    request_id: str | None = None


class ImageProviderError(Exception):
    def __init__(
        self, message: str, *, uncertain: bool = True, request_id: str | None = None
    ):
        super().__init__(message)
        self.uncertain = uncertain
        self.request_id = request_id


class ImageProvider(Protocol):
    def generate(
        self,
        model: str,
        prompt: str,
        inputs: list[ImageInput],
        parameters: dict,
        request_id: str,
    ) -> ImageResult: ...
