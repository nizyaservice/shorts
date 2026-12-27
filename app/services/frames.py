import json
from datetime import UTC, datetime, timedelta
from io import BytesIO
from uuid import uuid4

from PIL import Image
from sqlalchemy import func, select

from app.config.logging import event
from app.config.settings import Settings
from app.models.db import (
    Asset,
    AssetApproval,
    AssetVersion,
    BrandProfile,
    Character,
    CharacterReference,
    GenerationJob,
    Scene,
    SceneVersion,
    Storyboard,
    StoryboardScene,
)
from app.models.media import (
    FrameRequest,
    FrameStatus,
    FrameVersionView,
    JobView,
    SceneFrames,
)
from app.models.schemas import SceneContent
from app.providers.images.base import ImageInput, ImageProviderError
from app.providers.images.factory import image_config, make_image_provider
from app.services.budget import (
    check_budget,
    image_costs,
    lock_budget,
    reserve_job,
    settle_job,
)
from app.storage.local import Storage, preview_jpeg
from app.workflow.engine import Conflict, NotFound, Stage, WorkflowError, transition
from app.workflow.media import (
    approved_asset_version,
    invalidate_dependents,
    production_stage,
)


class Frames:
    def __init__(self, studio, settings: Settings, storage: Storage):
        self.studio = studio
        self.sessions = studio.sessions
        self.settings = settings
        self.storage = storage
        self.provider_factory = lambda provider: make_image_provider(settings, provider)

    def _lock(self, session):
        lock_budget(session)

    def _project(self, session, owner, project_id, *, locked=False):
        project = self.studio._project(session, owner, project_id)
        if locked:
            session.refresh(project, with_for_update=True)
        return project

    def _scene(self, session, project, number):
        version = session.scalar(
            select(SceneVersion)
            .join(StoryboardScene, StoryboardScene.scene_version_id == SceneVersion.id)
            .join(Storyboard, Storyboard.id == StoryboardScene.storyboard_id)
            .where(
                Storyboard.project_id == project.id,
                Storyboard.version == project.storyboard_version,
                StoryboardScene.number == number,
            )
        )
        if version is None:
            raise NotFound("Сцена не найдена.")
        return version

    def _asset(self, session, scene_id, slot="start"):
        return session.scalar(
            select(Asset).where(
                Asset.scene_id == scene_id,
                Asset.kind == ("keyframe_end" if slot == "end" else "keyframe"),
            )
        )

    def _job(self, session, owner, job_id):
        job = session.get(GenerationJob, job_id)
        if job is None:
            raise NotFound("Запрос генерации не найден.")
        self._project(session, owner, job.project_id)
        return job

    def _job_view(self, session, job):
        scene = session.get(Scene, session.get(Asset, job.asset_id).scene_id)
        version_id = session.scalar(
            select(AssetVersion.id).where(AssetVersion.job_id == job.id)
        )
        return JobView(
            id=job.id,
            video_settings={
                k: job.parameters[k]
                for k in (
                    "duration",
                    "generate_audio",
                    "negative_prompt",
                    "cfg_scale",
                    "use_end_frame",
                )
                if k in job.parameters
            }
            if job.provider == "fal"
            else None,
            scene_number=scene.number,
            asset_kind=session.get(Asset, job.asset_id).kind,
            version_id=version_id,
            **{
                key: getattr(job, key)
                for key in JobView.model_fields
                if key
                not in {
                    "scene_number",
                    "asset_kind",
                    "version_id",
                    "id",
                    "video_settings",
                }
            },
        )

    def _costs(self, session, project_id):
        return image_costs(session, self.settings, project_id)

    def costs(self, owner, project_id=None):
        with self.sessions() as session:
            project = self._project(session, owner, project_id)
            return self._costs(session, project.id)

    def _check_budget(self, session, project_id, cents):
        check_budget(session, self.settings, project_id, "image", cents)

    def _prompt(
        self,
        session,
        project,
        scene: SceneContent,
        request: FrameRequest,
        provider: str,
    ):
        selected = []
        canon = []
        reference_groups = []
        for character_id in dict.fromkeys(scene.characters):
            character = session.get(Character, (project.owner_id, character_id))
            if character is None:
                raise WorkflowError("Персонаж отсутствует в библиотеке.")
            references = session.scalars(
                select(CharacterReference)
                .where(
                    CharacterReference.owner_id == project.owner_id,
                    CharacterReference.character_id == character_id,
                    CharacterReference.approved.is_(True),
                )
                .order_by(CharacterReference.created_at.desc(), CharacterReference.id)
            ).all()
            if provider != "mock" and not references:
                raise WorkflowError(
                    f"Сначала утвердите референс персонажа {character.name}."
                )
            reference_groups.append((character, references))
            canon.append(
                f"{character.name}: {character.appearance}\n{character.image_instructions}\n{character.appearance_constraints}"
            )
        # Include one reference of each participant first, then additional references in round-robin order.
        references = []
        for depth in range(self.settings.image_max_references):
            for character, group in reference_groups:
                if depth < len(group):
                    references.append((character, group[depth]))
        if (
            provider != "mock"
            and sum(bool(group) for _, group in reference_groups)
            > self.settings.image_max_references
        ):
            raise WorkflowError(
                "Увеличьте IMAGE_MAX_REFERENCES, чтобы включить каждого персонажа."
            )
        offset = 1 if request.base_version else 0
        for index, (character, reference) in enumerate(
            references[: self.settings.image_max_references], start=offset + 1
        ):
            selected.append(reference.id)
            canon.append(
                f"Входное изображение {index}: канонический референс {character.name}."
            )
        parts = [
            "Создай один вертикальный ключевой кадр для YouTube Shorts, композиция 9:16. Держи важные детали в центральной безопасной области.",
            f"Действие: {scene.action}",
            f"Окружение: {scene.environment}",
            f"Камера: {scene.camera}",
            f"Промпт: {scene.image_prompt}",
            "Канон персонажей. Оригинальные референсы имеют приоритет над текстом; не меняй идентичность, одежду и утверждённые признаки.",
            *canon,
        ]
        brand = session.get(BrandProfile, project.owner_id)
        if brand:
            parts.append(
                f"Визуальные правила бренда: {brand.visual_style}. Палитра: {json.dumps(brand.palette, ensure_ascii=False)}. Правила: {json.dumps(brand.creative_rules, ensure_ascii=False)}"
            )
        if request.base_version:
            parts.append(
                "Входное изображение 1 — кадр для редактирования. Сохрани композицию и все детали, не затронутые правкой режиссёра."
            )
        if request.slot == "end":
            parts.append(
                "Покажи состояние персонажей и камеры в конце действия этой сцены."
            )
        if request.instruction:
            parts.append(f"Локальная правка режиссёра: {request.instruction}")
        prompt = "\n".join(parts)
        if len(prompt) > 32000:
            raise WorkflowError("Промпт изображения превышает 32000 символов.")
        return prompt, selected

    def prepare(
        self,
        owner: int,
        project_id: str | None,
        number: int,
        request: FrameRequest,
        expected: int | None = None,
    ) -> list[JobView]:
        request = FrameRequest.model_validate(request.model_dump())
        provider = request.provider or self.settings.image_provider
        config = image_config(self.settings, provider)
        with self.sessions.begin() as session:
            self._lock(session)
            project = self._project(session, owner, project_id, locked=True)
            if expected is not None and project.row_version != expected:
                raise Conflict("Проект изменился. Обновите статус.")
            transition(project.stage, "generate_keyframe", project.paused)
            source = self._scene(session, project, number)
            self._check_budget(
                session, project.id, config.estimate_cents * request.variants
            )
            asset = self._asset(session, source.scene_id, request.slot)
            if asset is None:
                asset = Asset(
                    project_id=project.id,
                    scene_id=source.scene_id,
                    kind="keyframe_end" if request.slot == "end" else "keyframe",
                )
                session.add(asset)
                session.flush()
            base = None
            if request.base_version is not None:
                base = session.scalar(
                    select(AssetVersion).where(
                        AssetVersion.asset_id == asset.id,
                        AssetVersion.version == request.base_version,
                    )
                )
                if base is None:
                    raise NotFound("Исходный кадр для редактирования не найден.")
            prompt, refs = self._prompt(
                session,
                project,
                SceneContent.model_validate(source.content),
                request,
                provider,
            )
            jobs = [
                GenerationJob(
                    project_id=project.id,
                    asset_id=asset.id,
                    source_scene_version_id=source.id,
                    epoch=asset.epoch,
                    operation="edit" if base else "generate",
                    provider=provider,
                    model=config.model,
                    parameters=config.parameters,
                    prompt=prompt,
                    reference_ids=refs,
                    base_version_id=base.id if base else None,
                    estimate_cents=config.estimate_cents,
                )
                for _ in range(request.variants)
            ]
            batch_id = uuid4().hex
            for job in jobs:
                job.batch_id = batch_id
            session.add_all(jobs)
            session.flush()
            return [self._job_view(session, job) for job in jobs]

    def _image_input(self, key: str, name: str) -> ImageInput:
        # Provider transport uses a bounded JPEG copy. Original PNG remains unchanged.
        with Image.open(BytesIO(self.storage.read(key))) as image:
            rgb = image.convert("RGB")
            rgb.thumbnail((1920, 1920))
            buffer = BytesIO()
            rgb.save(buffer, format="JPEG", quality=94)
        return ImageInput(name + ".jpg", buffer.getvalue(), "image/jpeg")

    def _inputs(self, session, owner, job):
        inputs = []
        if job.base_version_id:
            base = session.get(AssetVersion, job.base_version_id)
            if base is None or base.asset_id != job.asset_id:
                raise NotFound("Исходный кадр не найден.")
            inputs.append(self._image_input(base.storage_key, "base"))
        for index, ref_id in enumerate(job.reference_ids, 1):
            ref = session.get(CharacterReference, ref_id)
            if ref is None or ref.owner_id != owner or not ref.approved:
                raise WorkflowError(
                    "Референс больше недоступен. Создайте новый запрос."
                )
            inputs.append(self._image_input(ref.storage_key, f"reference-{index}"))
        if sum(len(item.data) for item in inputs) > 14 * 1024 * 1024:
            raise WorkflowError(
                "Суммарный размер референсов слишком велик. Уменьшите IMAGE_MAX_REFERENCES."
            )
        return inputs

    def run(self, owner: int, job_id: str) -> JobView:
        with self.sessions.begin() as session:
            self._lock(session)
            job = self._job(session, owner, job_id)
            if job.operation not in {"generate", "edit"}:
                raise WorkflowError("Это не запрос генерации изображения.")
            if job.status == "succeeded":
                return self._job_view(session, job)
            if job.status not in {"queued", "ready"}:
                raise Conflict(
                    "Запрос уже запускался. Повторный платный вызов для этого ID запрещён."
                )
            project = self._project(session, owner, job.project_id, locked=True)
            transition(project.stage, "generate_keyframe", project.paused)
            asset = session.get(Asset, job.asset_id)
            if job.epoch != asset.epoch:
                raise Conflict("Сцена изменилась. Подготовьте новый запрос генерации.")
            if job.provider != "mock":
                config = image_config(self.settings, job.provider)
                if (job.model, job.parameters, job.estimate_cents) != (
                    config.model,
                    config.parameters,
                    config.estimate_cents,
                ):
                    raise Conflict(
                        "Настройки или тариф изменились. Подготовьте новый запрос."
                    )
                uncertain = session.scalar(
                    select(GenerationJob.id)
                    .where(
                        GenerationJob.asset_id == asset.id,
                        GenerationJob.provider != "mock",
                        GenerationJob.status.in_(["running", "unknown"]),
                    )
                    .limit(1)
                )
                if uncertain:
                    raise Conflict(
                        "По сцене есть незавершённый или неоднозначный платный запрос. Сначала проверьте его статус."
                    )
            reserve_job(session, self.settings, job, "image")
            provider = self.provider_factory(job.provider)
            inputs = self._inputs(session, owner, job)
            if project.stage == Stage.SCRIPT_APPROVED:
                project.stage = transition(
                    project.stage, "generate_keyframe", project.paused
                )
            job.status = "running"
            job.started_at = job.started_at or datetime.now(UTC)
            job.confirmed_at = job.confirmed_at or job.started_at
            job.lease_until = datetime.now(UTC) + timedelta(minutes=15)
            job.attempts += 1
            job.lease_token = uuid4().hex
            scene_number = session.get(Scene, asset.scene_id).number
            session.flush()
        external_id = None
        key = None
        try:
            result = provider.generate(
                job.model, job.prompt, inputs, job.parameters, job.id
            )
            external_id = result.request_id
            version_id = uuid4().hex
            key, width, height = self.storage.save_frame(
                job.project_id, scene_number, version_id, result.data
            )
            with self.sessions.begin() as session:
                self._lock(session)
                current = self._job(session, owner, job_id)
                if current.status != "running":
                    raise Conflict("Запрос уже закрыт оператором.")
                version = (
                    session.scalar(
                        select(func.max(AssetVersion.version)).where(
                            AssetVersion.asset_id == current.asset_id
                        )
                    )
                    or 0
                ) + 1
                session.add(
                    AssetVersion(
                        id=version_id,
                        asset_id=current.asset_id,
                        version=version,
                        epoch=current.epoch,
                        invalidated=current.cancel_requested,
                        source_scene_version_id=current.source_scene_version_id,
                        job_id=current.id,
                        parent_version_id=current.base_version_id,
                        storage_key=key,
                        mime_type="image/png",
                        width=width,
                        height=height,
                    )
                )
                if current.lease_token != job.lease_token:
                    raise Conflict("Срок выполнения запроса истёк.")
                current.status = (
                    "cancelled" if current.cancel_requested else "succeeded"
                )
                current.lease_until = None
                current.lease_token = None
                current.external_request_id = external_id
                current.finished_at = datetime.now(UTC)
                if current.provider == "mock":
                    settle_job(session, current, actual=0)
                session.flush()
                return self._job_view(session, current)
        # Any failure after claiming a paid request has to preserve its reservation.
        except Exception as exc:  # noqa: BLE001
            event("image_generation_failed", error_type=type(exc).__name__)
            if isinstance(exc, ImageProviderError):
                external_id = exc.request_id or external_id
                error = str(exc)
                uncertain = exc.uncertain
            else:
                error = "Не удалось сохранить результат генерации."
                uncertain = True
            with self.sessions.begin() as session:
                self._lock(session)
                current = self._job(session, owner, job_id)
                # A database commit may have succeeded despite a lost response. Keep its file.
                if session.scalar(
                    select(AssetVersion.id).where(AssetVersion.job_id == current.id)
                ):
                    return self._job_view(session, current)
                if key:
                    self.storage.delete(key)
                if (
                    current.status == "running"
                    and current.lease_token == job.lease_token
                ):
                    current.lease_until = None
                    current.lease_token = None
                    current.status = (
                        "unknown"
                        if uncertain and current.provider != "mock"
                        else "failed"
                    )
                    current.error = error
                    current.external_request_id = external_id
                    current.finished_at = datetime.now(UTC)
                return self._job_view(session, current)

    def jobs(self, owner, project_id=None):
        with self.sessions() as session:
            project = self._project(session, owner, project_id)
            jobs = session.scalars(
                select(GenerationJob)
                .where(
                    GenerationJob.project_id == project.id,
                    GenerationJob.operation.in_(["generate", "edit"]),
                )
                .order_by(GenerationJob.created_at, GenerationJob.id)
            ).all()
            return [self._job_view(session, job) for job in jobs]

    def close_unknown(self, owner, job_id):
        """Explicit operator reconciliation after checking provider accounting; retain reservation."""
        with self.sessions.begin() as session:
            self._lock(session)
            job = self._job(session, owner, job_id)
            if job.operation not in {"generate", "edit"}:
                raise WorkflowError(
                    "Используйте общее действие reconciliation для запроса медиаматериала."
                )
            if job.status == "running":
                started = job.started_at.replace(tzinfo=UTC)
                if datetime.now(UTC) - started < timedelta(minutes=15):
                    raise Conflict(
                        "Запрос ещё может выполняться. Дождитесь окончания или проверьте его через 15 минут."
                    )
            elif job.status != "unknown":
                raise Conflict(
                    "Закрыть можно только неоднозначный или длительно незавершённый запрос."
                )
            job.status = "abandoned"
            job.finished_at = datetime.now(UTC)
            return self._job_view(session, job)

    def _version_view(self, session, asset, version, number):
        job = session.get(GenerationJob, version.job_id)
        historic = (
            session.scalar(
                select(AssetApproval.id)
                .where(AssetApproval.asset_version_id == version.id)
                .limit(1)
            )
            is not None
        )
        current = version.epoch == asset.epoch and not version.invalidated
        return FrameVersionView(
            id=version.id,
            project_id=asset.project_id,
            version=version.version,
            slot="end" if asset.kind == "keyframe_end" else "start",
            scene_number=number,
            provider=job.provider,
            model=job.model,
            width=version.width,
            height=version.height,
            prompt=job.prompt,
            reference_ids=job.reference_ids,
            parent_version_id=version.parent_version_id,
            current=current,
            approved=current and asset.approved_version == version.version,
            previously_approved=historic,
            created_at=version.created_at,
        )

    def status(self, owner, project_id=None, number=None) -> FrameStatus:
        with self.sessions() as session:
            project = self._project(session, owner, project_id)
            board = self.studio._storyboard(session, project)
            result = []
            for scene in board.scenes:
                if number is not None and number != scene.number:
                    continue
                asset = self._asset(session, scene.scene_id)
                versions = (
                    session.scalars(
                        select(AssetVersion)
                        .where(AssetVersion.asset_id == asset.id)
                        .order_by(AssetVersion.version)
                    ).all()
                    if asset
                    else []
                )
                end_asset = self._asset(session, scene.scene_id, "end")
                end_versions = (
                    session.scalars(
                        select(AssetVersion)
                        .where(AssetVersion.asset_id == end_asset.id)
                        .order_by(AssetVersion.version)
                    ).all()
                    if end_asset
                    else []
                )
                result.append(
                    SceneFrames(
                        scene_number=scene.number,
                        approved_version=asset.approved_version if asset else None,
                        end_approved_version=end_asset.approved_version
                        if end_asset
                        else None,
                        end_versions=[
                            self._version_view(
                                session, end_asset, version, scene.number
                            )
                            for version in end_versions
                        ],
                        versions=[
                            self._version_view(session, asset, version, scene.number)
                            for version in versions
                        ],
                    )
                )
            if not result:
                raise NotFound("Сцена не найдена.")
            return FrameStatus(
                project_id=project.id, stage=project.stage, scenes=result
            )

    def _frame(self, session, owner, version_id):
        version = session.get(AssetVersion, version_id)
        if version is None:
            raise NotFound("Кадр не найден.")
        asset = session.get(Asset, version.asset_id)
        if asset.kind not in {"keyframe", "keyframe_end"}:
            raise NotFound("Кадр не найден.")
        project = self._project(session, owner, asset.project_id)
        return project, asset, version

    def approve(self, owner, version_id, expected=None):
        with self.sessions.begin() as session:
            self._lock(session)
            project, asset, version = self._frame(session, owner, version_id)
            session.refresh(project, with_for_update=True)
            session.refresh(asset)
            if expected is not None and project.row_version != expected:
                raise Conflict("Проект изменился. Обновите статус.")
            transition(project.stage, "approve_keyframe", project.paused)
            if version.epoch != asset.epoch or version.invalidated:
                raise Conflict(
                    "Кадр устарел после изменения сценария. Создайте актуальный вариант."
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
            board = self.studio._storyboard(session, project)
            session.flush()
            project.stage = production_stage(session, project, board)
            scene = session.get(Scene, asset.scene_id)
            session.flush()
            return self._version_view(session, asset, version, scene.number)

    def file(self, owner, version_id, *, preview=False) -> bytes:
        with self.sessions() as session:
            _, _, version = self._frame(session, owner, version_id)
            key = version.storage_key
        content = self.storage.read(key)
        return preview_jpeg(content) if preview else content

    def get_version(self, owner, version_id):
        with self.sessions() as session:
            _, asset, version = self._frame(session, owner, version_id)
            number = session.get(Scene, asset.scene_id).number
            return self._version_view(session, asset, version, number)

    def get_job(self, owner, job_id):
        with self.sessions() as session:
            return self._job_view(session, self._job(session, owner, job_id))

    def restore(
        self, owner, project_id, number, version=None, expected=None, slot="start"
    ):
        with self.sessions() as session:
            project = self._project(session, owner, project_id)
            if expected is not None and project.row_version != expected:
                raise Conflict("Проект изменился. Обновите статус.")
            snapshot = project.row_version
            scene = self._scene(session, project, number)
            asset = self._asset(session, scene.scene_id, slot)
            if asset is None:
                raise NotFound("Для сцены ещё нет кадров.")
            query = select(AssetVersion).where(
                AssetVersion.asset_id == asset.id,
                AssetVersion.epoch == asset.epoch,
                AssetVersion.invalidated.is_(False),
            )
            if version is not None:
                target = session.scalar(query.where(AssetVersion.version == version))
            else:
                target = session.scalar(
                    query.join(
                        AssetApproval, AssetApproval.asset_version_id == AssetVersion.id
                    )
                    .where(AssetVersion.version != asset.approved_version)
                    .order_by(AssetApproval.created_at.desc())
                    .limit(1)
                )
            if target is None:
                raise NotFound(
                    "Подходящая предыдущая версия не найдена. Укажите номер актуального варианта."
                )
            version_id = target.id
        return self.approve(owner, version_id, expected=snapshot)
