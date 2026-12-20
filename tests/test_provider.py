from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openai import APITimeoutError

from app.config.settings import Settings
from app.models.schemas import Concept
from app.providers.openai import OpenAIProvider
from app.workflow.engine import WorkflowError


def test_openai_configured_model_and_no_automatic_retry(monkeypatch):
    sdk = Mock()
    factory = Mock(return_value=sdk)
    monkeypatch.setattr("app.providers.openai.OpenAI", factory)
    settings = Settings(
        _env_file=None,
        agent_mode="openai",
        openai_api_key="fake-test-key",
        openai_model="test-model",
        openai_max_output_tokens=1500,
    )
    provider = OpenAIProvider(settings)
    factory.assert_called_once_with(api_key="fake-test-key", max_retries=0, timeout=90)
    concept = Concept(
        title="Тест",
        hook="Хук",
        plot="Сюжет",
        duration_seconds=48,
        characters=["nizya"],
        brand_integration="Упоминание бренда",
    )
    sdk.responses.parse.return_value = SimpleNamespace(
        status="completed", output_parsed=concept
    )
    assert provider.concept("Тестовая идея", {}) == concept
    args = sdk.responses.parse.call_args.kwargs
    assert args["model"] == "test-model"
    assert args["text_format"] is Concept
    assert args["store"] is False
    assert args["max_output_tokens"] == 1500
    sdk.responses.parse.reset_mock()
    sdk.responses.parse.side_effect = APITimeoutError(request=Mock())
    with pytest.raises(WorkflowError, match="Автоматический повтор отключён"):
        provider.concept("Идея", {})
    assert sdk.responses.parse.call_count == 1
    sdk.responses.parse.side_effect = None
    sdk.responses.parse.return_value = SimpleNamespace(
        status="incomplete", output_parsed=None
    )
    with pytest.raises(WorkflowError):
        provider.concept("Идея", {})
