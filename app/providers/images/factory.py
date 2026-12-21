import re
from dataclasses import dataclass

from app.config.settings import Settings
from app.providers.images.base import ImageProvider
from app.providers.images.gemini import GeminiImageProvider
from app.providers.images.mock import MockImageProvider
from app.providers.images.openai import OpenAIImageProvider
from app.workflow.engine import WorkflowError


@dataclass(frozen=True)
class ImageConfiguration:
    model: str
    parameters: dict
    estimate_cents: int


def image_config(settings: Settings, provider: str) -> ImageConfiguration:
    if provider == "mock":
        return ImageConfiguration("mock-keyframe", {}, 0)
    if (
        provider == "openai"
        and settings.openai_api_key.get_secret_value()
        and settings.openai_image_model.strip()
        and settings.openai_image_estimate_cents > 0
    ):
        size = re.fullmatch(
            r"([1-9]\d{0,3})x([1-9]\d{0,3})", settings.openai_image_size
        )
        if size is None or not 0 < int(size[1]) < int(size[2]) <= 3840:
            raise WorkflowError(
                "OPENAI_IMAGE_SIZE должен задавать поддерживаемый вертикальный размер WIDTHxHEIGHT."
            )
        return ImageConfiguration(
            settings.openai_image_model,
            {
                "size": settings.openai_image_size,
                "quality": settings.openai_image_quality,
            },
            settings.openai_image_estimate_cents,
        )
    if (
        provider == "gemini"
        and settings.gemini_api_key.get_secret_value()
        and settings.gemini_image_model.strip()
        and settings.gemini_image_estimate_cents > 0
    ):
        return ImageConfiguration(
            settings.gemini_image_model,
            {"size": settings.gemini_image_size},
            settings.gemini_image_estimate_cents,
        )
    raise WorkflowError(
        "Настройте API-ключ, модель и положительную оценку стоимости выбранного провайдера."
    )


def make_image_provider(settings: Settings, provider: str) -> ImageProvider:
    image_config(settings, provider)
    if provider == "mock":
        return MockImageProvider()
    if provider == "openai":
        return OpenAIImageProvider(
            settings.openai_api_key.get_secret_value(), settings.image_timeout_seconds
        )
    return GeminiImageProvider(
        settings.gemini_api_key.get_secret_value(), settings.image_timeout_seconds
    )
