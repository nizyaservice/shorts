from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO
from threading import Event

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import SecretStr

from app.api.main import create_app
from app.models.db import GenerationJob
from app.models.media import AudioRequest, FrameRequest, VideoRequest, VoiceRequest
from app.models.schemas import Line, Script
from app.providers.media.base import MediaProviderError, VideoTask
from app.providers.media.mock import MockAudioProvider
from app.providers.mock import MockProvider
from app.rendering.ffmpeg import mock_clip, probe
from app.services.bootstrap import make_studio
from app.services.budget import reserve_job
from app.services.library import Library
from app.workflow.engine import Conflict, WorkflowError


class ShortProvider(MockProvider):
    def concept(self, idea, context):
        return (
            super().concept(idea, context).model_copy(update={"duration_seconds": 15})
        )

    def script(self, concept, context):
        sample = super().script(concept, context)
        scenes = sample.scenes[:3]
        for scene in scenes:
            scene.duration_seconds = 5
        scenes[0].dialogues = [
            Line(character_id="nizya", text="Привет!", delivery="нейтрально"),
            Line(character_id="mozhna", text="Привет!", delivery="нейтрально"),
        ]
        return Script(scenes=scenes)


def run_jobs(studio, jobs):
    if not jobs:
        return []
    studio.jobs.confirm(11, [job.id for job in jobs])
    results = [studio.jobs.execute(11, job.id) for job in jobs]
    assert all(result.status == "succeeded" for result in results), results
    return results


@pytest.fixture
def production_project(studio):
    studio.agent = ShortProvider()
    pid = studio.create_project(11, "Media test").id
    studio.submit_idea(11, pid, "Низя и Можна встречаются")
    studio.approve_stage(11, pid, "concept", 1)
    board = studio.generate_storyboard(11, pid).storyboard
    studio.approve_stage(11, pid, "script", 1)
    jobs = [
        studio.frames.prepare(11, pid, scene.number, FrameRequest())[0]
        for scene in board.scenes
    ]
    for result in run_jobs(studio, jobs):
        studio.frames.approve(11, result.version_id)
    assert studio.get_project_status(11, pid).stage == "keyframes_approved"
    return pid


def make_animatic(studio, pid):
    audio = run_jobs(studio, studio.production.prepare_audio(11, pid))
    for result in audio:
        studio.production.approve(11, result.version_id)
    draft = run_jobs(studio, [studio.production.prepare_animatic(11, pid)])[0]
    studio.production.approve(11, draft.version_id)
    return audio, draft


def test_full_production_and_precise_invalidation(studio, production_project):
    pid = production_project
    end = run_jobs(studio, studio.frames.prepare(11, pid, 2, FrameRequest(slot="end")))[
        0
    ]
    studio.frames.approve(11, end.version_id)
    assert studio.frames.status(11, pid, 2).scenes[0].end_approved_version == 1
    audio, draft = make_animatic(studio, pid)
    first = studio.production.get_version(11, audio[0].version_id)
    assert first.details["alignment"]["characters"] == list("Привет!")
    content, mime = studio.production.file(11, first.id)
    assert (
        mime == "audio/wav" and probe(content, "wav", "audio")["duration_seconds"] > 0
    )
    draft_view = studio.production.get_version(11, draft.version_id)
    assert draft_view.details["timeline"]["duration_seconds"] == 15
    video, mime = studio.production.file(11, draft.version_id)
    assert (
        mime == "video/mp4" and probe(video, "mp4", "video")["duration_seconds"] >= 14.9
    )
    video_jobs = [
        *studio.production.prepare_video(11, pid, 1),
        *studio.production.prepare_video(11, pid, 2, VideoRequest(use_end_frame=True)),
        *studio.production.prepare_video(11, pid, 3),
    ]
    clips = run_jobs(studio, video_jobs)
    for clip in clips:
        studio.production.approve(11, clip.version_id)
    assert studio.get_project_status(11, pid).stage == "video_approved"
    studio.revise_scene(11, pid, 1, "Замени реплику Низи на «Добрый день»")
    assert not studio.production.get_version(11, audio[0].version_id).current
    assert studio.production.get_version(11, audio[1].version_id).approved
    assert not studio.production.get_version(11, draft.version_id).current
    assert studio.production.get_version(11, clips[0].version_id).approved
    studio.approve_stage(11, pid, "script", 2)
    new_audio = run_jobs(studio, studio.production.prepare_audio(11, pid))[0]
    studio.production.approve(11, new_audio.version_id)
    new_draft = run_jobs(studio, [studio.production.prepare_animatic(11, pid)])[0]
    studio.production.approve(11, new_draft.version_id)
    assert studio.get_project_status(11, pid).stage == "video_approved"
    studio.revise_scene(11, pid, 2, "Камера ближе")
    assert not studio.production.get_version(11, clips[1].version_id).current
    assert studio.production.get_version(11, clips[2].version_id).approved
    assert studio.production.get_version(11, audio[1].version_id).approved


