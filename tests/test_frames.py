from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO
from threading import Event

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import SecretStr
from sqlalchemy import select

from app.api.main import create_app
from app.models.db import (
    Asset,
    AssetApproval,
    AssetDependency,
    AssetVersion,
    GenerationJob,
)
from app.models.media import FrameChatResult, FrameRequest
from app.providers.images.base import ImageProviderError
from app.providers.images.mock import MockImageProvider
from app.services.bootstrap import make_studio
from app.services.library import Library
from app.storage.local import LocalStorage
from app.workflow.engine import Conflict, NotFound, WorkflowError


def approved_script(studio, script):
    pid, board = script
    studio.approve_stage(11, pid, "script", board.version)
    return pid, board


def generate(studio, pid, number, request=None):
    jobs = studio.frames.prepare(11, pid, number, request or FrameRequest())
    results = [studio.frames.run(11, job.id) for job in jobs]
    assert all(result.status == "succeeded" for result in results)
    return [result.version_id for result in results]


def test_variants_edit_restore_and_invalidation(studio, script):
    pid, _ = approved_script(studio, script)
    first, second = generate(studio, pid, 3, FrameRequest(variants=2))
    other = generate(studio, pid, 4)[0]
    studio.frames.approve(11, first)
    studio.frames.approve(11, other)
    original = studio.frames.file(11, first)
    assert Image.open(BytesIO(original)).size == (540, 960)
    third = generate(
        studio,
        pid,
        3,
        FrameRequest(base_version=1, instruction="Сделай удивлённое выражение"),
    )[0]
    edited = studio.frames.get_version(11, third)
    assert edited.parent_version_id == first
    assert edited.version == 3
    assert "Сделай удивлённое выражение" in edited.prompt
    assert studio.frames.get_version(11, first).approved
    studio.frames.approve(11, third)
    assert studio.frames.restore(11, pid, 3).id == first
    assert studio.frames.get_version(11, first).approved
    assert studio.frames.get_version(11, third).previously_approved
    assert studio.frames.file(11, first) == original
    studio.revise_scene(11, pid, 3, "Замени реплику Низи на «Привет!»")
    assert studio.frames.get_version(11, first).approved
    studio.approve_stage(11, pid, "script", 2)
    studio.revise_scene(11, pid, 3, "Камера ближе")
    assert not studio.frames.get_version(11, first).current
    assert not studio.frames.get_version(11, second).current
    assert studio.frames.get_version(11, other).approved
    studio.approve_stage(11, pid, "script", 3)
    with pytest.raises(Conflict):
        studio.frames.approve(11, first)
    new = generate(studio, pid, 3)[0]
    assert studio.frames.get_version(11, new).version == 4
    assert studio.frames.get_version(11, new).current
    assert studio.frames.file(11, first) == original
    with studio.sessions() as session:
        assert len(session.scalars(select(AssetApproval)).all()) == 4


def test_all_scenes_approved_and_revision_return(studio, script):
    pid, board = approved_script(studio, script)
    for number in range(1, len(board.scenes) + 1):
        version_id = generate(studio, pid, number)[0]
        studio.frames.approve(11, version_id)
    assert studio.get_project_status(11, pid).stage == "keyframes_approved"
    assert all(
        scene.approved_version == 1 for scene in studio.frames.status(11, pid).scenes
    )
    studio.revise_scene(11, pid, 1, "Замени реплику Низи на «Привет!»")
    studio.approve_stage(11, pid, "script", 2)
    assert studio.get_project_status(11, pid).stage == "keyframes_approved"


def test_job_restart_pause_and_stale_result(studio, settings, script):
    pid, _ = approved_script(studio, script)
    request = studio.frames.prepare(11, pid, 1, FrameRequest())[0]
    restarted = make_studio(settings)
    try:
        assert restarted.frames.get_job(11, request.id).status == "queued"
        studio.pause(11, pid, True)
        with pytest.raises(WorkflowError):
            restarted.frames.run(11, request.id)
        studio.pause(11, pid, False)

        class RevisingProvider(MockImageProvider):
            def generate(self, *args):
                studio.revise_scene(11, pid, 1, "Камера ближе")
                return super().generate(*args)

        restarted.frames.provider_factory = lambda _: RevisingProvider()
        result = restarted.frames.run(11, request.id)
        assert result.status == "succeeded"
        assert not restarted.frames.get_version(11, result.version_id).current
        assert restarted.frames.run(11, request.id).version_id == result.version_id
    finally:
        restarted.sessions.kw["bind"].dispose()


