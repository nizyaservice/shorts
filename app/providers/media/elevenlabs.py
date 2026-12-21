import base64
import binascii
from urllib.parse import quote

import httpx

from app.providers.media.base import AudioResult, MediaProviderError


class ElevenLabsProvider:
    BASE = "https://api.elevenlabs.io/v1/text-to-speech"

    def __init__(self, api_key, timeout):
        self.api_key = api_key
        self.timeout = timeout

    def generate(self, model, text, voice_id, voice_settings):
        payload = {"text": text, "model_id": model}
        if voice_settings:
            payload["voice_settings"] = voice_settings
        try:
            with httpx.Client(
                timeout=self.timeout,
                transport=httpx.HTTPTransport(retries=0),
                follow_redirects=False,
            ) as client:
                response = client.post(
                    f"{self.BASE}/{quote(voice_id, safe='')}/with-timestamps",
                    params={"output_format": "mp3_44100_128"},
                    headers={"xi-api-key": self.api_key},
                    json=payload,
                )
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            raise MediaProviderError(
                f"ElevenLabs: HTTP {code}.",
                uncertain=code >= 500 or code in {408, 409},
                request_id=exc.response.headers.get("request-id"),
            ) from exc
        except (httpx.RequestError, ValueError) as exc:
            raise MediaProviderError("ElevenLabs: исход запроса неизвестен.") from exc
        request_id = response.headers.get("request-id")
        try:
            raw = base64.b64decode(data["audio_base64"], validate=True)
            alignment = data.get("alignment") or data.get("normalized_alignment")
        except (KeyError, TypeError, binascii.Error) as exc:
            raise MediaProviderError(
                "ElevenLabs: некорректный результат.", request_id=request_id
            ) from exc
        usage = (
            {"character_cost": response.headers.get("character-cost")}
            if response.headers.get("character-cost")
            else None
        )
        return AudioResult(raw, "mp3", alignment, request_id, usage)