def test_queue_restart_pause_cancel_and_auth(studio, settings, production_project):
    pid = production_project
    job = studio.production.prepare_audio(11, pid, 1, AudioRequest(line=1))[0]
    with pytest.raises(WorkflowError):
        studio.jobs.confirm(22, [job.id])
    studio.jobs.confirm(11, [job.id], notify=True)
    restarted = make_studio(settings)
    try:
        assert restarted.jobs.get(11, job.id).status == "ready"
        studio.pause(11, pid, True)
        assert all(identifier != job.id for identifier, _ in restarted.jobs.due())
        studio.pause(11, pid, False)
        result = restarted.jobs.execute(11, job.id)
        assert result.status == "succeeded" and result.attempts == 1
        assert restarted.jobs.confirm(11, [job.id])[0].status == "succeeded"
        queued = restarted.production.prepare_audio(11, pid, 1, AudioRequest(line=2))[0]
        restarted.jobs.confirm(11, [queued.id])
        assert restarted.jobs.cancel(11, queued.id).status == "cancelled"
        assert restarted.jobs.execute(11, queued.id).status == "cancelled"
    finally:
        restarted.sessions.kw["bind"].dispose()


def test_concurrent_audio_claim(studio, production_project):
    pid = production_project
    job = studio.production.prepare_audio(11, pid, 1, AudioRequest(line=1))[0]
    studio.jobs.confirm(11, [job.id])
    entered, finish = Event(), Event()
    calls = []

    class BlockingAudio(MockAudioProvider):
        def generate(self, *args):
            calls.append(1)
            entered.set()
            assert finish.wait(5)
            return super().generate(*args)

    studio.production.audio_factory = lambda _: BlockingAudio()
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(studio.jobs.execute, 11, job.id)
        try:
            assert entered.wait(5)
            assert studio.jobs.execute(11, job.id).status == "running"
        finally:
            finish.set()
        assert future.result(timeout=10).status == "succeeded"
    assert len(calls) == 1


def test_paid_audio_reservation_cancel_and_unknown(
    studio, settings, production_project
):
    pid = production_project
    library = Library(studio.sessions, studio.frames.storage)
    request = VoiceRequest(voice_id="voice-nizya")
    with pytest.raises(WorkflowError):
        library.set_voice(11, "nizya", request)
    library.set_voice(11, "nizya", request.model_copy(update={"confirmed": True}))
    library.set_voice(
        11, "mozhna", VoiceRequest(voice_id="voice-mozhna", confirmed=True)
    )
    settings = settings.model_copy(
        update={
            "elevenlabs_api_key": SecretStr("fake"),
            "elevenlabs_model": "test-model",
            "elevenlabs_estimate_cents_per_1000_chars": 1000,
            "project_budget_cents": 14,
            "monthly_budget_cents": 14,
        }
    )
    studio.production.settings = studio.jobs.settings = studio.budget.settings = (
        settings
    )
    jobs = studio.production.prepare_audio(
        11, pid, 1, AudioRequest(provider="elevenlabs")
    )
    assert len(jobs) == 2
    studio.jobs.confirm(11, [job.id for job in jobs])
    assert studio.budget.costs(11, pid).project_cents == 14
    studio.jobs.cancel(11, jobs[1].id)
    assert studio.budget.costs(11, pid).project_cents == 7
    calls = []

    class UnknownAudio:
        def generate(self, *args):
            calls.append(args)
            raise MediaProviderError("Timeout", request_id="req-test")

    studio.production.audio_factory = lambda _: UnknownAudio()
    result = studio.jobs.execute(11, jobs[0].id)
    assert result.status == "unknown" and result.external_request_id == "req-test"
    assert studio.jobs.execute(11, jobs[0].id).status == "unknown"
    with pytest.raises(Conflict):
        studio.jobs.confirm(11, [jobs[0].id])
    next_job = studio.production.prepare_audio(
        11, pid, 1, AudioRequest(provider="elevenlabs", line=1)
    )[0]
    with pytest.raises(Conflict):
        studio.jobs.confirm(11, [next_job.id])
    assert len(calls) == 1
    studio.jobs.reconcile(11, jobs[0].id, checked_provider=True)
    studio.jobs.confirm(11, [next_job.id])
    assert studio.budget.costs(11, pid).project_cents == 14