def test_frame_auth_and_api(studio, settings, script):
    pid, _ = approved_script(studio, script)
    owner = {"Authorization": "Bearer " + "a" * 32}
    other = {"Authorization": "Bearer " + "b" * 32}
    with TestClient(create_app(settings, studio)) as client:
        path = f"/projects/{pid}/scenes/2/frame-jobs"
        assert client.post(path, headers=other, json={}).status_code == 404
        response = client.post(path, headers=owner, json={"variants": 2})
        assert response.status_code == 201
        job = response.json()[0]["id"]
        assert client.post(f"/frame-jobs/{job}/run", headers=other).status_code == 404
        result = client.post(f"/frame-jobs/{job}/run", headers=owner).json()
        frame = result["version_id"]
        assert client.get(f"/frames/{frame}/file", headers=other).status_code == 404
        assert client.get(f"/frames/{frame}/file").status_code == 401
        assert (
            client.get(f"/frames/{frame}/file", headers=owner).headers["content-type"]
            == "image/png"
        )
        assert (
            client.get(f"/frames/{frame}/file?preview=true", headers=owner).headers[
                "content-type"
            ]
            == "image/jpeg"
        )
        assert client.post(f"/frames/{frame}/approve", headers=other).status_code == 404
        assert client.post(f"/frames/{frame}/approve", headers=owner).json()["approved"]
        assert (
            client.get(f"/projects/{pid}/frames?scene=2", headers=owner).json()[
                "scenes"
            ][0]["approved_version"]
            == 1
        )


def test_chat_frame_intent_does_not_change_storyboard(studio, script):
    pid, board = approved_script(studio, script)
    result = studio.chat(11, pid, "Сгенерируй ключевой кадр третьей сцены")
    assert isinstance(result, FrameChatResult)
    job = studio.frames.run(11, result.jobs[0].id)
    approved = studio.chat(11, pid, "Утверди кадр третьей сцены версия 1")
    assert approved.frame.id == job.version_id
    edited = studio.chat(
        11, pid, "Переделай ключевой кадр третьей сцены, сделай фон темнее"
    )
    assert edited.jobs[0].operation == "edit"
    assert studio.get_storyboard(11, pid).scenes == board.scenes


def paid_settings(settings):
    return settings.model_copy(
        update={
            "openai_api_key": SecretStr("fake"),
            "openai_image_model": "test-image-model",
            "openai_image_estimate_cents": 10,
            "image_project_budget_cents": 20,
            "image_monthly_budget_cents": 20,
        }
    )


def upload_refs(studio, settings):
    library = Library(studio.sessions, LocalStorage(settings.data_dir))
    content = BytesIO()
    Image.new("RGB", (40, 60), "yellow").save(content, "PNG")
    for character in ("nizya", "mozhna"):
        library.approve_reference(
            11, library.upload_reference(11, character, content.getvalue())
        )


def test_paid_budget_confirmation_and_unknown(studio, settings, script):
    pid, _ = approved_script(studio, script)
    studio.frames.settings = paid_settings(settings)
    request = FrameRequest(provider="openai")
    with pytest.raises(WorkflowError, match="референс"):
        studio.frames.prepare(11, pid, 1, request)
    upload_refs(studio, settings)
    quote = studio.frames.prepare(
        11, pid, 1, FrameRequest(provider="openai", variants=2)
    )
    assert studio.frames.costs(11, pid).project_reserved_cents == 0
    assert all(job.estimate_cents == 10 for job in quote)
    calls = []

    class UnknownProvider:
        def generate(self, model, prompt, inputs, parameters, request_id):
            calls.append(request_id)
            assert len(inputs) == 2
            assert "канонический референс" in prompt
            raise ImageProviderError("Timeout", request_id="external-id")

    studio.frames.provider_factory = lambda _: UnknownProvider()
    first = studio.frames.run(11, quote[0].id)
    assert first.status == "unknown" and first.external_request_id == "external-id"
    with pytest.raises(Conflict):
        studio.frames.run(11, quote[0].id)
    with pytest.raises(Conflict):
        studio.frames.run(11, quote[1].id)
    studio.frames.close_unknown(11, quote[0].id)
    studio.frames.run(11, quote[1].id)
    assert len(calls) == 2
    assert studio.frames.costs(11, pid).project_reserved_cents == 20
    with pytest.raises(WorkflowError, match="бюджет"):
        studio.frames.prepare(11, pid, 2, request)


