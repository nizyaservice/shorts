from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    agent_mode: Literal["mock", "openai"] = "mock"
    database_url: str = "sqlite:///data/studio.db"
    data_dir: Path = Path("data")
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_allowed_user_ids: set[int] = Field(default_factory=set)
    api_user_tokens: dict[int, SecretStr] = Field(default_factory=dict)
    openai_api_key: SecretStr = SecretStr("")
    openai_model: str = ""
    openai_max_output_tokens: int = Field(default=6000, ge=500, le=20000)

    @model_validator(mode="after")
    def validate_provider(self):
        if self.agent_mode == "openai" and not (
            self.openai_api_key.get_secret_value() and self.openai_model.strip()
        ):
            raise ValueError("OpenAI mode requires OPENAI_API_KEY and OPENAI_MODEL")
        tokens = [token.get_secret_value() for token in self.api_user_tokens.values()]
        if any(len(token) < 32 for token in tokens) or len(set(tokens)) != len(tokens):
            raise ValueError("API tokens must be unique and at least 32 characters")
        return self
