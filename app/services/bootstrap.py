from app.agent.controller import make_agent
from app.config.settings import Settings
from app.database.session import make_sessions
from app.services.branding import Branding
from app.services.budget import Budget
from app.services.frames import Frames
from app.services.jobs import Jobs
from app.services.production import Production
from app.services.project_media import ProjectMediaLibrary
from app.services.renders import Renders
from app.services.studio import Studio
from app.storage.local import LocalStorage


def make_studio(settings: Settings | None = None) -> Studio:
    settings = settings or Settings()
    studio = Studio(make_sessions(settings.database_url), make_agent(settings))
    storage = LocalStorage(settings.data_dir)
    studio.branding = Branding(studio.sessions, storage)
    studio.frames = Frames(studio, settings, storage)
    studio.budget = Budget(studio, settings)
    studio.production = Production(studio, settings, storage)
    studio.jobs = Jobs(studio, settings)
    studio.project_media = ProjectMediaLibrary(studio, storage)
    studio.renders = Renders(studio, settings, storage)
    if settings.agent_mode == "openai":
        studio.agent.budget = studio.budget
    return studio
