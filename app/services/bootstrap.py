from app.agent.controller import make_agent
from app.config.settings import Settings
from app.database.session import make_sessions
from app.services.frames import Frames
from app.services.studio import Studio
from app.storage.local import LocalStorage


def make_studio(settings: Settings | None = None) -> Studio:
    settings = settings or Settings()
    studio = Studio(make_sessions(settings.database_url), make_agent(settings))
    studio.frames = Frames(studio, settings, LocalStorage(settings.data_dir))
    return studio
