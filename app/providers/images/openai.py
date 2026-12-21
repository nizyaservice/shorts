import base64
import binascii

from openai import APIStatusError, OpenAI, OpenAIError

from app.providers.images.base import ImageInput, ImageProviderError, ImageResult


class OpenAIImageProvider:
    def __init__(self, api_key: str, timeout: int):
        self.client = OpenAI(api_key=api_key, max_retries=0, timeout=timeout)

    def generate(
        self,
        model: str,
        prompt: str,
        inputs: list[ImageInput],
        parameters: dict,
        request_id: str,
    ) -> ImageResult:
        kwargs = {
            "model": model,
            "prompt": prompt,
            "n": 1,
            "size": parameters["size"],
            "quality": parameters["quality"],
            "output_format": "png",
        }
        try:
            if inputs:
                response = self.client.images.edit(
                    image=[(item.name, item.data, item.mime_type) for item in inputs],
                    **kwargs,
                )
            else:
                response = self.client.images.generate(**kwargs)
        except APIStatusError as exc:
            uncertain = exc.status_code >= 500 or exc.status_code in {408, 409}
            raise ImageProviderError(
                f"OpenAI: HTTP {exc.status_code}.",
                uncertain=uncertain,
                request_id=exc.request_id,
            ) from exc
        except OpenAIError as exc:
            raise ImageProviderError("OpenAI: результат запроса неизвестен.") from exc
        external_id = getattr(response, "_request_id", None)
        try:
            return ImageResult(
                base64.b64decode(response.data[0].b64_json, validate=True), external_id
            )
        except (IndexError, TypeError, binascii.Error, AttributeError) as exc:
            raise ImageProviderError(
                "OpenAI: изображение не получено.", request_id=external_id
            ) from exc
