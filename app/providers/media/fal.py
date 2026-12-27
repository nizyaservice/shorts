"""fal.ai Queue REST adapter. Only input transfers use the SDK's upload retries."""

import math
import re
from io import BytesIO

import httpx
from fal_client import SyncClient
from PIL import Image

from app.providers.media.base import MediaProviderError, VideoTask
from app.providers.media.download import check_media_url, download_video
from app.workflow.engine import WorkflowError

QUEUE = "https://queue.fal.run/fal-ai/kling-video"
CDN = ("fal.media",)
# Do not permit a configurable arbitrary host or endpoint with an incompatible schema.
DURATIONS = {
    "fal-ai/kling-video/v3/pro/image-to-video": range(3, 16),
    "fal-ai/kling-video/v3/standard/image-to-video": range(3, 16),
    "fal-ai/kling-video/v2.6/pro/image-to-video": (5, 10),
}


def video_config(settings, target, request):
    model = settings.fal_video_model
    key = settings.fal_key.get_secret_value().strip()
    if not key or any(not 33 <= ord(c) <= 126 for c in key) or model not in DURATIONS:
        raise WorkflowError("Укажите FAL_KEY и поддерживаемый FAL_VIDEO_MODEL.")
    audio = request.generate_audio
    if audio is None:
        audio = settings.fal_video_generate_audio
    rate = (
        settings.fal_video_audio_estimate_cents_per_second
        if audio
        else settings.fal_video_estimate_cents_per_second
    )
    if rate <= 0:
        raise WorkflowError(
            "Задайте положительную оценку fal.ai за секунду для выбранного режима звука."
        )
    durations = DURATIONS[model]
    duration = request.duration or next(
        (n for n in durations if n >= math.ceil(target)), None
    )
    if duration not in durations or duration < target:
        raise WorkflowError(
            f"Длительность должна покрывать сцену ({target:.2f} с). Допустимо: {', '.join(map(str, durations))} с."
        )
    parameters = {
        "duration": duration,
        "generate_audio": audio,
        "negative_prompt": (
            settings.fal_video_negative_prompt
            if request.negative_prompt is None
            else request.negative_prompt
        ),
        "use_end_frame": request.use_end_frame,
    }
    if "/v3/" in model:
        parameters["cfg_scale"] = (
            settings.fal_video_cfg_scale
            if request.cfg_scale is None
            else request.cfg_scale
        )
    elif request.cfg_scale is not None:
        raise WorkflowError("cfg_scale доступен только для Kling v3 на fal.ai.")
    return model, parameters, duration * rate


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,200}", value):
        raise MediaProviderError(
            "fal.ai: отсутствует корректный request_id. Проверьте историю запросов."
        )
    return value


def _validate_frame(data):
    if len(data) > 50 * 1024 * 1024:
        raise ValueError
    with Image.open(BytesIO(data)) as image:
        w, h = image.size
        if image.format != "PNG" or min(w, h) < 300 or not 0.4 <= w / h <= 2.5:
            raise ValueError
        image.verify()


class ResultRejected(Exception):
    """The queue completed with a rejected or cancelled model result."""


class FalVideoProvider:
    def __init__(self, key, timeout):
        self.key = key.strip()
        self.timeout = timeout

    def _request(self, method, path, payload=None):
        headers = {"Authorization": f"Key {self.key}"}
        if method == "POST":
            headers.update({"X-Fal-No-Retry": "1", "X-Fal-Store-IO": "0"})
        try:
            with httpx.Client(
                timeout=self.timeout,
                transport=httpx.HTTPTransport(retries=0),
                follow_redirects=False,
            ) as client:
                response = client.request(
                    method, QUEUE + path, headers=headers, json=payload
                )
                if (
                    method == "GET"
                    and not path.endswith("/status")
                    and response.status_code in {422, 499}
                ):
                    raise ResultRejected
                if (
                    method == "PUT"
                    and response.status_code == 400
                    and response.json().get("status") == "ALREADY_COMPLETED"
                ):
                    return {"status": "ALREADY_COMPLETED"}
                response.raise_for_status()
                result = response.json()
                if not isinstance(result, dict):
                    raise MediaProviderError("fal.ai: некорректный формат ответа.")
                return result
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            raise MediaProviderError(
                f"fal.ai: HTTP {code}.",
                uncertain=code >= 500 or code in {408, 409} or code < 400,
            ) from None
        except (ValueError, httpx.HTTPError):
            raise MediaProviderError(
                "fal.ai: ответ не получен или повреждён."
            ) from None

    def submit(
        self, model, prompt, first, last, parameters, job_id, *, before_submit=None
    ):
        if model not in DURATIONS or parameters["duration"] not in DURATIONS[model]:
            raise MediaProviderError(
                "fal.ai: недопустимая модель или длительность.", uncertain=False
            )
        if not self.key or not prompt.strip() or len(prompt) > 2500:
            raise MediaProviderError("Проверьте FAL_KEY и промпт.", uncertain=False)
        payload = {
            "prompt": prompt,
            "duration": str(parameters["duration"]),
            "negative_prompt": parameters["negative_prompt"],
            "generate_audio": parameters["generate_audio"],
            "enable_safety_checker": True,
        }
        if "/v3/" in model:
            payload["cfg_scale"] = parameters["cfg_scale"]
        # Upload both frames before the one and only paid queue submission.
        try:
            _validate_frame(first)
            if last is not None:
                _validate_frame(last)
            files = SyncClient(key=self.key, default_timeout=self.timeout)
            payload["start_image_url"] = check_media_url(
                files.upload(first, "image/png"), CDN
            )
            if last is not None:
                payload["end_image_url"] = check_media_url(
                    files.upload(last, "image/png"), CDN
                )
        except Exception:  # noqa: BLE001 - SDK errors may include private URLs and headers
            raise MediaProviderError(
                "fal.ai: проверьте кадры PNG (от 300×300, пропорции 0.4–2.5), ключ и доступ к CDN. Генерация не отправлена.",
                uncertain=False,
            ) from None
        if before_submit is not None:
            before_submit()
        result = self._request("POST", "/" + model.split("/", 2)[2], payload)
        return VideoTask(_identifier(result.get("request_id")), "polling")

    def cancel(self, task_id):
        data = self._request("PUT", f"/requests/{_identifier(task_id)}/cancel")
        return data.get("status")

    def poll(self, task_id, job_id):
        path = f"/requests/{_identifier(task_id)}"
        state = self._request("GET", path + "/status")
        if state.get("request_id", task_id) != task_id:
            raise MediaProviderError("fal.ai: неверный request_id в статусе.")
        status = state.get("status")
        if status in {"IN_QUEUE", "IN_PROGRESS"}:
            return VideoTask(task_id, "polling")
        if status in {"CANCELLED", "CANCELED"}:
            return VideoTask(task_id, "cancelled")
        if status != "COMPLETED":
            raise MediaProviderError("fal.ai: неизвестный статус.")
        if state.get("error") or state.get("error_type"):
            return VideoTask(task_id, "failed")
        try:
            result = self._request("GET", path)
        except ResultRejected:
            return VideoTask(task_id, "failed")
        video = result.get("video")
        if not isinstance(video, dict):
            raise MediaProviderError("fal.ai: нет видео в результате.")
        url = check_media_url(video.get("url"), CDN)
        return VideoTask(task_id, "succeeded", url)

    def download(self, url):
        return download_video(url, self.timeout, CDN)