def test_legacy_kling_reconciles_existing_task(studio, settings, production_project):
    pid = production_project
    make_animatic(studio, pid)
    settings = settings.model_copy(
        update={
            "kling_api_key": SecretStr("fake"),
            "project_budget_cents": 20,
            "monthly_budget_cents": 20,
            "worker_poll_seconds": 1,
        }
    )
    studio.production.settings = studio.jobs.settings = studio.budget.settings = (
        settings
    )
    job = studio.production.prepare_video(11, pid, 1)[0]
    with studio.sessions.begin() as session:
        row = session.get(GenerationJob, job.id)
        row.provider = "kling"
        row.model = "kling-2.6"
        row.estimate_cents = 10
        reserve_job(session, settings, row, "video")
        row.status = "running"
        row.started_at = datetime.now(UTC) - timedelta(minutes=30)
        row.attempts = 1
    studio.jobs.recover()
    assert studio.jobs.get(11, job.id).status == "polling"
    restarted = make_studio(settings)
    try:
        image = BytesIO()
        Image.new("RGB", (360, 640), "yellow").save(image, "PNG")
        clip = mock_clip(image.getvalue(), 5)

        class PollOnly:
            def submit(self, *args):
                pytest.fail("Paid POST repeated")

            def poll(self, external_id, local_id):
                assert external_id is None and local_id == job.id
                return VideoTask(
                    "external-kling",
                    "succeeded",
                    "https://p1.a.kwimgs.com/clip.mp4",
                    9,
                    {"billing": []},
                )

            def download(self, url):
                return clip

        restarted.production.video_factory = lambda _: PollOnly()
        result = restarted.jobs.execute(11, job.id)
        assert (
            result.status == "succeeded"
            and result.attempts == 1
            and result.external_request_id == "external-kling"
        )
        assert result.actual_cents == 9
    finally:
        restarted.sessions.kw["bind"].dispose()


def test_expired_paid_submission_is_never_replayed(studio, production_project):
    pid = production_project
    job = studio.production.prepare_audio(11, pid, 1, AudioRequest(line=1))[0]
    with studio.sessions.begin() as session:
        row = session.get(GenerationJob, job.id)
        row.provider = "elevenlabs"
        row.status = "running"
        row.attempts = 1
        row.started_at = datetime.now(UTC) - timedelta(minutes=20)
    studio.jobs.recover()
    assert studio.jobs.get(11, job.id).status == "unknown"
    assert studio.jobs.execute(11, job.id).status == "unknown"


def test_production_api_and_job_access(studio, settings, production_project):
    pid = production_project
    auth = {"Authorization": "Bearer " + "a" * 32}
    other = {"Authorization": "Bearer " + "b" * 32}
    with TestClient(create_app(settings, studio)) as client:
        path = f"/projects/{pid}/audio-jobs?scene=1"
        assert client.post(path, headers=other, json={}).status_code == 404
        job = client.post(path, headers=auth, json={"line": 1}).json()[0]
        assert (
            client.post(
                "/jobs/confirm", headers=other, json={"job_ids": [job["id"]]}
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/jobs/confirm", headers=auth, json={"job_ids": [job["id"]]}
            ).json()[0]["status"]
            == "ready"
        )
        result = studio.jobs.execute(11, job["id"])
        assert (
            client.get(f"/media/{result.version_id}/file", headers=other).status_code
            == 404
        )
        assert (
            client.get(f"/media/{result.version_id}/file", headers=auth).headers[
                "content-type"
            ]
            == "audio/wav"
        )
        assert client.post(f"/media/{result.version_id}/approve", headers=auth).json()[
            "approved"
        ]


