from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class AudioResult:
    data: bytes
    format: str
    alignment: dict | None
    request_id: str | None = None
    usage: dict | None = None


@dataclass(frozen=True)
class VideoTask:
    task_id: str | None
    status: str
    result_url: str | None = None
    actual_cents: int | None = None
    usage: dict | None = None


class MediaProviderError(Exception):
    def __init__(self, message, *, uncertain=True, request_id=None):
        super().__init__(message)
        self.uncertain = uncertain
        self.request_id = request_id


class AudioProvider(Protocol):
    def generate(
        self, model: str, text: str, voice_id: str, voice_settings: dict
    ) -> AudioResult: ...


class VideoProvider(Protocol):
    def submit(
        self,
        model: str,
        prompt: str,
        first: bytes,
        last: bytes | None,
        parameters: dict,
        job_id: str,
        *,
        before_submit: Callable[[], None] | None = None,
    ) -> VideoTask: ...
    def poll(self, task_id: str | None, job_id: str) -> VideoTask: ...
    def download(self, url: str) -> bytes: ...
