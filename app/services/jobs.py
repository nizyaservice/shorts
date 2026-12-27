from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select

from app.models.db import Asset, GenerationJob, Project
from app.services.budget import lock_budget, release_job, reserve_job
from app.workflow.engine import Conflict, WorkflowError, transition

TERMINAL = {"succeeded", "failed", "unknown", "abandoned", "cancelled"}
IMAGE_OPERATIONS = {"generate", "edit"}


class Jobs:
    def __init__(self, studio, settings):
        self.studio = studio
        self.sessions = studio.sessions
        self.settings = settings

    def list(self, owner, project_id=None):
        with self.sessions() as session:
            project = self.studio._project(session, owner, project_id)
            jobs = session.scalars(
                select(GenerationJob)
                .where(GenerationJob.project_id == project.id)
                .order_by(GenerationJob.created_at, GenerationJob.id)
            ).all()
            return [self.studio.frames._job_view(session, job) for job in jobs]

    def get(self, owner, job_id):
        return self.studio.frames.get_job(owner, job_id)

    def confirm(self, owner, job_ids, *, notify=False):
        if not job_ids or len(job_ids) > 100 or len(set(job_ids)) != len(job_ids):
            raise WorkflowError("Выберите от 1 до 100 уникальных запросов.")
        with self.sessions.begin() as session:
            lock_budget(session)
            result = []
            for job_id in job_ids:
                job = self.studio.frames._job(session, owner, job_id)
                if job.status in {"ready", "running", "polling", "succeeded"}:
                    result.append(self.studio.frames._job_view(session, job))
                    continue
                if job.status != "queued":
                    raise Conflict(
                        "Запрос уже завершён или имеет неопределённый исход."
                    )
                project = self.studio._project(session, owner, job.project_id)
                session.refresh(project, with_for_update=True)
                asset = session.get(Asset, job.asset_id)
                if job.epoch != asset.epoch:
                    raise Conflict("Исходный материал устарел.")
                operation = (
                    "image" if job.operation in IMAGE_OPERATIONS else job.operation
                )
                if operation == "image":
                    transition(project.stage, "generate_keyframe", project.paused)
                else:
                    self.studio.production._validate_claim(session, project, job, asset)
                reserve_job(session, self.settings, job, operation)
                job.status = "ready"
                job.confirmed_at = datetime.now(UTC)
                job.next_run_at = job.confirmed_at
                if notify and owner in self.settings.telegram_allowed_user_ids:
                    job.notify_chat_id = owner
                session.flush()
                result.append(self.studio.frames._job_view(session, job))
            return result

    def confirm_batch(self, owner, first_job_id, *, notify=False):
        with self.sessions() as session:
            first = self.studio.frames._job(session, owner, first_job_id)
            if not first.batch_id:
                ids = [first.id]
            else:
                ids = list(
                    session.scalars(
                        select(GenerationJob.id)
                        .where(
                            GenerationJob.project_id == first.project_id,
                            GenerationJob.batch_id == first.batch_id,
                        )
                        .order_by(GenerationJob.created_at, GenerationJob.id)
                    )
                )
        return self.confirm(owner, ids, notify=notify)

    def cancel(self, owner, job_id):
        with self.sessions.begin() as session:
            lock_budget(session)
            job = self.studio.frames._job(session, owner, job_id)
            if job.status in {"queued", "ready"}:
                if job.started_at is None:
                    release_job(session, job)
                job.cancel_requested = True
                job.status = "cancelled"
                job.finished_at = datetime.now(UTC)
                job.next_run_at = None
            elif job.status in {"running", "polling"}:
                job.cancel_requested = True
            elif job.status not in TERMINAL:
                raise Conflict("Запрос нельзя остановить.")
            return self.studio.frames._job_view(session, job)

    def reconcile(self, owner, job_id, checked_provider=False):
        with self.sessions.begin() as session:
            lock_budget(session)
            job = self.studio.frames._job(session, owner, job_id)
            if job.status == "running" and not self._expired(job):
                raise Conflict("Запрос ещё выполняется.")
            if job.status not in {"unknown", "running"}:
                raise Conflict("Запрос не требует reconciliation.")
            if job.provider == "kling" or (
                job.provider == "fal"
                and job.external_request_id
                and not checked_provider
            ):
                job.status = "polling"
                job.next_run_at = datetime.now(UTC)
                job.poll_attempts = 0
                job.finished_at = None
                job.notified_at = None
                job.notification_attempts = 0
                job.lease_token = job.lease_until = None
            elif checked_provider:
                job.status = "abandoned"
                job.finished_at = datetime.now(UTC)
                job.lease_token = job.lease_until = None
            else:
                raise WorkflowError(
                    "У fal.ai отсутствует request_id. Проверьте историю запросов и расходы в кабинете, затем подтвердите проверку."
                    if job.provider == "fal"
                    else "Подтвердите проверку результата и расходов у провайдера."
                )
            return self.studio.frames._job_view(session, job)

    @staticmethod
    def _expired(job):
        now = datetime.now(UTC)
        lease = job.lease_until or (
            job.started_at + timedelta(minutes=15) if job.started_at else now
        )
        return lease.replace(tzinfo=UTC) <= now

    def recover(self):
        with self.sessions.begin() as session:
            lock_budget(session)
            jobs = session.scalars(
                select(GenerationJob).where(GenerationJob.status == "running")
            ).all()
            for job in jobs:
                if not self._expired(job):
                    continue
                job.lease_token = job.lease_until = None
                if job.provider == "kling" or (
                    job.provider == "fal" and job.external_request_id
                ):
                    job.status = "polling"
                    job.next_run_at = datetime.now(UTC)
                elif (
                    job.provider in {"mock", "local"}
                    and job.attempts < self.settings.worker_max_mock_attempts
                    and not job.cancel_requested
                ):
                    job.status = "ready"
                    job.next_run_at = datetime.now(UTC)
                else:
                    job.status = (
                        "unknown"
                        if job.provider not in {"mock", "local"}
                        else "cancelled"
                        if job.cancel_requested
                        else "failed"
                    )
                    job.finished_at = datetime.now(UTC)
                    job.error = "Выполнение прервано. Платный запрос автоматически не повторяется."

    def due(self, limit=None):
        now = datetime.now(UTC)
        with self.sessions() as session:
            rows = session.execute(
                select(GenerationJob.id, Project.owner_id)
                .join(Project, Project.id == GenerationJob.project_id)
                .where(
                    or_(
                        (GenerationJob.status == "ready") & Project.paused.is_(False),
                        (GenerationJob.status == "polling")
                        & or_(
                            GenerationJob.lease_until.is_(None),
                            GenerationJob.lease_until <= now,
                        ),
                    ),
                    or_(
                        GenerationJob.next_run_at.is_(None),
                        GenerationJob.next_run_at <= now,
                    ),
                )
                .order_by(GenerationJob.next_run_at, GenerationJob.created_at)
                .limit(limit or self.settings.worker_concurrency)
            ).all()
            return [(row.id, row.owner_id) for row in rows]

    def execute(self, owner, job_id):
        job = self.get(owner, job_id)
        try:
            if job.status == "polling":
                return self.studio.production.poll(owner, job_id)
            if job.status != "ready":
                return job
            if job.operation in IMAGE_OPERATIONS:
                # Preserve the synchronous entry point but require a confirmed job for worker execution.
                return self.studio.frames.run(owner, job_id)
            if job.operation == "render":
                return self.studio.renders.execute(owner, job_id)
            return self.studio.production.execute(owner, job_id)
        except WorkflowError as exc:
            # Preflight rejection before a remote request: release an untouched reservation.
            with self.sessions.begin() as session:
                lock_budget(session)
                current = self.studio.frames._job(session, owner, job_id)
                project = session.get(Project, current.project_id)
                if current.status == "ready" and not project.paused:
                    current.status = "failed"
                    current.error = str(exc)
                    current.finished_at = datetime.now(UTC)
                    if current.started_at is None:
                        release_job(session, current)
                return self.studio.frames._job_view(session, current)

    def drain_ready(self, owner):
        """Local CLI/demo helper for this owner's free jobs only."""
        self.recover()
        count = 0
        while True:
            with self.sessions() as session:
                ready = session.scalars(
                    select(GenerationJob.id)
                    .join(Project, Project.id == GenerationJob.project_id)
                    .where(
                        Project.owner_id == owner,
                        Project.paused.is_(False),
                        GenerationJob.status == "ready",
                        GenerationJob.provider.in_(["mock", "local"]),
                    )
                ).all()
            if not ready:
                return count
            for identifier in ready:
                self.execute(owner, identifier)
                count += 1