def test_confirm_batch_and_notification(studio, settings, production_project):
    import asyncio
    from unittest.mock import AsyncMock

    from app.workers.main import notify

    pid = production_project
    jobs = studio.production.prepare_audio(11, pid, 1)
    assert len(jobs) == 2 and jobs[0].batch_id == jobs[1].batch_id
    confirmed = studio.jobs.confirm_batch(11, jobs[0].id, notify=True)
    assert len(confirmed) == 2 and all(job.status == "ready" for job in confirmed)
    result = studio.jobs.execute(11, jobs[0].id)
    bot = AsyncMock()
    asyncio.run(notify(studio, settings, bot))
    bot.send_message.assert_awaited_once()
    assert bot.send_message.call_args.args[0] == 11
    assert (
        bot.send_message.call_args.kwargs["reply_markup"]
        .inline_keyboard[0][0]
        .callback_data
        == f"mshow:{result.version_id}"
    )
    asyncio.run(notify(studio, settings, bot))
    bot.send_message.assert_awaited_once()


def test_paid_budget_rechecked_after_confirmation(studio, settings, production_project):
    pid = production_project
    Library(studio.sessions, studio.frames.storage).set_voice(
        11, "nizya", VoiceRequest(voice_id="voice", confirmed=True)
    )
    settings = settings.model_copy(
        update={
            "elevenlabs_api_key": SecretStr("fake"),
            "elevenlabs_model": "test-model",
            "elevenlabs_estimate_cents_per_1000_chars": 1000,
            "project_budget_cents": 10,
            "monthly_budget_cents": 10,
        }
    )
    studio.production.settings = studio.jobs.settings = studio.budget.settings = (
        settings
    )
    quote = studio.production.prepare_audio(
        11, pid, 1, AudioRequest(provider="elevenlabs", line=1)
    )[0]
    studio.jobs.confirm(11, [quote.id])
    studio.production.settings = studio.jobs.settings = studio.budget.settings = (
        settings.model_copy(update={"project_budget_cents": 0})
    )
    studio.production.audio_factory = lambda _: pytest.fail(
        "Paid call exceeded updated budget"
    )
    result = studio.jobs.execute(11, quote.id)
    assert result.status == "failed" and result.attempts == 0
    assert studio.budget.costs(11, pid).project_cents == 0


def test_queued_reservation_moves_to_launch_month(studio, settings, production_project):
    from sqlalchemy import select

    from app.models.db import CostRecord

    pid = production_project
    Library(studio.sessions, studio.frames.storage).set_voice(
        11, "nizya", VoiceRequest(voice_id="voice", confirmed=True)
    )
    settings = settings.model_copy(
        update={
            "elevenlabs_api_key": SecretStr("fake"),
            "elevenlabs_model": "test-model",
            "elevenlabs_estimate_cents_per_1000_chars": 1000,
            "project_budget_cents": 50,
            "monthly_budget_cents": 50,
        }
    )
    studio.production.settings = studio.jobs.settings = studio.budget.settings = (
        settings
    )
    quote = studio.production.prepare_audio(
        11, pid, 1, AudioRequest(provider="elevenlabs", line=1)
    )[0]
    studio.jobs.confirm(11, [quote.id])
    with studio.sessions.begin() as session:
        record = session.scalar(select(CostRecord).where(CostRecord.job_id == quote.id))
        record.created_at = datetime.now(UTC).replace(day=1) - timedelta(days=1)
    settings = settings.model_copy(update={"monthly_budget_cents": 0})
    studio.production.settings = studio.jobs.settings = studio.budget.settings = (
        settings
    )
    studio.production.audio_factory = lambda _: pytest.fail(
        "Запрос превысил лимит нового месяца"
    )
    assert studio.jobs.execute(11, quote.id).status == "failed"


