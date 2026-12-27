import json
from io import BytesIO

import httpx
import pytest
from PIL import Image
from pydantic import SecretStr, ValidationError

from app.models.media import VideoRequest
from app.providers.media.base import MediaProviderError
from app.providers.media.fal import FalVideoProvider, video_config
from app.workflow.engine import WorkflowError

MODEL = "fal-ai/kling-video/v3/pro/image-to-video"
ROOT = "/fal-ai/kling-video/requests/task-1"


def frame(size=(360, 640)):
    data = BytesIO()
    Image.new("RGB", size, "blue").save(data, "PNG")
    return data.getvalue()


@pytest.fixture
def fal_settings(settings):
    return settings.model_copy(
        update={
            "fal_key": SecretStr("fake:secret"),
            "fal_video_model": MODEL,
            "fal_video_estimate_cents_per_second": 12,
            "fal_video_audio_estimate_cents_per_second": 17,
        }
    )


@pytest.fixture
def fal(monkeypatch):
    client = httpx.Client
    calls = []
    responses = []

    def handler(request):
        calls.append(request)
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def stub(**kwargs):
        assert not kwargs["follow_redirects"]
        return client(transport=httpx.MockTransport(handler))

    class Files:
        def __init__(self, key, default_timeout):
            assert key == "fake:secret"

        def upload(self, data, mime):
            assert mime == "image/png" and data.startswith(b"\x89PNG")
            return "https://v3.fal.media/files/input.png"

    monkeypatch.setattr("app.providers.media.fal.SyncClient", Files)
    monkeypatch.setattr("app.providers.media.fal.httpx.Client", stub)
    return FalVideoProvider("fake:secret", 30), calls, responses


def test_fal_queue_contract_and_cdn(fal, fal_settings):
    provider, calls, responses = fal
    model, params, cents = video_config(
        fal_settings,
        4.1,
        VideoRequest(use_end_frame=True, cfg_scale=0.25, negative_prompt="blur"),
    )
    assert cents == 60
    responses.extend(
        [
            httpx.Response(
                200,
                json={"request_id": "task-1", "status_url": "https://evil.invalid/"},
            ),
            httpx.Response(200, json={"status": "IN_QUEUE"}),
            httpx.Response(200, json={"status": "IN_PROGRESS"}),
            httpx.Response(200, json={"status": "COMPLETED", "request_id": "task-1"}),
            httpx.Response(
                200,
                json={
                    "video": {
                        "url": "https://v3b.fal.media/files/b/clip.mp4?signature=private"
                    }
                },
            ),
            httpx.Response(200, content=b"video-data"),
        ]
    )
    task = provider.submit(model, "camera", frame(), frame(), params, "local-id")
    assert task.task_id == "task-1"
    for _ in range(2):
        assert provider.poll(task.task_id, "local-id").status == "polling"
    done = provider.poll(task.task_id, "local-id")
    assert (
        done.status == "succeeded"
        and provider.download(done.result_url) == b"video-data"
    )
    assert [r.url.path for r in calls] == [
        "/" + MODEL,
        ROOT + "/status",
        ROOT + "/status",
        ROOT + "/status",
        ROOT,
        "/files/b/clip.mp4",
    ]
    assert calls[0].method == "POST" and calls[0].headers["X-Fal-No-Retry"] == "1"
    assert all(
        r.url.host == "queue.fal.run"
        and r.headers["authorization"] == "Key fake:secret"
        for r in calls[:-1]
    )
    assert "authorization" not in calls[-1].headers
    payload = json.loads(calls[0].content)
    assert (
        payload["start_image_url"]
        == payload["end_image_url"]
        == "https://v3.fal.media/files/input.png"
    )
    assert payload["prompt"] == "camera" and payload["duration"] == "5"
    assert payload["generate_audio"] is False
    assert payload["cfg_scale"] == 0.25 and payload["negative_prompt"] == "blur"
    assert not responses


