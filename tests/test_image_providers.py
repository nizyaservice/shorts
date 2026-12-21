import base64
import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from openai import APITimeoutError

from app.providers.images.base import ImageInput, ImageProviderError
from app.providers.images.gemini import GeminiImageProvider
from app.providers.images.openai import OpenAIImageProvider


def test_openai_image_generation_and_reference_edit(monkeypatch):
    sdk = Mock()
    factory = Mock(return_value=sdk)
    monkeypatch.setattr("app.providers.images.openai.OpenAI", factory)
    output = SimpleNamespace(
        data=[SimpleNamespace(b64_json=base64.b64encode(b"image").decode())],
        _request_id="req-test",
    )
    sdk.images.generate.return_value = output
    sdk.images.edit.return_value = output
    adapter = OpenAIImageProvider("fake", 30)
    factory.assert_called_once_with(api_key="fake", max_retries=0, timeout=30)
    parameters = {"size": "1024x1536", "quality": "medium"}
    result = adapter.generate("model-config", "prompt", [], parameters, "job")
    assert result.data == b"image" and result.request_id == "req-test"
    sdk.images.generate.assert_called_once_with(
        model="model-config", prompt="prompt", n=1, output_format="png", **parameters
    )
    adapter.generate(
        "model-config",
        "prompt",
        [ImageInput("ref.png", b"reference")],
        parameters,
        "job",
    )
    sdk.images.edit.assert_called_once_with(
        image=[("ref.png", b"reference", "image/png")],
        model="model-config",
        prompt="prompt",
        n=1,
        output_format="png",
        **parameters,
    )
    sdk.images.edit.side_effect = APITimeoutError(request=Mock())
    with pytest.raises(ImageProviderError) as error:
        adapter.generate(
            "model-config",
            "prompt",
            [ImageInput("ref.png", b"reference")],
            parameters,
            "job",
        )
    assert error.value.uncertain
    assert sdk.images.edit.call_count == 2


def test_gemini_interactions_request_and_response(monkeypatch):
    requests = []

    def respond(request):
        requests.append(request)
        assert request.url == httpx.URL(GeminiImageProvider.ENDPOINT)
        assert request.headers["x-goog-api-key"] == "fake"
        payload = json.loads(request.content)
        assert payload["model"] == "configured-model"
        assert payload["store"] is False
        assert payload["response_format"] == {
            "type": "image",
            "mime_type": "image/png",
            "aspect_ratio": "9:16",
            "image_size": "1K",
        }
        assert payload["input"][1] == {
            "type": "image",
            "mime_type": "image/png",
            "data": base64.b64encode(b"ref").decode(),
        }
        return httpx.Response(
            200,
            json={
                "id": "interaction-test",
                "status": "completed",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {
                                "type": "image",
                                "data": base64.b64encode(b"result").decode(),
                            }
                        ],
                    }
                ],
            },
        )

    client_class = httpx.Client
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(
        "app.providers.images.gemini.httpx.Client",
        lambda **kwargs: client_class(transport=transport),
    )
    result = GeminiImageProvider("fake", 30).generate(
        "configured-model",
        "prompt",
        [ImageInput("ref.png", b"ref")],
        {"size": "1K"},
        "job",
    )
    assert result.data == b"result" and result.request_id == "interaction-test"
    assert len(requests) == 1
