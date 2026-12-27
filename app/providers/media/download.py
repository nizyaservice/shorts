from urllib.parse import urlsplit

import httpx

from app.providers.media.base import MediaProviderError

MAX_VIDEO_BYTES = 100 * 1024 * 1024


def check_media_url(url, suffixes):
    if (
        not isinstance(url, str)
        or not url
        or len(url) > 16384
        or any(ord(c) < 33 for c in url)
    ):
        raise MediaProviderError("Недопустимый URL медиаматериала.")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise MediaProviderError("Некорректный адрес медиаматериала.") from None
    hostname = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
        or not any(
            hostname == suffix or hostname.endswith("." + suffix) for suffix in suffixes
        )
    ):
        raise MediaProviderError("недопустимый адрес файла результата.")
    return url


def download_video(url, timeout, suffixes):
    check_media_url(url, suffixes)
    # Never pass provider credentials to a CDN or follow arbitrary redirects.
    try:
        with (
            httpx.Client(
                timeout=timeout,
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
    except (httpx.HTTPError, ValueError):
        raise MediaProviderError("не удалось скачать видео.") from None
