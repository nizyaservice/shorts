from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from app.config.logging import configure_events, event
from app.config.settings import Settings
from app.models.media import AudioRequest, FrameRequest, VideoRequest, VoiceRequest
from app.models.render import RenderRequest
from app.models.schemas import Schema
from app.security.auth import api_owner
from app.services.bootstrap import make_studio
from app.services.library import Library
from app.storage.local import MAX_REFERENCE_BYTES, MAX_UPLOAD_BYTES
from app.workflow.engine import Conflict, NotFound, WorkflowError


class Title(Schema):
    title: str = Field(min_length=1, max_length=200)


class Text(Schema):
    text: str = Field(min_length=1, max_length=4000)


class NoteRequest(Schema):
    text: str | None = Field(default=None, min_length=1, max_length=400)
    revision_id: str | None = Field(default=None, min_length=32, max_length=32)


class ApprovalRequest(Schema):
    stage: str
    version: int = Field(gt=0)


class ConfirmJobs(Schema):
    job_ids: list[str] = Field(min_length=1, max_length=100)


class ReconcileRequest(Schema):
    checked_provider: bool


class RestoreRequest(Schema):
    version: int | None = Field(default=None, gt=0)


def create_app(settings: Settings | None = None, studio=None) -> FastAPI:
    settings = settings or Settings()
    studio = studio or make_studio(settings)
    configure_events()
    app = FastAPI(title="Nizya Studio", version="0.4.0")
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

    @app.post("/projects/{project_id}/notes", status_code=201)
    def propose_note(project_id: str, body: NoteRequest, user: int = Depends(owner)):
        return studio.memory.propose(user, project_id, body.text, body.revision_id)

    @app.get("/library/notes")
    def list_notes(user: int = Depends(owner)):
        return studio.memory.history(user)

    @app.post("/library/notes/{note_id}/confirm")
    def confirm_note(note_id: str, user: int = Depends(owner)):
        return studio.memory.confirm(user, note_id)

    @app.post("/library/notes/{note_id}/disable")
    def disable_note(note_id: str, user: int = Depends(owner)):
        return studio.memory.disable(user, note_id)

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

    @app.get("/projects/{project_id}/frames")
    def frames(project_id: str, scene: int | None = None, user: int = Depends(owner)):
        return studio.frames.status(user, project_id, scene)

    @app.post("/projects/{project_id}/scenes/{number}/frame-jobs", status_code=201)
    def prepare_frames(
        project_id: str, number: int, body: FrameRequest, user: int = Depends(owner)
    ):
        return studio.frames.prepare(user, project_id, number, body)

    @app.get("/projects/{project_id}/frame-jobs")
    def frame_jobs(project_id: str, user: int = Depends(owner)):
        return studio.frames.jobs(user, project_id)

    @app.get("/frame-jobs/{job_id}")
    def frame_job(job_id: str, user: int = Depends(owner)):
        return studio.frames.get_job(user, job_id)

    @app.post("/frame-jobs/{job_id}/run")
    def run_frame(job_id: str, user: int = Depends(owner)):
        return studio.frames.run(user, job_id)

    @app.post("/frame-jobs/{job_id}/reconcile")
    def reconcile_frame(
        job_id: str, body: ReconcileRequest, user: int = Depends(owner)
    ):
        if not body.checked_provider:
            raise WorkflowError("Подтвердите проверку запроса у провайдера.")
        return studio.frames.close_unknown(user, job_id)

    @app.get("/frames/{version_id}")
    def frame(version_id: str, user: int = Depends(owner)):
        return studio.frames.get_version(user, version_id)

    @app.get("/frames/{version_id}/file")
    def frame_file(version_id: str, preview: bool = False, user: int = Depends(owner)):
        content = studio.frames.file(user, version_id, preview=preview)
        return Response(content, media_type="image/jpeg" if preview else "image/png")

    @app.post("/frames/{version_id}/approve")
    def approve_frame(version_id: str, user: int = Depends(owner)):
        return studio.frames.approve(user, version_id)

    @app.post("/projects/{project_id}/scenes/{number}/frames/restore")
    def restore_frame(
        project_id: str,
        number: int,
        body: RestoreRequest,
        slot: Literal["start", "end"] = "start",
        user: int = Depends(owner),
    ):
        return studio.frames.restore(user, project_id, number, body.version, slot=slot)

    @app.get("/library")
    def get_library(user: int = Depends(owner)):
        return Library(studio.sessions, studio.frames.storage).get(user)

    @app.post("/library/brand/name", status_code=201)
    def brand_name(body: Title, user: int = Depends(owner)):
        return studio.branding.rename(user, body.title)

    @app.post("/library/brand/end-card", status_code=201)
    async def brand_card(
        request: Request, seconds: int = 2, user: int = Depends(owner)
    ):
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_REFERENCE_BYTES:
                raise HTTPException(413, "Заставка должна быть до 10 МБ.")
            data.extend(chunk)
        return await run_in_threadpool(
            studio.branding.upload, user, bytes(data), seconds
        )

    @app.post("/library/brand/end-card/remove", status_code=201)
    def remove_card(user: int = Depends(owner)):
        return studio.branding.remove(user)

    @app.get("/library/brand/{change_id}/image")
    def card_image(change_id: str, user: int = Depends(owner)):
        return Response(
            studio.branding.image(user, change_id),
            media_type="image/png",
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/library/brand/{change_id}/confirm")
    def confirm_brand(change_id: str, user: int = Depends(owner)):
        return studio.branding.confirm(user, change_id)

    @app.post("/library/characters/{character_id}/voice")
    def voice(character_id: str, body: VoiceRequest, user: int = Depends(owner)):
        return Library(studio.sessions, studio.frames.storage).set_voice(
            user, character_id, body
        )

    @app.get("/projects/{project_id}/production")
    def production(project_id: str, user: int = Depends(owner)):
        return studio.production.status(user, project_id)

    @app.post("/projects/{project_id}/audio-jobs", status_code=201)
    def audio_jobs(
        project_id: str,
        body: AudioRequest,
        scene: int | None = None,
        user: int = Depends(owner),
    ):
        return studio.production.prepare_audio(user, project_id, scene, body)

    @app.post("/projects/{project_id}/animatic-job", status_code=201)
    def animatic_job(project_id: str, user: int = Depends(owner)):
        return studio.production.prepare_animatic(user, project_id)

    @app.post("/projects/{project_id}/video-jobs", status_code=201)
    def video_jobs(
        project_id: str,
        body: VideoRequest,
        scene: int | None = None,
        user: int = Depends(owner),
    ):
        return studio.production.prepare_video(user, project_id, scene, body)

    @app.get("/projects/{project_id}/jobs")
    def jobs(project_id: str, user: int = Depends(owner)):
        return studio.jobs.list(user, project_id)

    @app.get("/jobs/{job_id}")
    def job(job_id: str, user: int = Depends(owner)):
        return studio.jobs.get(user, job_id)

    @app.post("/jobs/confirm")
    def confirm(body: ConfirmJobs, user: int = Depends(owner)):
        return studio.jobs.confirm(user, body.job_ids)

    @app.post("/jobs/{job_id}/confirm-batch")
    def confirm_batch(job_id: str, user: int = Depends(owner)):
        return studio.jobs.confirm_batch(user, job_id)

    @app.post("/jobs/{job_id}/cancel")
    def cancel(job_id: str, user: int = Depends(owner)):
        return studio.jobs.cancel(user, job_id)

    @app.post("/jobs/{job_id}/reconcile")
    def reconcile(job_id: str, body: ReconcileRequest, user: int = Depends(owner)):
        return studio.jobs.reconcile(user, job_id, body.checked_provider)

    @app.get("/media/{version_id}")
    def media(version_id: str, user: int = Depends(owner)):
        return studio.production.get_version(user, version_id)

    @app.get("/media/{version_id}/file")
    def media_file(version_id: str, user: int = Depends(owner)):
        content, mime_type = studio.production.file(user, version_id)
        return Response(content, media_type=mime_type)

    @app.post("/media/{version_id}/approve")
    def approve_media(version_id: str, user: int = Depends(owner)):
        return studio.production.approve(user, version_id)

    @app.get("/projects/{project_id}/costs")
    def costs(project_id: str, user: int = Depends(owner)):
        return studio.budget.costs(user, project_id)

    @app.get("/projects/{project_id}/image-costs")
    def image_costs(project_id: str, user: int = Depends(owner)):
        return studio.frames.costs(user, project_id)

    @app.get("/projects/{project_id}/montage-media")
    def montage_media(project_id: str, user: int = Depends(owner)):
        return studio.project_media.list(user, project_id)

    @app.post(
        "/projects/{project_id}/montage-media",
        status_code=201,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/octet-stream": {
                        "schema": {"type": "string", "format": "binary"}
                    }
                },
            }
        },
    )
    async def upload_montage_media(
        project_id: str,
        kind: Literal["music", "sfx", "logo"],
        name: str,
        request: Request,
        user: int = Depends(owner),
    ):
        await run_in_threadpool(studio.get_project_status, user, project_id)
        limit = MAX_REFERENCE_BYTES if kind == "logo" else MAX_UPLOAD_BYTES
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > limit:
                raise HTTPException(413, "Файл превышает лимит загрузки.")
            data.extend(chunk)
        return await run_in_threadpool(
            studio.project_media.upload, user, project_id, kind, name, bytes(data)
        )

    @app.post("/projects/{project_id}/renders", status_code=201)
    def prepare_render(
        project_id: str, body: RenderRequest | None = None, user: int = Depends(owner)
    ):
        return studio.renders.prepare(user, project_id, body)

    @app.get("/projects/{project_id}/renders")
    def list_renders(project_id: str, user: int = Depends(owner)):
        return studio.renders.list(user, project_id)

    @app.post("/projects/{project_id}/renders/restore")
    def restore_render(
        project_id: str, body: RestoreRequest, user: int = Depends(owner)
    ):
        return studio.renders.restore(user, project_id, body.version)

    @app.get("/renders/{render_id}")
    def get_render(render_id: str, user: int = Depends(owner)):
        return studio.renders.get(user, render_id)

    @app.post("/renders/{render_id}/approve")
    def approve_render(render_id: str, user: int = Depends(owner)):
        return studio.renders.approve(user, render_id)

    @app.get("/renders/{render_id}/files/{kind}")
    def render_file(render_id: str, kind: str, user: int = Depends(owner)):
        artifact = studio.renders.artifact(user, render_id, kind)
        return StreamingResponse(
            studio.renders.storage.iter_bytes(artifact["key"]),
            media_type=artifact["mime_type"],
            headers={
                "Content-Disposition": f'attachment; filename="{artifact["filename"]}"',
                "Content-Length": str(studio.renders.storage.size(artifact["key"])),
                "Cache-Control": "private, no-store",
            },
        )

    return app


app = create_app()