def test_fal_paid_video_queue_recovery_and_budgets(
    studio, settings, production_project
):
    pid = production_project
    make_animatic(studio, pid)
    settings = settings.model_copy(
        update={
            "video_provider": "fal",
            "fal_key": SecretStr("fake:fal-test-key"),
            "fal_video_estimate_cents_per_second": 10,
            "project_budget_cents": 65,
            "monthly_budget_cents": 65,
            "worker_poll_seconds": 1,
        }
    )
    studio.production.settings = studio.jobs.settings = studio.budget.settings = (
        settings
    )
    with pytest.raises(WorkflowError):
        studio.production.prepare_video(11, pid)
    with pytest.raises(WorkflowError):
        studio.production.prepare_video(11, pid, 1, VideoRequest(generate_audio=True))
    with pytest.raises(WorkflowError):
        studio.production.prepare_video(11, pid, 1, VideoRequest(duration=4))
    item = studio.production.prepare_video(
        11, pid, 1, VideoRequest(duration=6, negative_prompt="fog", cfg_scale=0.1)
    )[0]
    assert item.provider == "fal" and item.estimate_cents == 60
    assert item.video_settings == {
        "duration": 6,
        "generate_audio": False,
        "cfg_scale": 0.1,
        "negative_prompt": "fog",
        "use_end_frame": False,
    }
    assert "fal-test-key" not in item.model_dump_json()
    studio.jobs.confirm(11, [item.id])
    assert studio.budget.costs(11, pid).project_cents == 60
    calls = []

    class SubmitOnly:
        def submit(
            self, model, prompt, first, last, parameters, job_id, *, before_submit
        ):
            before_submit()
            assert model == settings.fal_video_model
            assert parameters["cfg_scale"] == 0.1 and first and last is None
            calls.append(job_id)
            return VideoTask("request-42", "polling")

    studio.production.video_factory = lambda _: SubmitOnly()
    started = studio.jobs.execute(11, item.id)
    assert started.status == "polling" and started.external_request_id == "request-42"
    with studio.sessions.begin() as session:
        row = session.get(GenerationJob, item.id)
        row.status = "running"
        row.lease_until = datetime.now(UTC) - timedelta(seconds=30)
        assert "fal-test-key" not in str(row.parameters)
    restarted = make_studio(settings)
    try:
        restarted.jobs.recover()
        image = BytesIO()
        Image.new("RGB", (360, 640), "yellow").save(image, "PNG")
        clip = mock_clip(image.getvalue(), 6)

        class PollOnly:
            def submit(self, *args, **kwargs):
                pytest.fail("Paid POST repeated")

            def poll(self, external, local):
                assert external == "request-42" and local == item.id
                return VideoTask(external, "succeeded", "https://v3.fal.media/file.mp4")

            def download(self, url):
                return clip

        restarted.production.video_factory = lambda _: PollOnly()
        result = restarted.jobs.execute(11, item.id)
        assert (
            result.status == "succeeded" and result.attempts == 1 and result.version_id
        )
        assert calls == [item.id]
        assert restarted.budget.costs(11, pid).project_cents == 60
        assert restarted.production.get_version(11, result.version_id).provider == "fal"
    finally:
        restarted.sessions.kw["bind"].dispose()


