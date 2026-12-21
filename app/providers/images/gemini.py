import base64
import binascii

import httpx

from app.providers.images.base import ImageInput, ImageProviderError, ImageResult


class GeminiImageProvider:
    ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/interactions"

    def __init__(self, api_key: str, timeout: int):
        self.api_key = api_key
        self.timeout = timeout

    def generate(
        self,
        model: str,
        prompt: str,
        inputs: list[ImageInput],
        parameters: dict,
        request_id: str,
    ) -> ImageResult:
        parts = [{"type": "text", "text": prompt}]
        parts.extend(
            {
                "type": "image",
                "mime_type": item.mime_type,
                "data": base64.b64encode(item.data).decode("ascii"),
            }
            for item in inputs
        )
        payload = {
            "model": model,
            "input": parts,
            "store": False,
            "response_format": {
                "type": "image",
                "mime_type": "image/png",
                "aspect_ratio": "9:16",
                "image_size": parameters["size"],
            },
        }
        try:
            with httpx.Client(
                timeout=self.timeout,
                transport=httpx.HTTPTransport(retries=0),
                follow_redirects=False,
            ) as client:
                response = client.post(
                    self.ENDPOINT,
                    headers={
                        "x-goog-api-key": self.api_key,
                        "Api-Revision": "2026-05-20",
                    },
                    json=payload,
                )
                response.raise_for_status()
                result = response.json()
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            raise ImageProviderError(
                f"Gemini: HTTP {code}.", uncertain=code >= 500 or code in {408, 409}
            ) from exc
        except (httpx.RequestError, ValueError) as exc:
            raise ImageProviderError("Gemini: результат запроса неизвестен.") from exc
        external_id = result.get("id")
        if result.get("status") != "completed":
            raise ImageProviderError(
                "Gemini: взаимодействие не завершено.", request_id=external_id
            )
        try:
            for step in result.get("steps", []):
                if step.get("type") != "model_output":
                    continue
                for item in step.get("content", []):
                    if item.get("type") == "image" and item.get("data"):
                        return ImageResult(
                            base64.b64decode(item["data"], validate=True), external_id
                        )
        except (TypeError, binascii.Error, ValueError) as exc:
            raise ImageProviderError(
                "Gemini: некорректные данные изображения.", request_id=external_id
            ) from exc
        raise ImageProviderError(
            "Gemini: изображение не получено.", request_id=external_id
        )
