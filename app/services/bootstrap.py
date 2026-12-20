from app.agent.controller import make_agent
from app.config.settings import Settings
from app.database.session import make_sessions
from app.services.studio import Studio


def make_studio(settings: Settings | None = None) -> Studio:
    settings = settings or Settings()
    return Studio(make_sessions(settings.database_url), make_agent(settings))