def test_fal_unknown_without_request_id_never_replayed(
    studio, settings, production_project
):
    pid = production_project
    make_animatic(studio, pid)
    settings = settings.model_copy(
        update={
            "fal_key": SecretStr("fake:fal-test-key"),
            "fal_video_estimate_cents_per_second": 3,
            "project_budget_cents": 100,
            "monthly_budget_cents": 100,
        }
    )
    studio.production.settings = studio.jobs.settings = studio.budget.settings = (
        settings
    )
    job = studio.production.prepare_video(11, pid, 1, VideoRequest(provider="fal"))[0]
    studio.jobs.confirm(11, [job.id])

    class LostSubmit:
        def submit(self, *args, **kwargs):
            raise MediaProviderError("fal.ai: timeout")

    studio.production.video_factory = lambda _: LostSubmit()
    assert studio.jobs.execute(11, job.id).status == "unknown"
    assert studio.jobs.execute(11, job.id).attempts == 1
    with pytest.raises(WorkflowError):
        studio.jobs.reconcile(11, job.id)
    with pytest.raises(WorkflowError):
        studio.jobs.reconcile(22, job.id, True)
    future = studio.production.prepare_video(11, pid, 1, VideoRequest(provider="fal"))[
        0
    ]
    with pytest.raises(Conflict):
        studio.jobs.confirm(11, [future.id])
    studio.jobs.recover()
    assert studio.jobs.get(11, job.id).status == "unknown"
    assert studio.jobs.reconcile(11, job.id, True).status == "abandoned"
    assert studio.budget.costs(11, pid).project_cents == 15
    studio.jobs.confirm(11, [future.id])
    assert studio.budget.costs(11, pid).project_cents == 30


def test_fal_cancel_and_reconcile_by_saved_request(
    studio, settings, production_project
):
    pid = production_project
    make_animatic(studio, pid)
    settings = settings.model_copy(
        update={
            "fal_key": SecretStr("fake:fal-test-key"),
            "fal_video_estimate_cents_per_second": 3,
            "project_budget_cents": 100,
            "monthly_budget_cents": 100,
            "worker_max_poll_attempts": 1,
        }
    )
    studio.production.settings = studio.jobs.settings = studio.budget.settings = (
        settings
    )
    job = studio.production.prepare_video(11, pid, 1, VideoRequest(provider="fal"))[0]
    studio.jobs.confirm(11, [job.id])
    calls = []

    class Queued:
        def submit(self, *args, **kwargs):
            calls.append("submit")
            return VideoTask("fal-17", "polling")

        def cancel(self, external_id):
            assert external_id == "fal-17"
            calls.append("cancel")

        def poll(self, external_id, job_id):
            calls.append("poll")
            assert external_id == "fal-17" and job_id == job.id
            if len(calls) == 2:
                raise MediaProviderError("GET timeout")
            return VideoTask(external_id, "failed")

    studio.production.video_factory = lambda _: Queued()
    assert studio.jobs.execute(11, job.id).status == "polling"
    with studio.sessions.begin() as session:
        row = session.get(GenerationJob, job.id)
        row.next_run_at = datetime.now(UTC) - timedelta(seconds=1)
    assert studio.jobs.execute(11, job.id).status == "unknown"
    assert studio.jobs.reconcile(11, job.id).status == "polling"
    studio.jobs.cancel(11, job.id)
    assert studio.jobs.execute(11, job.id).status == "cancelled"
    assert calls == ["submit", "poll", "cancel", "poll"]


def test_fal_checks_claim_after_upload_and_before_paid_post(
    studio, settings, production_project, monkeypatch
):
    pid = production_project
    make_animatic(studio, pid)
    config = settings.model_copy(
        update={
            "video_provider": "fal",
            "fal_key": SecretStr("fake:fal-test-key"),
            "fal_video_estimate_cents_per_second": 12,
            "project_budget_cents": 500,
            "monthly_budget_cents": 500,
        }
    )
    studio.production.settings = studio.jobs.settings = studio.budget.settings = config
    item = studio.production.prepare_video(11, pid, 1)[0]
    config.fal_video_estimate_cents_per_second = 13
    with pytest.raises(Conflict):
        studio.jobs.confirm(11, [item.id])
    config.fal_video_estimate_cents_per_second = 12
    studio.jobs.confirm(11, [item.id])

    class Upload:
        def __init__(self, key, default_timeout):
            assert key == "fake:fal-test-key"

        def upload(self, data, mime):
            studio.jobs.cancel(11, item.id)
            return "https://v3.fal.media/file.png"

    monkeypatch.setattr("app.providers.media.fal.SyncClient", Upload)
    monkeypatch.setattr(
        "app.providers.media.fal.httpx.Client",
        lambda **kw: pytest.fail("POST after cancellation"),
    )
    result = studio.jobs.execute(11, item.id)
    assert result.status == "cancelled" and result.actual_cents == 0
    assert studio.budget.costs(11, pid).project_cents == 0
