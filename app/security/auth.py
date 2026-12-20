from hmac import compare_digest

from app.config.settings import Settings


def telegram_allowed(settings: Settings, owner: int | None, chat_type: str) -> bool:
    return owner in settings.telegram_allowed_user_ids and chat_type == "private"


def api_owner(settings: Settings, token: str) -> int | None:
    for owner, secret in settings.api_user_tokens.items():
        if compare_digest(token.encode(), secret.get_secret_value().encode()):
            return owner
    return None
