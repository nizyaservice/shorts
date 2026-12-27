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

    image_provider: Literal["mock", "openai", "gemini"] = "mock"
    openai_image_model: str = ""
    openai_image_size: str = "1024x1536"
    openai_image_quality: Literal["low", "medium", "high", "auto"] = "medium"
    openai_image_estimate_cents: int = Field(default=0, ge=0)
    gemini_api_key: SecretStr = SecretStr("")
    gemini_image_model: str = ""
    gemini_image_size: Literal["1K", "2K", "4K"] = "1K"
    gemini_image_estimate_cents: int = Field(default=0, ge=0)
    image_project_budget_cents: int = Field(default=0, ge=0)
    image_monthly_budget_cents: int = Field(default=0, ge=0)
    image_max_references: int = Field(default=6, ge=1, le=12)
    image_timeout_seconds: int = Field(default=240, ge=10, le=600)

    audio_provider: Literal["mock", "elevenlabs"] = "mock"
    elevenlabs_api_key: SecretStr = SecretStr("")
    elevenlabs_model: str = ""
    elevenlabs_estimate_cents_per_1000_chars: int = Field(default=0, ge=0)
    # "kling" is accepted in old environments only to let operators drain the queue.
    video_provider: Literal["mock", "fal", "kling"] = "mock"
    fal_key: SecretStr = SecretStr("")
    fal_video_model: str = "fal-ai/kling-video/v3/pro/image-to-video"
    fal_video_estimate_cents_per_second: int = Field(default=0, ge=0)
    fal_video_audio_estimate_cents_per_second: int = Field(default=0, ge=0)
    fal_video_generate_audio: bool = False
    fal_video_cfg_scale: float = Field(default=0.5, ge=0, le=1)
    fal_video_negative_prompt: str = Field(
        default="blur, distort, and low quality", max_length=2500
    )
    # Read-only compatibility for tasks submitted before migration to fal.
    kling_api_key: SecretStr = SecretStr("")
    project_budget_cents: int | None = Field(default=None, ge=0)
    monthly_budget_cents: int | None = Field(default=None, ge=0)
    openai_text_estimate_cents: int = Field(default=0, ge=0)
    worker_concurrency: int = Field(default=2, ge=1, le=4)
    worker_poll_seconds: int = Field(default=10, ge=1, le=120)
    worker_max_poll_attempts: int = Field(default=180, ge=1, le=1000)
    worker_max_mock_attempts: int = Field(default=2, ge=1, le=3)
    media_timeout_seconds: int = Field(default=240, ge=10, le=600)

    final_render_crf: int = Field(default=19, ge=16, le=30)
    final_render_maxrate_kbps: int = Field(default=5000, ge=1000, le=15000)
    final_render_threads: int = Field(default=2, ge=1, le=4)
    final_render_timeout_seconds: int = Field(default=600, ge=30, le=1800)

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
