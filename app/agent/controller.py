from app.config.settings import Settings
from app.providers.creative import CreativeProvider
from app.providers.mock import MockProvider


def make_agent(settings: Settings) -> CreativeProvider:
    if settings.agent_mode == "openai":
        from app.providers.openai import OpenAIProvider

        return OpenAIProvider(settings)
    return MockProvider()
