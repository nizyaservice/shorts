import base64
import json

import httpx
import pytest

from app.providers.media.base import MediaProviderError
from app.providers.media.elevenlabs import ElevenLabsProvider
from app.providers.media.kling import KlingProvider


def mock_client(monkeypatch, path, handler):
    client = httpx.Client
    monkeypatch.setattr(
        path, lambda **kwargs: client(transport=httpx.MockTransport(handler))
    )


def test_elevenlabs_documented_timestamps(monkeypatch):
    def respond(request):
        assert request.url.path == "/v1/text-to-speech/voice-test/with-timestamps"
        assert request.url.params["output_format"] == "mp3_44100_128"
        assert request.headers["xi-api-key"] == "fake"
        assert json.loads(request.content) == {
            "text": "Привет",
            "model_id": "configured",
            "voice_settings": {"stability": 0.5},
        }
        return httpx.Response(
            200,
            headers={"request-id": "speech-id", "character-cost": "6"},
            json={
                "audio_base64": base64.b64encode(b"mock-mp3").decode(),
                "alignment": {
                    "characters": ["П"],
                    "character_start_times_seconds": [0],
                    "character_end_times_seconds": [0.2],
                },
            },
        )

    mock_client(monkeypatch, "app.providers.media.elevenlabs.httpx.Client", respond)
    result = ElevenLabsProvider("fake", 30).generate(
        "configured", "Привет", "voice-test", {"stability": 0.5}
    )
    assert result.data == b"mock-mp3" and result.request_id == "speech-id"
    assert result.usage["character_cost"] == "6"


def test_kling_documented_submission_and_reconciliation(monkeypatch):
    requests = []

    def respond(request):
        requests.append(request)
        if request.method == "POST":
            assert request.url.path == "/image-to-video/kling-2.6"
            assert request.headers["authorization"] == "Bearer fake"
            payload = json.loads(request.content)
            assert payload["options"]["external_task_id"] == "local-id"
            assert payload["contents"][1] == {
                "type": "first_frame",
                "url": base64.b64encode(b"first").decode(),
            }
            assert payload["contents"][2]["type"] == "last_frame"
            assert payload["settings"] == {
                "audio": "off",
                "duration": 5,
                "resolution": "1080p",
            }
            return httpx.Response(
                200, json={"code": 0, "data": {"id": "task-id", "status": "submitted"}}
            )
        if request.url.path == "/tasks":
            assert request.url.params["external_task_ids"] == "local-id"
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": [
                        {
                            "id": "task-id",
                            "external_id": "local-id",
                            "status": "succeeded",
                            "outputs": [
                                {
                                    "type": "video",
                                    "url": "https://p1.a.kwimgs.com/video.mp4",
                                }
                            ],
                            "billing": [
                                {
                                    "charge_type": "cash",
                                    "currency": "USD",
                                    "amount": "0.25",
                                }
                            ],
                        }
                    ],
                },
            )
        assert "authorization" not in request.headers
        return httpx.Response(200, content=b"video-data")

    mock_client(monkeypatch, "app.providers.media.kling.httpx.Client", respond)
    provider = KlingProvider("fake", 30)
    task = provider.submit(
        "kling-2.6",
        "prompt",
        b"first",
        b"last",
        {"duration": 5, "resolution": "1080p"},
        "local-id",
    )
    assert task.task_id == "task-id"
    result = provider.poll(None, "local-id")
    assert result.actual_cents == 25 and result.status == "succeeded"
    assert provider.download(result.result_url) == b"video-data"
    with pytest.raises(MediaProviderError):
        provider.download("http://127.0.0.1/secret")
    assert len(requests) == 3
