import base64
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx

from app.providers.media.base import MediaProviderError, VideoTask

MAX_VIDEO_BYTES = 100 * 1024 * 1024
# Result URLs are signed by Kling and served through documented Kuaishou/Kling CDN domains.
CDN_SUFFIXES = ("klingai.com", "kwimgs.com", "inkwai.com", "kling.ai", "kwaicdn.com")
SUPPORTED_MODELS = {"kling-2.6", "kling-3.0"}


class KlingProvider:
    BASE = "https://api-singapore.klingai.com"

    def __init__(self, api_key, timeout):
        self.api_key = api_key
        self.timeout = timeout

    def _request(self, method, path, **kwargs):
        try:
            with httpx.Client(
                timeout=self.timeout,
                transport=httpx.HTTPTransport(retries=0),
                follow_redirects=False,
            ) as client:
                response = client.request(
                    method,
                    self.BASE + path,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    **kwargs,
                )
                response.raise_for_status()
                result = response.json()
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            raise MediaProviderError(
                f"Kling: HTTP {code}.",
                uncertain=code >= 500 or code in {408, 409},
                request_id=exc.response.headers.get("x-request-id"),
            ) from exc
        except (httpx.RequestError, ValueError) as exc:
            raise MediaProviderError("Kling: исход запроса неизвестен.") from exc
        if result.get("code") != 0:
            # Provider errors can include ambiguous duplicate external IDs; reconcile by ID.
            raise MediaProviderError(
                "Kling: API вернул ошибку.", request_id=result.get("request_id")
            )
        return result.get("data")

    def submit(self, model, prompt, first, last, parameters, job_id):
        if model not in SUPPORTED_MODELS:
            raise MediaProviderError(
                "Не поддерживается выбранная схема API Kling.", uncertain=False
            )
        contents = [
            {"type": "prompt", "text": prompt},
            {"type": "first_frame", "url": base64.b64encode(first).decode("ascii")},
        ]
        if last:
            contents.append(
                {"type": "last_frame", "url": base64.b64encode(last).decode("ascii")}
            )
        settings = {
            "audio": "off",
            "duration": parameters["duration"],
            "resolution": parameters["resolution"],
        }
        if model == "kling-3.0":
            settings["multi_shot"] = False
        data = self._request(
            "POST",
            f"/image-to-video/{model}",
            json={
                "contents": contents,
                "settings": settings,
                "options": {
                    "external_task_id": job_id,
                    "watermark_info": {"enabled": False},
                },
            },
        )
        if not isinstance(data, dict) or not data.get("id"):
            raise MediaProviderError("Kling не вернул идентификатор задачи.")
        return VideoTask(str(data["id"]), str(data.get("status", "submitted")))

    def poll(self, task_id, job_id):
        query = {"task_ids": task_id} if task_id else {"external_task_ids": job_id}
        data = self._request("GET", "/tasks", params=query)
        if not isinstance(data, list) or not data:
            return VideoTask(task_id, "not_found")
        item = next(
            (
                row
                for row in data
                if str(row.get("id")) == task_id or row.get("external_id") == job_id
            ),
            None,
        )
        if not item:
            return VideoTask(task_id, "not_found")
        result = next(
            (
                output.get("url")
                for output in item.get("outputs", [])
                if output.get("type") == "video" and output.get("url")
            ),
            None,
        )
        billing = item.get("billing") or []
        actual = None
        if billing and all(
            record.get("charge_type") == "cash" and record.get("currency") == "USD"
            for record in billing
        ):
            try:
                amount = sum(Decimal(record["amount"]) for record in billing)
                if amount.is_finite() and amount >= 0:
                    actual = int(
                        (amount * 100).to_integral_value(rounding=ROUND_CEILING)
                    )
            except (InvalidOperation, KeyError, TypeError, ValueError):
                pass
        usage = {"billing": billing} if billing else None
        return VideoTask(
            str(item["id"]), str(item.get("status")), result, actual, usage
        )

    def download(self, url):
        parsed = urlsplit(url)
        hostname = (parsed.hostname or "").lower()
        if (
            parsed.scheme != "https"
            or parsed.username
            or parsed.password
            or parsed.port not in {None, 443}
            or not any(
                hostname == suffix or hostname.endswith("." + suffix)
                for suffix in CDN_SUFFIXES
            )
        ):
            raise MediaProviderError("Kling: недопустимый адрес файла результата.")
        # Never pass provider credentials to a CDN or follow arbitrary redirects.
        try:
            with (
                httpx.Client(
                    timeout=self.timeout,
                    transport=httpx.HTTPTransport(retries=0),
                    follow_redirects=False,
                ) as client,
                client.stream("GET", url) as response,
            ):
                response.raise_for_status()
                content = bytearray()
                for chunk in response.iter_bytes():
                    content.extend(chunk)
                    if len(content) > MAX_VIDEO_BYTES:
                        raise MediaProviderError("Видео превышает 100 МБ.")
                return bytes(content)
        except (httpx.HTTPError, ValueError) as exc:
            raise MediaProviderError("Kling: не удалось скачать видео.") from exc
