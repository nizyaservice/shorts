from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field

from app.config.logging import configure_events, event
from app.config.settings import Settings
from app.models.schemas import Schema
from app.security.auth import api_owner
from app.services.bootstrap import make_studio
from app.workflow.engine import Conflict, NotFound, WorkflowError


class Title(Schema):
    title: str = Field(min_length=1, max_length=200)


class Text(Schema):
    text: str = Field(min_length=1, max_length=4000)


class ApprovalRequest(Schema):
    stage: str
    version: int = Field(gt=0)


class RestoreRequest(Schema):
    version: int | None = Field(default=None, gt=0)


def create_app(settings: Settings | None = None, studio=None) -> FastAPI:
    settings = settings or Settings()
    studio = studio or make_studio(settings)
    configure_events()
    app = FastAPI(title="Nizya Studio", version="0.1.0")
    bearer = HTTPBearer(auto_error=False)

    def owner(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> int:
        user = api_owner(settings, credentials.credentials) if credentials else None
        if user is None:
            raise HTTPException(
                401, "Требуется авторизация", headers={"WWW-Authenticate": "Bearer"}
            )
        return user

    @app.middleware("http")
    async def audit(request: Request, call_next):
        response = await call_next(request)
        event("api_request", method=request.method, status=response.status_code)
        return response

    @app.exception_handler(WorkflowError)
    async def workflow_error(request: Request, exc: WorkflowError):
        status = (
            404
            if isinstance(exc, NotFound)
            else 409
            if isinstance(exc, Conflict)
            else 422
        )
        return JSONResponse(status_code=status, content={"detail": str(exc)})

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/projects", status_code=201)
    def create(body: Title, user: int = Depends(owner)):
        return studio.create_project(user, body.title)

    @app.get("/projects")
    def projects(user: int = Depends(owner)):
        return studio.list_projects(user)

    @app.get("/projects/{project_id}")
    def status(project_id: str, user: int = Depends(owner)):
        return studio.get_project_status(user, project_id)

    @app.post("/projects/{project_id}/select")
    def select_project(project_id: str, user: int = Depends(owner)):
        return studio.select_project(user, project_id)

    @app.post("/projects/{project_id}/chat")
    def chat(project_id: str, body: Text, user: int = Depends(owner)):
        return studio.chat(user, project_id, body.text)

    @app.post("/projects/{project_id}/idea")
    def idea(project_id: str, body: Text, user: int = Depends(owner)):
        return studio.submit_idea(user, project_id, body.text)

    @app.get("/projects/{project_id}/concept")
    def concept(project_id: str, user: int = Depends(owner)):
        return studio.get_concept(user, project_id)

    @app.post("/projects/{project_id}/approve")
    def approve(project_id: str, body: ApprovalRequest, user: int = Depends(owner)):
        return studio.approve_stage(user, project_id, body.stage, body.version)

    @app.post("/projects/{project_id}/storyboard")
    def generate(project_id: str, user: int = Depends(owner)):
        return studio.generate_storyboard(user, project_id)

    @app.get("/projects/{project_id}/storyboard")
    def storyboard(
        project_id: str, version: int | None = None, user: int = Depends(owner)
    ):
        return studio.get_storyboard(user, project_id, version)

    @app.post("/projects/{project_id}/scenes/{number}/revise")
    def revise(project_id: str, number: int, body: Text, user: int = Depends(owner)):
        return studio.revise_scene(user, project_id, number, body.text)

    @app.post("/projects/{project_id}/scenes/{number}/restore")
    def restore(
        project_id: str, number: int, body: RestoreRequest, user: int = Depends(owner)
    ):
        return studio.restore_scene(user, project_id, number, body.version)

    @app.get("/projects/{project_id}/history")
    def history(project_id: str, user: int = Depends(owner)):
        return studio.history(user, project_id)

    @app.post("/projects/{project_id}/stop")
    def stop(project_id: str, user: int = Depends(owner)):
        return studio.pause(user, project_id, True)

    @app.post("/projects/{project_id}/resume")
    def resume(project_id: str, user: int = Depends(owner)):
        return studio.pause(user, project_id, False)

    return app


app = create_app()
