import math
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select

from app.models.db import (
    Asset,
    AssetApproval,
    AssetDependency,
    AssetVersion,
    Character,
    GenerationJob,
    Scene,
)
from app.models.media import (
    AssetView,
    AudioAlignment,
    AudioRequest,
    ProductionStatus,
    VideoRequest,
    VoiceSettings,
)
from app.providers.media.base import MediaProviderError
from app.providers.media.elevenlabs import ElevenLabsProvider
from app.providers.media.fal import FalVideoProvider, video_config
from app.providers.media.kling import KlingProvider
from app.providers.media.mock import MockAudioProvider, MockVideoProvider
from app.rendering.ffmpeg import probe, render_animatic
from app.services.branding import check_length, end_card
from app.services.budget import check_budget, lock_budget, reserve_job, settle_job
from app.workflow.engine import Conflict, NotFound, Stage, WorkflowError, transition
from app.workflow.media import (
    approved_asset_version,
    invalidate_dependents,
    production_stage,
    scene_assets,
    selected_version,
)


class Production:
    def __init__(self, studio, settings, storage):
        self.studio = studio
        self.sessions = studio.sessions
        self.settings = settings
        self.storage = storage
        self.audio_factory = lambda provider: (
            MockAudioProvider()
            if provider == "mock"
            else ElevenLabsProvider(
                settings.elevenlabs_api_key.get_secret_value(),
                settings.media_timeout_seconds,
            )
        )

    def video_factory(self, provider):
        if provider == "mock":
            return MockVideoProvider()
        if provider == "fal":
            key = self.settings.fal_key.get_secret_value().strip()
            if key:
                return FalVideoProvider(key, self.settings.media_timeout_seconds)
        if provider == "kling" and self.settings.kling_api_key.get_secret_value():
            return KlingProvider(
                self.settings.kling_api_key.get_secret_value(),
                self.settings.media_timeout_seconds,
            )
        raise MediaProviderError("Нет ключа для видеопровайдера.", uncertain=False)

    def _project(self, session, owner, project_id, action=None):
        project = self.studio._project(session, owner, project_id)
        if action:
            session.refresh(project, with_for_update=True)
            transition(project.stage, action, project.paused)
        return project

    def _asset(self, session, project, scene_id, kind):
        asset = session.scalar(
            select(Asset).where(Asset.scene_id == scene_id, Asset.kind == kind)
        )
        if asset is None:
            asset = Asset(project_id=project.id, scene_id=scene_id, kind=kind)
            session.add(asset)
            session.flush()
        return asset

    def _job(
        self,
        session,
        project,
        source,
        asset,
        operation,
        provider,
        model,
        parameters,
        prompt,
        estimate,
    ):
        job = GenerationJob(
            project_id=project.id,
            asset_id=asset.id,
            source_scene_version_id=source.id,
            epoch=asset.epoch,
            operation=operation,
            provider=provider,
            model=model,
            parameters=parameters,
            prompt=prompt,
            reference_ids=[],
            estimate_cents=estimate,
        )
        session.add(job)
        session.flush()
        return job

    def _audio_config(self, provider, text, character):
        settings = self.settings
        if provider == "mock":
            return (
                "mock-tone",
                {
                    "voice_id": f"mock-{character.id}",
                    "voice_settings": {},
                    "character_id": character.id,
                },
                0,
            )
        if not (
            settings.elevenlabs_api_key.get_secret_value()
            and settings.elevenlabs_model
            and settings.elevenlabs_estimate_cents_per_1000_chars > 0
        ):
            raise WorkflowError(
                "Настройте ключ, модель и оценочную стоимость ElevenLabs."
            )
        if not character.voice_id:
            raise WorkflowError(
                f"Сначала задайте утверждённый voice_id для {character.name}."
            )
        voice_settings = VoiceSettings.model_validate(
            character.voice_settings
        ).model_dump(exclude_none=True)
        cents = max(
            1,
            math.ceil(
                len(text) * settings.elevenlabs_estimate_cents_per_1000_chars / 1000
            ),
        )
        return (
            settings.elevenlabs_model,
            {
                "voice_id": character.voice_id,
                "voice_settings": voice_settings,
                "character_id": character.id,
            },
            cents,
        )

    def _video_config(self, provider, target, request):
        if provider == "fal":
            return video_config(self.settings, target, request)
        if provider != "mock":
            raise WorkflowError(
                "Прямой API Kling отключён. Отмените старую заявку и подготовьте новую через fal.ai."
            )
        if request.model_dump(
            exclude_none=True, exclude={"provider", "instruction", "use_end_frame"}
        ):
            raise WorkflowError("Параметры модели доступны только для fal.ai.")
        if target > 10:
            raise WorkflowError(
                "Сцена дольше 10 секунд. Сократите реплики для mock-видео."
            )
        duration = 5 if target <= 5 else 10
        return "mock-clip", {"duration": duration, "resolution": "360x640"}, 0

    def prepare_audio(self, owner, project_id=None, number=None, request=None):
        request = request or AudioRequest()
        if request.line is not None and number is None:
            raise WorkflowError("Для отдельной реплики укажите сцену.")
        provider = request.provider or self.settings.audio_provider
        with self.sessions.begin() as session:
            lock_budget(session)
            project = self._project(session, owner, project_id, "generate_audio")
            board = self.studio._storyboard(session, project)
            scenes = [
                scene
                for scene in board.scenes
                if number is None or scene.number == number
            ]
            if not scenes:
                raise NotFound("Сцена не найдена.")
            assets = scene_assets(session, project.id)
            jobs = []
            for scene in scenes:
                if request.line and request.line > len(scene.dialogues):
                    raise NotFound("Реплика не найдена.")
                source = self.studio.frames._scene(session, project, scene.number)
                for index, line in enumerate(scene.dialogues, 1):
                    if request.line and request.line != index:
                        continue
                    kind = f"audio:{index}"
                    if number is None and selected_version(
                        session, assets, scene.scene_id, kind
                    ):
                        continue
                    character = session.get(Character, (owner, line.character_id))
                    model, params, cents = self._audio_config(
                        provider, line.text, character
                    )
                    params.update({"line": index, "delivery": line.delivery})
                    asset = self._asset(session, project, scene.scene_id, kind)
                    jobs.append(
                        self._job(
                            session,
                            project,
                            source,
                            asset,
                            "audio",
                            provider,
                            model,
                            params,
                            line.text,
                            cents,
                        )
                    )
            check_budget(
                session,
                self.settings,
                project.id,
                "audio",
                sum(job.estimate_cents for job in jobs),
            )
            batch_id = uuid4().hex
            for job in jobs:
                job.batch_id = batch_id
            session.flush()
            return [self.studio.frames._job_view(session, job) for job in jobs]

    def _timeline(self, session, project, board):
        assets = scene_assets(session, project.id)
        scenes = []
        offset = 0.0
        for scene in board.scenes:
            keyframe = selected_version(session, assets, scene.scene_id, "keyframe")
            if not keyframe:
                raise WorkflowError(f"Утвердите ключевой кадр сцены {scene.number}.")
            lines = []
            position = 0.15
            for index, dialogue in enumerate(scene.dialogues, 1):
                audio = selected_version(
                    session, assets, scene.scene_id, f"audio:{index}"
                )
                if not audio:
                    raise WorkflowError(
                        f"Утвердите реплику {index} сцены {scene.number}."
                    )
                seconds = audio.details["duration_seconds"]
                lines.append(
                    {
                        "version_id": audio.id,
                        "line": index,
                        "character_id": dialogue.character_id,
                        "text": dialogue.text,
                        "start": round(position, 3),
                        "duration": seconds,
                    }
                )
                position += seconds + 0.12
            duration = (
                math.ceil(
                    max(scene.duration_seconds, position + 0.13 if lines else 0) * 24
                )
                / 24
            )
            scenes.append(
                {
                    "scene_number": scene.number,
                    "scene_id": scene.scene_id,
                    "frame_version_id": keyframe.id,
                    "duration": duration,
                    "start": round(offset, 3),
                    "lines": lines,
                }
            )
            offset += duration
        return {"scenes": scenes, "duration_seconds": round(offset, 3)}

    def prepare_animatic(self, owner, project_id=None):
        with self.sessions.begin() as session:
            lock_budget(session)
            project = self._project(session, owner, project_id, "generate_animatic")
            board = self.studio._storyboard(session, project)
            timeline = self._timeline(session, project, board)
            asset = self._asset(session, project, board.scenes[0].scene_id, "animatic")
            source = self.studio.frames._scene(session, project, 1)
            job = self._job(
                session,
                project,
                source,
                asset,
                "animatic",
                "local",
                "ffmpeg",
                {"timeline": timeline},
                "Черновой монтаж по утверждённым кадрам и репликам",
                0,
            )
            return self.studio.frames._job_view(session, job)

    def _approved_animatic(self, session, project, board):
        assets = scene_assets(session, project.id)
        animatic = selected_version(
            session, assets, board.scenes[0].scene_id, "animatic"
        )
        if not animatic:
            raise WorkflowError("Утвердите актуальный черновой монтаж.")
        return animatic

    def prepare_video(self, owner, project_id=None, number=None, request=None):
        request = request or VideoRequest()
        provider = request.provider or self.settings.video_provider
        with self.sessions.begin() as session:
            lock_budget(session)
            project = self._project(session, owner, project_id, "generate_video")
            board = self.studio._storyboard(session, project)
            animatic = self._approved_animatic(session, project, board)
            check_length(
                animatic.details["timeline"]["duration_seconds"],
                end_card(session, owner),
            )
            timings = {
                item["scene_number"]: item["duration"]
                for item in animatic.details["timeline"]["scenes"]
            }
            if number is not None and number not in timings:
                raise NotFound("Сцена не найдена.")
            assets = scene_assets(session, project.id)
            jobs = []
            for scene in board.scenes:
                if number is not None and scene.number != number:
                    continue
                if number is None and selected_version(
                    session, assets, scene.scene_id, "video"
                ):
                    continue
                first = selected_version(session, assets, scene.scene_id, "keyframe")
                last = (
                    selected_version(session, assets, scene.scene_id, "keyframe_end")
                    if request.use_end_frame
                    else None
                )
                if not first or (request.use_end_frame and not last):
                    raise WorkflowError(
                        f"Утвердите требуемые кадры сцены {scene.number}."
                    )
                target = timings[scene.number]
                model, params, cents = self._video_config(provider, target, request)
                params.update(
                    {
                        "first_frame_id": first.id,
                        "last_frame_id": last.id if last else None,
                        "target_duration": target,
                        "scene_number": scene.number,
                    }
                )
                prompt = f"{scene.video_prompt}\nДействие: {scene.action}\nКамера: {scene.camera}\nСохраняй внешность персонажей, вертикальную композицию. {request.instruction}".strip()
                if len(prompt) > 2500:
                    raise WorkflowError(
                        "Промпт видео должен быть не длиннее 2500 символов."
                    )
                source = self.studio.frames._scene(session, project, scene.number)
                asset = self._asset(session, project, scene.scene_id, "video")
                jobs.append(
                    self._job(
                        session,
                        project,
                        source,
                        asset,
                        "video",
                        provider,
                        model,
                        params,
                        prompt,
                        cents,
                    )
                )
            check_budget(
                session,
                self.settings,
                project.id,
                "video",
                sum(job.estimate_cents for job in jobs),
            )
            batch_id = uuid4().hex
            for job in jobs:
                job.batch_id = batch_id
            session.flush()
            return [self.studio.frames._job_view(session, job) for job in jobs]

    def _input_ids(self, job):
        if job.operation == "render":
            return job.parameters["input_version_ids"]
        if job.operation == "video":
            return [
                value
                for value in (
                    job.parameters["first_frame_id"],
                    job.parameters.get("last_frame_id"),
                )
                if value
            ]
        if job.operation == "animatic":
            return [
                identifier
                for scene in job.parameters["timeline"]["scenes"]
                for identifier in [
                    scene["frame_version_id"],
                    *(line["version_id"] for line in scene["lines"]),
                ]
            ]
        return []

    def _dependencies_current(self, session, job):
        for identifier in self._input_ids(job):
            version = session.get(AssetVersion, identifier)
            asset = session.get(Asset, version.asset_id) if version else None
            if (
                not asset
                or asset.project_id != job.project_id
                or not approved_asset_version(session, asset)
                or asset.approved_version != version.version
            ):
                return False
        return True

    def _validate_claim(self, session, project, job, asset):
        transition(project.stage, f"generate_{job.operation}", project.paused)
        if asset.epoch != job.epoch or not self._dependencies_current(session, job):
            raise Conflict("Устарел исходный материал. Подготовьте новый запрос.")
        if (
            job.operation == "render"
            and job.parameters["timeline"]["storyboard_version"]
            != project.storyboard_version
        ):
            raise Conflict("Версия сценария изменилась. Подготовьте новый монтаж.")
        if job.operation == "audio":
            character = session.get(
                Character, (project.owner_id, job.parameters["character_id"])
            )
            model, parameters, cents = self._audio_config(
                job.provider, job.prompt, character
            )
            if (
                job.model,
                job.estimate_cents,
                job.parameters["voice_id"],
                job.parameters["voice_settings"],
            ) != (model, cents, parameters["voice_id"], parameters["voice_settings"]):
                raise Conflict(
                    "Конфигурация озвучки изменилась. Подготовьте новый запрос."
                )
        if job.operation == "video":
            board = self.studio._storyboard(session, project)
            animatic = self._approved_animatic(session, project, board)
            current_timing = next(
                item["duration"]
                for item in animatic.details["timeline"]["scenes"]
                if item["scene_number"] == job.parameters["scene_number"]
            )
            if current_timing != job.parameters["target_duration"]:
                raise Conflict("Хронометраж изменился. Подготовьте новый запрос.")
            # Keep approved creative settings frozen even if worker defaults change.
            request = VideoRequest(
                use_end_frame=bool(job.parameters.get("last_frame_id")),
                **{
                    name: job.parameters[name]
                    for name in (
                        "duration",
                        "negative_prompt",
                        "cfg_scale",
                        "generate_audio",
                    )
                    if name in job.parameters and job.provider == "fal"
                },
            )
            model, params, cents = self._video_config(
                job.provider, current_timing, request
            )
            if (
                job.model != model
                or job.estimate_cents != cents
                or any(
                    job.parameters.get(key) != value for key, value in params.items()
                )
            ):
                raise Conflict(
                    "Конфигурация видео изменилась. Подготовьте новый запрос."
                )
        if job.provider not in {"mock", "local"}:
            pending = session.scalar(
                select(GenerationJob.id)
                .where(
                    GenerationJob.asset_id == asset.id,
                    GenerationJob.id != job.id,
                    GenerationJob.provider.not_in(["mock", "local"]),
                    GenerationJob.status.in_(["running", "polling", "unknown"]),
                )
                .limit(1)
            )
            if pending:
                raise Conflict(
                    "По материалу уже есть активный или неоднозначный платный запрос."
                )

    def _claim(self, owner, job_id, *, polling=False):
        with self.sessions.begin() as session:
            lock_budget(session)
            job = self.studio.frames._job(session, owner, job_id)
            project = self._project(session, owner, job.project_id)
            session.refresh(project, with_for_update=True)
            asset = session.get(Asset, job.asset_id)
            if polling:
                if job.status != "polling" or (
                    job.lease_until
                    and job.lease_until.replace(tzinfo=UTC) > datetime.now(UTC)
                ):
                    return None
                if job.next_run_at and job.next_run_at.replace(
                    tzinfo=UTC
                ) > datetime.now(UTC):
                    return None
                job.poll_attempts += 1
            else:
                if job.status != "ready" or project.paused:
                    return None
                self._validate_claim(session, project, job, asset)
                reserve_job(session, self.settings, job, job.operation)
                job.status = "running"
                job.attempts += 1
                job.started_at = job.started_at or datetime.now(UTC)
                if (
                    job.operation == "audio"
                    and project.stage == Stage.KEYFRAMES_APPROVED
                ):
                    project.stage = transition(
                        project.stage, "generate_audio", project.paused
                    )
                elif job.operation == "animatic" and project.stage in {
                    Stage.KEYFRAMES_APPROVED,
                    Stage.AUDIO_REVIEW,
                }:
                    project.stage = transition(
                        project.stage, "generate_animatic", project.paused
                    )
                elif (
                    job.operation == "video"
                    and project.stage == Stage.ANIMATIC_APPROVED
                ):
                    project.stage = transition(
                        project.stage, "generate_video", project.paused
                    )
                elif (
                    job.operation == "render" and project.stage == Stage.VIDEO_APPROVED
                ):
                    project.stage = transition(
                        project.stage, "generate_render", project.paused
                    )
            job.lease_token = uuid4().hex
            job.lease_until = datetime.now(UTC) + timedelta(minutes=15)
            session.flush()
            return job

    def _storage_bytes(self, identifiers):
        with self.sessions() as session:
            rows = {
                identifier: session.get(AssetVersion, identifier)
                for identifier in identifiers
            }
            return {
                identifier: (
                    self.storage.read(row.storage_key),
                    row.storage_key.rsplit(".", 1)[-1],
                )
                for identifier, row in rows.items()
            }

    def _finish(
        self,
        owner,
        job,
        content,
        extension,
        details,
        external_id=None,
        actual=None,
        usage=None,
    ):
        media_type = (
            "audio/mpeg"
            if extension == "mp3"
            else "audio/wav"
            if extension == "wav"
            else "video/mp4"
        )
        with self.sessions() as session:
            number = session.get(
                Scene, session.get(Asset, job.asset_id).scene_id
            ).number
        version_id = uuid4().hex
        key = self.storage.save_media(
            job.project_id, number, version_id, job.operation, extension, content
        )
        try:
            with self.sessions.begin() as session:
                lock_budget(session)
                current = self.studio.frames._job(session, owner, job.id)
                if current.lease_token != job.lease_token or current.status not in {
                    "running",
                    "polling",
                }:
                    raise Conflict("Исполнитель потерял право записи результата.")
                asset = session.get(Asset, current.asset_id)
                stale = (
                    current.cancel_requested
                    or current.epoch != asset.epoch
                    or not self._dependencies_current(session, current)
                )
                version = (
                    session.scalar(
                        select(func.max(AssetVersion.version)).where(
                            AssetVersion.asset_id == asset.id
                        )
                    )
                    or 0
                ) + 1
                session.add(
                    AssetVersion(
                        id=version_id,
                        asset_id=asset.id,
                        version=version,
                        epoch=current.epoch,
                        invalidated=stale,
                        source_scene_version_id=current.source_scene_version_id,
                        job_id=current.id,
                        storage_key=key,
                        mime_type=media_type,
                        width=details.get("width"),
                        height=details.get("height"),
                        details=details,
                    )
                )
                session.flush()
                for identifier in self._input_ids(current):
                    session.add(
                        AssetDependency(
                            upstream_version_id=identifier,
                            downstream_version_id=version_id,
                        )
                    )
                current.status = (
                    "cancelled" if current.cancel_requested else "succeeded"
                )
                current.external_request_id = external_id or current.external_request_id
                current.finished_at = datetime.now(UTC)
                current.lease_token = None
                current.lease_until = None
                settle_job(session, current, actual, usage)
                session.flush()
                return self.studio.frames._job_view(session, current)
        except Exception:
            with self.sessions() as session:
                if session.get(AssetVersion, version_id) is None:
                    self.storage.delete(key)
            raise

    def _update(
        self,
        owner,
        job,
        status,
        *,
        external_id=None,
        error=None,
        actual=None,
        usage=None,
    ):
        with self.sessions.begin() as session:
            lock_budget(session)
            current = self.studio.frames._job(session, owner, job.id)
            if current.lease_token != job.lease_token:
                return self.studio.frames._job_view(session, current)
            if (
                current.provider == "fal"
                and current.cancel_requested
                and status == "failed"
            ):
                status = "cancelled"
            current.status = status
            current.external_request_id = external_id or current.external_request_id
            current.error = error
            current.lease_token = None
            current.lease_until = None
            current.next_run_at = (
                datetime.now(UTC) + timedelta(seconds=self.settings.worker_poll_seconds)
                if status == "polling"
                else None
            )
            if status != "polling":
                current.finished_at = datetime.now(UTC)
            settle_job(session, current, actual, usage)
            return self.studio.frames._job_view(session, current)

    def _before_fal_submit(self, owner, job):
        """CDN transfers may be slow. Recheck the lease and inputs before spending."""
        with self.sessions.begin() as session:
            lock_budget(session)
            current = self.studio.frames._job(session, owner, job.id)
            if (
                current.status != "running"
                or job.lease_token != current.lease_token
                or current.cancel_requested
                or self.studio.jobs._expired(current)
            ):
                raise MediaProviderError(
                    "Задание остановлено до отправки в fal.ai.", uncertain=False
                )
            try:
                project = self.studio._project(session, owner, current.project_id)
                self._validate_claim(
                    session, project, current, session.get(Asset, current.asset_id)
                )
                reserve_job(session, self.settings, current, "video")
            except WorkflowError as exc:
                raise MediaProviderError(str(exc), uncertain=False) from None
            current.lease_until = datetime.now(UTC) + timedelta(minutes=15)

    def execute(self, owner, job_id):
        job = self._claim(owner, job_id)
        if job is None:
            return self.studio.frames.get_job(owner, job_id)
        try:
            if job.operation == "audio":
                result = self.audio_factory(job.provider).generate(
                    job.model,
                    job.prompt,
                    job.parameters["voice_id"],
                    job.parameters["voice_settings"],
                )
                details = probe(result.data, result.format, "audio")
                details.update(
                    {
                        "alignment": AudioAlignment.model_validate(
                            result.alignment
                        ).model_dump()
                        if result.alignment is not None
                        else None,
                        "text": job.prompt,
                        "line": job.parameters["line"],
                        "character_id": job.parameters["character_id"],
                        "voice_id": job.parameters["voice_id"],
                    }
                )
                return self._finish(
                    owner,
                    job,
                    result.data,
                    result.format,
                    details,
                    result.request_id,
                    0 if job.provider == "mock" else None,
                    result.usage,
                )
            inputs = self._storage_bytes(self._input_ids(job))
            if job.operation == "animatic":
                timeline = job.parameters["timeline"]
                scenes = [
                    {
                        "frame": inputs[item["frame_version_id"]][0],
                        "duration": item["duration"],
                        "audio": [
                            {
                                "data": inputs[line["version_id"]][0],
                                "format": inputs[line["version_id"]][1],
                                "start": line["start"],
                            }
                            for line in item["lines"]
                        ],
                    }
                    for item in timeline["scenes"]
                ]
                data = render_animatic(scenes)
                details = probe(data, "mp4", "video")
                details["timeline"] = timeline
                return self._finish(owner, job, data, "mp4", details, actual=0)
            first = inputs[job.parameters["first_frame_id"]][0]
            last = (
                inputs[job.parameters["last_frame_id"]][0]
                if job.parameters.get("last_frame_id")
                else None
            )
            provider = self.video_factory(job.provider)
            if job.provider == "mock":
                data = provider.generate(first, job.parameters["duration"], last)
                details = probe(data, "mp4", "video")
                details["target_duration"] = job.parameters["target_duration"]
                return self._finish(owner, job, data, "mp4", details, actual=0)
            if job.provider != "fal":
                raise MediaProviderError("Провайдер отключён.", uncertain=False)
            task = provider.submit(
                job.model,
                job.prompt,
                first,
                last,
                job.parameters,
                job.id,
                before_submit=lambda: self._before_fal_submit(owner, job),
            )
            return self._update(owner, job, "polling", external_id=task.task_id)
        except MediaProviderError as exc:
            status = (
                "unknown"
                if exc.uncertain and job.provider not in {"local", "mock"}
                else "failed"
            )
            return self._update(
                owner,
                job,
                status,
                error=str(exc),
                external_id=exc.request_id if job.provider == "elevenlabs" else None,
                actual=0 if job.provider == "fal" and not exc.uncertain else None,
            )
        except Exception:  # noqa: BLE001 - a paid submission may have succeeded before local failure
            status = "unknown" if job.provider in {"elevenlabs", "fal"} else "failed"
            return self._update(
                owner, job, status, error="Ошибка обработки медиаматериала."
            )

    def poll(self, owner, job_id):
        job = self._claim(owner, job_id, polling=True)
        if job is None:
            return self.studio.frames.get_job(owner, job_id)
        task = None
        try:
            provider = self.video_factory(job.provider)
            if job.provider == "fal" and job.cancel_requested:
                # A cancellation signal may race completion. Always check final status.
                try:
                    provider.cancel(job.external_request_id)
                except MediaProviderError:
                    pass
            task = provider.poll(job.external_request_id, job.id)
            if task.status == "succeeded" and task.result_url:
                data = provider.download(task.result_url)
                details = probe(data, "mp4", "video")
                details["target_duration"] = job.parameters["target_duration"]
                if (
                    job.provider == "fal"
                    and details["duration_seconds"] + 0.05 < details["target_duration"]
                ):
                    return self._update(
                        owner,
                        job,
                        "failed",
                        error="fal.ai: видео короче согласованной сцены. Проверьте результат у провайдера.",
                        external_id=task.task_id,
                    )
                return self._finish(
                    owner,
                    job,
                    data,
                    "mp4",
                    details,
                    task.task_id,
                    task.actual_cents,
                    task.usage,
                )
            if task.status in {"failed", "cancelled"}:
                return self._update(
                    owner,
                    job,
                    "cancelled"
                    if job.cancel_requested or task.status == "cancelled"
                    else "failed",
                    external_id=task.task_id,
                    error=None
                    if job.cancel_requested
                    else "Видеопровайдер завершил генерацию с ошибкой.",
                    actual=task.actual_cents,
                    usage=task.usage,
                )
            status = (
                "polling"
                if job.poll_attempts < self.settings.worker_max_poll_attempts
                else "unknown"
            )
            return self._update(
                owner,
                job,
                status,
                external_id=task.task_id,
                error=None
                if status == "polling"
                else "Истёк лимит проверок статуса видео.",
                actual=task.actual_cents,
                usage=task.usage,
            )
        except Exception as exc:  # noqa: BLE001 - only retry status/download
            status = (
                "polling"
                if job.poll_attempts < self.settings.worker_max_poll_attempts
                else "unknown"
            )
            return self._update(
                owner,
                job,
                status,
                external_id=task.task_id if task else None,
                actual=task.actual_cents if task else None,
                usage=task.usage if task else None,
                error=str(exc)
                if isinstance(exc, MediaProviderError)
                else "Не удалось проверить или скачать результат видео.",
            )

    def _version(self, session, owner, version_id):
        version = session.get(AssetVersion, version_id)
        asset = session.get(Asset, version.asset_id) if version else None
        if not asset or not (
            asset.kind.startswith("audio:") or asset.kind in {"animatic", "video"}
        ):
            raise NotFound("Медиаматериал не найден.")
        project = self._project(session, owner, asset.project_id)
        return project, asset, version

    def _view(self, session, asset, version):
        job = session.get(GenerationJob, version.job_id)
        scene = session.get(Scene, asset.scene_id)
        details = version.details or {}
        current = version.epoch == asset.epoch and not version.invalidated
        return AssetView(
            id=version.id,
            project_id=asset.project_id,
            scene_number=scene.number,
            kind=asset.kind,
            version=version.version,
            provider=job.provider,
            model=job.model,
            mime_type=version.mime_type,
            duration_seconds=details.get("duration_seconds"),
            current=current,
            approved=current and asset.approved_version == version.version,
            details=details,
            created_at=version.created_at,
        )

    def get_version(self, owner, version_id):
        with self.sessions() as session:
            _, asset, version = self._version(session, owner, version_id)
            return self._view(session, asset, version)

    def file(self, owner, version_id):
        with self.sessions() as session:
            _, _, version = self._version(session, owner, version_id)
            return self.storage.read(version.storage_key), version.mime_type

    def status(self, owner, project_id=None):
        with self.sessions() as session:
            project = self._project(session, owner, project_id)
            board = self.studio._storyboard(session, project)
            assets = scene_assets(session, project.id)
            audio, animatics, videos = [], [], []
            for (_, kind), asset in assets.items():
                target = (
                    audio
                    if kind.startswith("audio:")
                    else animatics
                    if kind == "animatic"
                    else videos
                    if kind == "video"
                    else None
                )
                if target is not None:
                    target.extend(
                        self._view(session, asset, version)
                        for version in session.scalars(
                            select(AssetVersion)
                            .where(AssetVersion.asset_id == asset.id)
                            .order_by(AssetVersion.version)
                        )
                    )
            missing_audio = [
                {"scene": scene.number, "line": index}
                for scene in board.scenes
                for index in range(1, len(scene.dialogues) + 1)
                if not selected_version(
                    session, assets, scene.scene_id, f"audio:{index}"
                )
            ]
            missing_videos = [
                scene.number
                for scene in board.scenes
                if not selected_version(session, assets, scene.scene_id, "video")
            ]
            return ProductionStatus(
                project_id=project.id,
                stage=project.stage,
                audio=audio,
                animatics=animatics,
                videos=videos,
                missing_audio=missing_audio,
                missing_videos=missing_videos,
            )

    def approve(self, owner, version_id):
        with self.sessions.begin() as session:
            lock_budget(session)
            project, asset, version = self._version(session, owner, version_id)
            session.refresh(project, with_for_update=True)
            session.refresh(asset)
            session.refresh(version)
            operation = asset.kind.split(":")[0]
            transition(project.stage, f"approve_{operation}", project.paused)
            if version.invalidated or version.epoch != asset.epoch:
                raise Conflict("Материал устарел. Создайте актуальный вариант.")
            job = session.get(GenerationJob, version.job_id)
            if not self._dependencies_current(session, job):
                raise Conflict("Исходный материал больше не утверждён.")
            board = self.studio._storyboard(session, project)
            if operation == "animatic":
                timeline = version.details["timeline"]
                check_length(timeline["duration_seconds"], end_card(session, owner))
                if timeline["duration_seconds"] > 60.05:
                    raise WorkflowError(
                        "Черновик длиннее 60 секунд. Сократите реплики и пересогласуйте хронометраж."
                    )
                for item in timeline["scenes"]:
                    video = session.scalar(
                        select(Asset).where(
                            Asset.scene_id == item["scene_id"], Asset.kind == "video"
                        )
                    )
                    if video:
                        for candidate in session.scalars(
                            select(AssetVersion).where(
                                AssetVersion.asset_id == video.id,
                                AssetVersion.epoch == video.epoch,
                                AssetVersion.invalidated.is_(False),
                            )
                        ):
                            if (candidate.details or {}).get(
                                "duration_seconds", 0
                            ) + 0.05 < item["duration"]:
                                candidate.invalidated = True
                                if video.approved_version == candidate.version:
                                    video.approved_version = None
                                invalidate_dependents(
                                    session, project.id, [candidate.id]
                                )
            if operation == "video":
                animatic = self._approved_animatic(session, project, board)
                length = next(
                    item["duration"]
                    for item in animatic.details["timeline"]["scenes"]
                    if item["scene_id"] == asset.scene_id
                )
                if version.details["duration_seconds"] + 0.05 < length:
                    raise WorkflowError(
                        "Видео короче согласованной сцены. Перегенерируйте фрагмент."
                    )
            if asset.approved_version != version.version:
                previous = approved_asset_version(session, asset)
                if previous:
                    invalidate_dependents(session, project.id, [previous.id])
                asset.approved_version = version.version
                session.add(
                    AssetApproval(asset_version_id=version.id, approved_by=owner)
                )
                project.row_version += 1
            session.flush()
            project.stage = production_stage(session, project, board)
            return self._view(session, asset, version)
