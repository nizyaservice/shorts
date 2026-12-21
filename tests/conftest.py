from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from app.config.settings import Settings
from app.services.bootstrap import make_studio


@pytest.fixture
def settings(tmp_path):
    url = f"sqlite:///{tmp_path / 'studio.db'}"
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["database_url"] = url
    command.upgrade(config, "head")
    return Settings(
        _env_file=None,
        agent_mode="mock",
        image_provider="mock",
        audio_provider="mock",
        video_provider="mock",
        database_url=url,
        data_dir=tmp_path,
        api_user_tokens={11: "a" * 32, 22: "b" * 32},
        telegram_allowed_user_ids={11},
    )


@pytest.fixture
def studio(settings):
    result = make_studio(settings)
    yield result
    result.sessions.kw["bind"].dispose()


@pytest.fixture
def script(studio):
    project = studio.create_project(11, "Тест")
    studio.submit_idea(11, project.id, "Низя и Можна встречаются в необычной ситуации")
    studio.approve_stage(11, project.id, "concept", 1)
    return project.id, studio.generate_storyboard(11, project.id).storyboard
