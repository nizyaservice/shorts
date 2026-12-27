from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import func, select

from app.config.logging import event
from app.models.db import (
    Asset,
    AssetApproval,
    AssetDependency,
    AssetVersion,
    BrandChange,
    BrandProfile,
    GenerationJob,
    Project,
    ProjectMedia,
    Render,
)
from app.models.render import RenderRequest, RenderView
from app.rendering.final import build_final_package
from app.services.branding import check_length, end_card
from app.services.budget import lock_budget, settle_job
from app.workflow.engine import Conflict, NotFound, WorkflowError, transition
from app.workflow.media import (
    approved_asset_version,
    invalidate_dependents,
    production_stage,
    scene_assets,
    selected_version,
)

FILES = {
    "final": ("final.mp4", "video/mp4"),
    "preview": ("preview.mp4", "video/mp4"),
    "subtitles": ("subtitles.srt", "application/x-subrip"),
    "timeline": ("timeline.json", "application/json"),
    "fcpxml": ("timeline.fcpxml", "application/xml"),
    "package": ("resolve-package.zip", "application/zip"),
    "mix": ("media/mix.wav", "audio/wav"),
}


class RenderCancelled(Exception):
    pass


class Renders:
    def __init__(self, studio, settings, storage):
        self.studio = studio
        self.sessions = studio.sessions
        self.settings = settings
        self.storage = storage

    def _options(self, session, project_id):
        latest = session.scalar(
            select(GenerationJob)
            .where(
                GenerationJob.project_id == project_id,
                GenerationJob.operation == "render",
            )
            .order_by(GenerationJob.created_at.desc(), GenerationJob.id.desc())
            .limit(1)
        )
        approved = session.execute(
            select(GenerationJob, AssetApproval.created_at)
            .join(Render, Render.job_id == GenerationJob.id)
            .join(AssetVersion, AssetVersion.id == Render.asset_version_id)
            .join(Asset, Asset.id == AssetVersion.asset_id)
            .join(AssetApproval, AssetApproval.asset_version_id == AssetVersion.id)
            .where(
                Render.project_id == project_id,
                Asset.approved_version == AssetVersion.version,
                Asset.epoch == AssetVersion.epoch,
                AssetVersion.invalidated.is_(False),
            )
            .order_by(AssetApproval.created_at.desc(), AssetApproval.id.desc())
            .limit(1)
        ).first()
        # A restored or newly approved version becomes the starting point for edits.
        if approved and (latest is None or approved[1] >= latest.created_at):
            latest = approved[0]
        return (
            RenderRequest.model_validate(latest.parameters["timeline"]["options"])
            if latest
            else RenderRequest()
        )

    def options(self, owner, project_id=None):
        with self.sessions() as session:
            project = self.studio._project(session, owner, project_id)
            return self._options(session, project.id)

    @staticmethod
    def _select_media(rows, kind, requested, enabled):
        if not enabled:
            return None
        if requested:
            selected = next(
                (row for row in rows if row.id == requested and row.kind == kind), None
            )
            if selected is None:
                raise NotFound(f"Выбранный материал типа {kind} не найден в проекте.")
            return selected
        return next((row for row in reversed(rows) if row.kind == kind), None)

    @staticmethod
    def _effect_entry(row, scene, offset, gain, total):
        if offset >= scene["duration_seconds"]:
            raise WorkflowError(
                f"Звуковой эффект выходит за пределы сцены {scene['number']}."
            )
        start = scene["start_seconds"] + offset
        source_duration = row.details["duration_seconds"]
        return {
            "media_id": row.id,
            "name": row.name,
            "scene_number": scene["number"],
            "offset_seconds": offset,
            "start_seconds": start,
            "duration_seconds": min(source_duration, total - start),
            "source_duration_seconds": source_duration,
            "sample_rate": int(row.details["sample_rate"]),
            "channels": row.details["channels"],
            "gain_db": gain,
        }

    def _plan(self, session, project, board, request):
        assets = scene_assets(session, project.id)
        animatic = selected_version(
            session, assets, board.scenes[0].scene_id, "animatic"
        )
        if not animatic:
            raise WorkflowError("Сначала утвердите актуальный черновой монтаж.")
        timings = {
            item["scene_id"]: item for item in animatic.details["timeline"]["scenes"]
        }
        scenes = []
        inputs = [animatic.id]
        start_frame = 0
        for scene in board.scenes:
            timing = timings.get(scene.scene_id)
            video = selected_version(session, assets, scene.scene_id, "video")
            if not timing or not video:
                raise WorkflowError(
                    f"Сначала утвердите видео и хронометраж сцены {scene.number}."
                )
            frame_count = round(timing["duration"] * 24)
            duration = frame_count / 24
            if (
                not 0 < frame_count
                or (video.details or {}).get("duration_seconds", 0) + 0.05 < duration
            ):
                raise WorkflowError(
                    f"Видео сцены {scene.number} короче согласованной длительности."
                )
            inputs.append(video.id)
            line_items = []
            for line in timing["lines"]:
                audio = selected_version(
                    session, assets, scene.scene_id, f"audio:{line['line']}"
                )
                if not audio or audio.id != line["version_id"]:
                    raise Conflict("Устарел звук согласованного черновика.")
                if not 0 <= line["start"] < duration or line["duration"] <= 0:
                    raise WorkflowError(
                        "Реплика выходит за пределы хронометража сцены."
                    )
                inputs.append(audio.id)
                line_items.append(
                    {
                        "version_id": audio.id,
                        "version": audio.version,
                        "line": line["line"],
                        "character_id": line["character_id"],
                        "text": line["text"],
                        "offset_seconds": line["start"],
                        "start_seconds": start_frame / 24 + line["start"],
                        "duration_seconds": min(
                            line["duration"], duration - line["start"]
                        ),
                        "alignment": (audio.details or {}).get("alignment"),
                        "gain_db": request.voice_gain_db,
                    }
                )
            scenes.append(
                {
                    "number": scene.number,
                    "scene_id": scene.scene_id,
                    "start_frame": start_frame,
                    "frame_count": frame_count,
                    "start_seconds": start_frame / 24,
                    "duration_seconds": duration,
                    "video_version_id": video.id,
                    "video_version": video.version,
                    "dialogues": line_items,
                }
            )
            start_frame += frame_count
        total = start_frame / 24
        if total > 60.05:
            raise WorkflowError("Согласованный таймлайн превышает 60 секунд.")
        rows = session.scalars(
            select(ProjectMedia)
            .where(ProjectMedia.project_id == project.id)
            .order_by(ProjectMedia.created_at, ProjectMedia.id)
        ).all()
        music = self._select_media(
            rows, "music", request.music_id, request.music_enabled
        )
        logo = self._select_media(rows, "logo", request.logo_id, request.logo_enabled)
        effects = []
        warnings = []
        effect_by_id = {row.id: row for row in rows if row.kind == "sfx"}
        scene_by_number = {item["number"]: item for item in scenes}
        for placement in request.effects:
            row = effect_by_id.get(placement.media_id)
            scene = scene_by_number.get(placement.scene_number)
            if row is None or scene is None:
                raise NotFound("Звуковой эффект или сцена отсутствует в проекте.")
            effects.append(
                self._effect_entry(
                    row,
                    scene,
                    placement.offset_seconds,
                    placement.gain_db
                    if placement.gain_db is not None
                    else request.effects_gain_db,
                    total,
                )
            )
        if request.auto_effects:
            # Media labels match storyboard effect names, preserving explicit scene overrides.
            by_name = {
                " ".join(row.name.casefold().split()): row
                for row in effect_by_id.values()
            }
            explicit = {item.scene_number for item in request.effects}
            for scene in board.scenes:
                if scene.number in explicit:
                    continue
                for name in dict.fromkeys(scene.sound_effects):
                    row = by_name.get(" ".join(name.casefold().split()))
                    if row:
                        effects.append(
                            self._effect_entry(
                                row,
                                scene_by_number[scene.number],
                                0.1,
                                request.effects_gain_db,
                                total,
                            )
                        )
                    else:
                        warnings.append(
                            f"Сцена {scene.number}: не найден эффект «{name}»."
                        )
        if request.music_enabled and music is None:
            warnings.append("Фоновая музыка не загружена в проект.")
        if request.logo_enabled and logo is None:
            warnings.append("Логотип не загружен в проект.")
        card = end_card(session, project.owner_id)
        check_length(total, card)
        if card:
            card.update(
                start_frame=start_frame,
                start_seconds=total,
                frame_count=card["duration_seconds"] * 24,
            )
            start_frame += card["frame_count"]
            total = start_frame / 24
            warnings.append(
                f"В конце будет фирменная заставка {card['duration_seconds']} с."
            )
        if total < 45:
            warnings.append("Хронометраж короче целевого диапазона 45–60 секунд.")
        timeline = {
            "project_id": project.id,
            "title": project.title,
            "brand_name": session.get(BrandProfile, project.owner_id).name,
            "end_card": card,
            "storyboard_version": board.version,
            "animatic_version_id": animatic.id,
            "fps": 24,
            "width": 1080,
            "height": 1920,
            "total_frames": start_frame,
            "duration_seconds": total,
            "scenes": scenes,
            "music": {
                "media_id": music.id,
                "name": music.name,
                "gain_db": request.music_gain_db,
            }
            if music
            else None,
            "logo": {"media_id": logo.id, "name": logo.name} if logo else None,
            "effects": effects,
            "options": request.model_dump(),
            "warnings": warnings,
        }
        return timeline, list(dict.fromkeys(inputs))

    def prepare(self, owner, project_id=None, request=None, expected=None):
        with self.sessions.begin() as session:
            lock_budget(session)
            project = self.studio.production._project(
                session, owner, project_id, "generate_render"
            )
            if expected is not None and project.row_version != expected:
                raise Conflict("Проект изменился. Обновите статус.")
            board = self.studio._storyboard(session, project)
            request = request or self._options(session, project.id)
            timeline, inputs = self._plan(session, project, board, request)
            config = {
                "crf": self.settings.final_render_crf,
                "maxrate_kbps": self.settings.final_render_maxrate_kbps,
                "threads": self.settings.final_render_threads,
                "timeout_seconds": self.settings.final_render_timeout_seconds,
            }
            asset = self.studio.production._asset(
                session, project, board.scenes[0].scene_id, "render"
            )
            source = self.studio.frames._scene(session, project, 1)
            job = self.studio.production._job(
                session,
                project,
                source,
                asset,
                "render",
                "local",
                "ffmpeg",
                {"timeline": timeline, "input_version_ids": inputs, "config": config},
                "Финальный монтаж 1080×1920, H.264 + AAC",
                0,
            )
            render = Render(project_id=project.id, job_id=job.id)
            session.add(render)
            session.flush()
            return self.studio.frames._job_view(session, job)

    def _record(self, session, owner, identifier):
        render = session.scalar(
            select(Render).where(
                (Render.id == identifier)
                | (Render.job_id == identifier)
                | (Render.asset_version_id == identifier)
            )
        )
        if render is None:
            raise NotFound("Монтажный результат не найден.")
        project = self.studio._project(session, owner, render.project_id)
        job = session.get(GenerationJob, render.job_id)
        asset = session.get(Asset, job.asset_id)
        version = (
            session.get(AssetVersion, render.asset_version_id)
            if render.asset_version_id
            else None
        )
        return render, project, job, asset, version

    def _view(self, session, render, project, job, asset, version):
        timeline = job.parameters["timeline"]
        current = (
            job.epoch == asset.epoch
            and timeline["storyboard_version"] == project.storyboard_version
            and self.studio.production._dependencies_current(session, job)
            and (
                version is None
                or (not version.invalidated and version.epoch == asset.epoch)
            )
        )
        return RenderView(
            id=render.id,
            project_id=render.project_id,
            job_id=job.id,
            asset_version_id=version.id if version else None,
            version=version.version if version else None,
            status=job.status,
            current=current,
            approved=bool(
                current and version and asset.approved_version == version.version
            ),
            settings=RenderRequest.model_validate(timeline["options"]),
            previously_approved=bool(
                version
                and session.scalar(
                    select(AssetApproval.id)
                    .where(AssetApproval.asset_version_id == version.id)
                    .limit(1)
                )
            ),
            end_card_id=timeline["end_card"]["id"]
            if timeline.get("end_card")
            else None,
            end_card_seconds=timeline["end_card"]["duration_seconds"]
            if timeline.get("end_card")
            else 0,
            warnings=timeline["warnings"],
            music_id=timeline["music"]["media_id"] if timeline["music"] else None,
            logo_id=timeline["logo"]["media_id"] if timeline["logo"] else None,
            effects_count=len(timeline["effects"]),
            metrics=version.details if version else {},
            duration_seconds=timeline["duration_seconds"],
            files=sorted(render.artifacts),
            created_at=render.created_at,
            finished_at=render.finished_at,
        )

    def get(self, owner, identifier):
        with self.sessions() as session:
            return self._view(session, *self._record(session, owner, identifier))

    def list(self, owner, project_id=None):
        with self.sessions() as session:
            project = self.studio._project(session, owner, project_id)
            records = session.scalars(
                select(Render)
                .where(Render.project_id == project.id)
                .order_by(Render.created_at, Render.id)
            ).all()
            return [
                self._view(session, *self._record(session, owner, render.id))
                for render in records
            ]

    def _heartbeat(self, job):
        with self.sessions.begin() as session:
            lock_budget(session)
            current = session.get(GenerationJob, job.id)
            if (
                current.status != "running"
                or current.lease_token != job.lease_token
                or current.cancel_requested
            ):
                raise RenderCancelled("Рендер остановлен.")
            current.lease_until = datetime.now(UTC) + timedelta(
                seconds=max(900, job.parameters["config"]["timeout_seconds"] + 120)
            )

    def _sources(self, job, timeline):
        with self.sessions() as session:
            sources = {}
            for identifier in job.parameters["input_version_ids"]:
                version = session.get(AssetVersion, identifier)
                asset = session.get(Asset, version.asset_id) if version else None
                if asset is None or asset.project_id != job.project_id:
                    raise NotFound("Исходный материал не найден.")
                sources[identifier] = version.storage_key
            if card := timeline.get("end_card"):
                project = session.get(Project, job.project_id)
                record = session.get(BrandChange, card["id"])
                if (
                    not record
                    or record.owner_id != project.owner_id
                    or record.kind != "endcard"
                    or not record.confirmed_at
                    or not record.storage_key
                ):
                    raise NotFound("Конечная заставка недоступна.")
                sources[record.id] = record.storage_key
            attachments = [
                item["media_id"]
                for item in [
                    *timeline["effects"],
                    timeline.get("music"),
                    timeline.get("logo"),
                ]
                if item
            ]
            for identifier in set(attachments):
                row = session.get(ProjectMedia, identifier)
                if row is None or row.project_id != job.project_id:
                    raise NotFound("Исходный звук или логотип не найден в проекте.")
                sources[identifier] = row.storage_key
            return sources

    def _store(self, owner, job, timeline, directory, info):
        version_id = uuid4().hex
        root_key = f"projects/{job.project_id}/renders/{version_id}"
        self.storage.publish_tree(root_key, directory)
        try:
            with self.sessions.begin() as session:
                lock_budget(session)
                row, project, current, asset, _ = self._record(session, owner, job.id)
                if (
                    current.status != "running"
                    or current.lease_token != job.lease_token
                ):
                    raise Conflict("Рендер больше не закреплён за исполнителем.")
                version_number = (
                    session.scalar(
                        select(func.max(AssetVersion.version)).where(
                            AssetVersion.asset_id == asset.id
                        )
                    )
                    or 0
                ) + 1
                stale = (
                    current.cancel_requested
                    or current.epoch != asset.epoch
                    or timeline["storyboard_version"] != project.storyboard_version
                    or not self.studio.production._dependencies_current(
                        session, current
                    )
                )
                artifacts = {
                    name: {
                        "key": f"{root_key}/{filename}",
                        "filename": Path(filename).name,
                        "mime_type": mime,
                        "size": self.storage.size(f"{root_key}/{filename}"),
                    }
                    for name, (filename, mime) in FILES.items()
                }
                version = AssetVersion(
                    id=version_id,
                    asset_id=asset.id,
                    version=version_number,
                    epoch=current.epoch,
                    invalidated=stale,
                    source_scene_version_id=current.source_scene_version_id,
                    job_id=current.id,
                    storage_key=artifacts["final"]["key"],
                    mime_type="video/mp4",
                    width=1080,
                    height=1920,
                    details={
                        **info,
                        "normalization": timeline["normalization"],
                        "duration_seconds": timeline["duration_seconds"],
                    },
                )
                session.add(version)
                session.flush()
                for identifier in current.parameters["input_version_ids"]:
                    session.add(
                        AssetDependency(
                            upstream_version_id=identifier,
                            downstream_version_id=version.id,
                        )
                    )
                row.asset_version_id = version_id
                row.artifacts = artifacts
                row.finished_at = datetime.now(UTC)
                current.status = (
                    "cancelled" if current.cancel_requested else "succeeded"
                )
                current.finished_at = row.finished_at
                current.lease_token = current.lease_until = None
                settle_job(session, current, actual=0)
                session.flush()
                return self.studio.frames._job_view(session, current)
        except Exception:
            # A commit failure can be ambiguous. Delete only an unpublished attempt.
            with self.sessions() as session:
                if session.get(AssetVersion, version_id) is None:
                    self.storage.delete_tree(root_key)
            raise

    def execute(self, owner, job_id):
        job = self.studio.production._claim(owner, job_id)
        if job is None:
            return self.studio.jobs.get(owner, job_id)
        try:
            self._heartbeat(job)
            timeline = deepcopy(job.parameters["timeline"])
            sources = self._sources(job, timeline)
            with TemporaryDirectory(prefix="nizya-final-") as temporary:
                work = Path(temporary) / "work"
                directory = Path(temporary) / "package"
                work.mkdir()
                directory.mkdir()
                info = build_final_package(
                    directory,
                    work,
                    timeline,
                    sources,
                    self.storage,
                    job.parameters["config"],
                    lambda: self._heartbeat(job),
                )
                self._heartbeat(job)
                return self._store(owner, job, timeline, directory, info)
        except RenderCancelled:
            return self.studio.production._update(
                owner, job, "cancelled", error="Рендер отменён.", actual=0
            )
        except WorkflowError as exc:
            return self.studio.production._update(
                owner, job, "failed", error=str(exc), actual=0
            )
        except Exception as exc:  # noqa: BLE001 - preserve persisted state on interrupted local rendering
            event("render_failed", error_type=type(exc).__name__)
            return self.studio.production._update(
                owner,
                job,
                "failed",
                error="Не удалось сформировать монтажный пакет.",
                actual=0,
            )

    def approve(self, owner, identifier, expected=None):
        with self.sessions.begin() as session:
            lock_budget(session)
            row, project, job, asset, version = self._record(session, owner, identifier)
            session.refresh(project, with_for_update=True)
            if expected is not None and project.row_version != expected:
                raise Conflict("Проект изменился. Обновите статус.")
            session.refresh(asset)
            if version:
                session.refresh(version)
            transition(project.stage, "approve_render", project.paused)
            if (
                job.status != "succeeded"
                or version is None
                or not self._view(session, row, project, job, asset, version).current
            ):
                raise Conflict("Рендер не готов или устарел. Создайте новый монтаж.")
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
            board = self.studio._storyboard(session, project)
            project.stage = production_stage(session, project, board)
            return self._view(session, row, project, job, asset, version)

    def artifact(self, owner, identifier, kind):
        with self.sessions() as session:
            row, _, _, _, _ = self._record(session, owner, identifier)
            artifact = row.artifacts.get(kind)
            if not artifact:
                raise NotFound("Файл монтажа не найден.")
            return artifact

    def restore(self, owner, project_id=None, version=None, expected=None):
        with self.sessions() as session:
            project = self.studio._project(session, owner, project_id)
            if expected is not None and project.row_version != expected:
                raise Conflict("Проект изменился. Обновите статус.")
            snapshot = project.row_version
            records = session.scalars(
                select(Render).where(
                    Render.project_id == project.id,
                    Render.asset_version_id.is_not(None),
                )
            ).all()
            if version is not None:
                target = next(
                    (
                        row
                        for row in records
                        if session.get(AssetVersion, row.asset_version_id).version
                        == version
                    ),
                    None,
                )
            else:
                candidates = {
                    row.asset_version_id: row
                    for row in records
                    if (
                        view := self._view(
                            session, *self._record(session, owner, row.id)
                        )
                    ).current
                    and view.previously_approved
                    and not view.approved
                }
                prior = (
                    session.scalar(
                        select(AssetApproval)
                        .where(AssetApproval.asset_version_id.in_(list(candidates)))
                        .order_by(AssetApproval.created_at.desc())
                        .limit(1)
                    )
                    if candidates
                    else None
                )
                target = candidates[prior.asset_version_id] if prior else None
            if target is None:
                raise NotFound("Предыдущая совместимая версия монтажа не найдена.")
            identifier = target.id
        return self.approve(owner, identifier, expected=snapshot)