def test_concurrent_claim_runs_only_once(studio, script):
    pid, _ = approved_script(studio, script)
    job = studio.frames.prepare(11, pid, 1, FrameRequest())[0]
    entered, finish = Event(), Event()

    class BlockingProvider(MockImageProvider):
        def generate(self, *args):
            entered.set()
            assert finish.wait(5)
            return super().generate(*args)

    studio.frames.provider_factory = lambda _: BlockingProvider()
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(studio.frames.run, 11, job.id)
        try:
            assert entered.wait(5)
            with pytest.raises(Conflict):
                studio.frames.run(11, job.id)
        finally:
            finish.set()
        result = pending.result(timeout=5)
    assert result.status == "succeeded" and result.attempts == 1


def test_expired_running_job_is_not_replayed(studio, script):
    pid, _ = approved_script(studio, script)
    job = studio.frames.prepare(11, pid, 1, FrameRequest())[0]
    with studio.sessions.begin() as session:
        row = session.get(GenerationJob, job.id)
        row.status = "running"
        row.started_at = datetime.now(UTC) - timedelta(minutes=20)
        row.attempts = 1
    with pytest.raises(Conflict):
        studio.frames.run(11, job.id)
    with pytest.raises(NotFound):
        studio.frames.close_unknown(22, job.id)
    assert studio.frames.close_unknown(11, job.id).status == "abandoned"


def test_approval_invalidates_version_dependencies(studio, script):
    pid, _ = approved_script(studio, script)
    first, second = generate(studio, pid, 1, FrameRequest(variants=2))
    studio.frames.approve(11, first)
    with studio.sessions.begin() as session:
        source = session.get(AssetVersion, first)
        frame_asset = session.get(Asset, source.asset_id)
        video = Asset(
            project_id=pid,
            scene_id=frame_asset.scene_id,
            kind="video",
            approved_version=1,
        )
        audio = Asset(
            project_id=pid,
            scene_id=frame_asset.scene_id,
            kind="audio",
            approved_version=1,
        )
        session.add_all([video, audio])
        session.flush()
        video_version = AssetVersion(
            asset_id=video.id,
            version=1,
            epoch=1,
            source_scene_version_id=source.source_scene_version_id,
            storage_key="fake-video.mp4",
            mime_type="video/mp4",
        )
        session.add(video_version)
        session.flush()
        session.add(
            AssetDependency(
                upstream_version_id=first, downstream_version_id=video_version.id
            )
        )
        video_id, audio_id = video.id, audio.id
    studio.frames.approve(11, second)
    with studio.sessions() as session:
        assert session.get(Asset, video_id).approved_version is None
        assert session.get(Asset, audio_id).approved_version == 1


def test_telegram_preview_and_exact_approval_button(studio, script):
    import asyncio
    from unittest.mock import AsyncMock

    from app.bot.main import send_frame, send_jobs

    pid, _ = approved_script(studio, script)
    job = studio.frames.prepare(11, pid, 5, FrameRequest())[0]
    message = AsyncMock()
    asyncio.run(send_jobs(message, [job]))
    keyboard = message.answer.call_args.kwargs["reply_markup"]
    assert keyboard.inline_keyboard[0][0].callback_data == f"frun:{job.id}"
    result = studio.frames.run(11, job.id)
    version = studio.frames.get_version(11, result.version_id)
    asyncio.run(send_frame(message, studio.frames, 11, version))
    photo = message.answer_photo.call_args.args[0]
    keyboard = message.answer_photo.call_args.kwargs["reply_markup"]
    assert Image.open(BytesIO(photo.data)).format == "JPEG"
    assert keyboard.inline_keyboard[0][0].callback_data == f"fapprove:{version.id}"
    assert all(
        len(item.callback_data.encode()) <= 64
        for row in keyboard.inline_keyboard
        for item in row
    )
    studio.frames.approve(11, version.id)
    version = studio.frames.get_version(11, version.id)
    asyncio.run(send_frame(message, studio.frames, 11, version))
    assert all(
        not item.callback_data.startswith("fapprove:")
        for row in message.answer_photo.call_args.kwargs["reply_markup"].inline_keyboard
        for item in row
    )