def test_fal_duration_and_options(fal_settings, fal):
    assert video_config(fal_settings, 1, VideoRequest())[1]["duration"] == 3
    assert video_config(fal_settings, 10.1, VideoRequest())[1]["duration"] == 11
    assert (
        video_config(fal_settings, 4, VideoRequest(duration=7, generate_audio=True))[2]
        == 119
    )
    with pytest.raises(WorkflowError):
        video_config(fal_settings, 5.1, VideoRequest(duration=5))
    with pytest.raises(WorkflowError):
        video_config(fal_settings, 15.1, VideoRequest())
    with pytest.raises(ValidationError):
        VideoRequest(cfg_scale=1.5)
    fal_settings.fal_video_model = MODEL.replace("v3/pro", "v3/standard")
    assert video_config(fal_settings, 4, VideoRequest())[2] == 48
    fal_settings.fal_video_model = MODEL.replace("v3", "v2.6")
    model, params, estimate = video_config(fal_settings, 5.01, VideoRequest())
    assert estimate == 120 and "cfg_scale" not in params
    with pytest.raises(WorkflowError):
        video_config(fal_settings, 3, VideoRequest(cfg_scale=0.3))
    with pytest.raises(WorkflowError):
        video_config(fal_settings, 3, VideoRequest(duration=4))
    provider, calls, responses = fal
    responses.append(httpx.Response(200, json={"request_id": "ext"}))
    assert provider.submit(model, "ok", frame(), None, params, "id").task_id == "ext"
    body = json.loads(calls[0].content)
    assert (
        "cfg_scale" not in body
        and "end_image_url" not in body
        and body["duration"] == "10"
    )
    fal_settings.fal_video_model = "https://attacker.invalid/submit"
    with pytest.raises(WorkflowError):
        video_config(fal_settings, 3, VideoRequest())


def test_fal_sanitizes_errors_and_limits_download(fal, fal_settings, monkeypatch):
    provider, calls, responses = fal
    model, params, _ = video_config(fal_settings, 4, VideoRequest())
    for bad in (b"not an image", frame((200, 310)), frame((320, 1600))):
        with pytest.raises(MediaProviderError) as err:
            provider.submit(model, "hello", bad, None, params, "local")
        assert not err.value.uncertain
    for url in (
        "http://fal.media/x",
        "https://127.0.0.1/x",
        "https://fal.media.example.org/x",
        "https://user@fal.media/x",
        "https://fal.media:8443/x",
    ):
        with pytest.raises(MediaProviderError):
            provider.download(url)
    assert not calls
    responses.extend(
        [
            httpx.Response(401, text="fake:secret"),
            httpx.Response(502),
            httpx.Response(200, json={}),
            httpx.ReadTimeout("fake:secret"),
        ]
    )
    for unknown in (False, True, True, True):
        with pytest.raises(MediaProviderError) as err:
            provider.submit(model, "hello", frame(), None, params, "job")
        assert "fake:secret" not in str(err.value)
        assert err.value.uncertain == unknown
    assert len(calls) == 4
    monkeypatch.setattr("app.providers.media.download.MAX_VIDEO_BYTES", 3)
    responses.extend(
        [
            httpx.Response(200, content=b"1234"),
            httpx.Response(302, headers={"Location": "https://localhost"}),
        ]
    )
    for _ in range(2):
        with pytest.raises(MediaProviderError):
            provider.download("https://v3.fal.media/result.mp4")
    assert len(calls) == 6


def test_fal_cancellation_and_terminal_errors(fal):
    provider, calls, responses = fal
    responses.extend(
        [
            httpx.Response(202, json={"status": "CANCELLATION_REQUESTED"}),
            httpx.Response(200, json={"status": "COMPLETED", "error": "private text"}),
            httpx.Response(200, json={"status": "COMPLETED"}),
            httpx.Response(422, json={"detail": "private text"}),
            httpx.Response(200, json={"status": "COMPLETED"}),
            httpx.Response(200, json={"video": {"url": "https://localhost/clip.mp4"}}),
        ]
    )
    assert provider.cancel("task-1") == "CANCELLATION_REQUESTED"
    assert calls[0].method == "PUT" and calls[0].url.path == ROOT + "/cancel"
    assert provider.poll("task-1", "local").status == "failed"
    assert provider.poll("task-1", "local").status == "failed"
    with pytest.raises(MediaProviderError):
        provider.poll("task-1", "local")
    with pytest.raises(MediaProviderError):
        provider.poll("../other", "local")
    assert len(calls) == 6


def test_telegram_video_options():
    from app.bot.production import video_options

    assert video_options([]) == VideoRequest()
    assert video_options(["end", "fal", "6", "silent"]) == VideoRequest(
        use_end_frame=True, provider="fal", duration=6, generate_audio=False
    )
    request = video_options(
        ['{"provider":"fal","cfg_scale":0.65,"negative_prompt":"fast   zoom"}']
    )
    assert request.cfg_scale == 0.65 and request.negative_prompt == "fast   zoom"
    for tokens in (
        ["audio", "silent"],
        ["mock", "fal"],
        ["4", "8"],
        ["unknown"],
        ["16"],
        ['{"fal_key":"no"}'],
    ):
        with pytest.raises(ValueError):
            video_options(tokens)


def test_fal_upload_cancelled_before_charge(fal, fal_settings):
    provider, calls, _ = fal
    model, params, _ = video_config(fal_settings, 4, VideoRequest())

    def cancel():
        raise MediaProviderError("Cancelled", uncertain=False)

    with pytest.raises(MediaProviderError, match="Cancelled"):
        provider.submit(
            model, "move", frame(), None, params, "job", before_submit=cancel
        )
    assert not calls
