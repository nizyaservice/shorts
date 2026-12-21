from datetime import UTC, datetime

from sqlalchemy import func, select, update

from app.models.db import BudgetLock, CostRecord
from app.models.media import CostView, ImageCosts
from app.workflow.engine import WorkflowError


def lock_budget(session):
    result = session.execute(update(BudgetLock).where(BudgetLock.id == 1).values(id=1))
    if result.rowcount != 1:
        raise WorkflowError(
            "Не инициализирована блокировка бюджета. Проверьте миграции."
        )


def totals(session, project_id, operation=None):
    month = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    amount = func.coalesce(CostRecord.actual_cents, CostRecord.estimate_cents)
    query = select(func.coalesce(func.sum(amount), 0)).where(
        CostRecord.released_at.is_(None)
    )
    if operation:
        query = query.where(CostRecord.operation == operation)
    return (
        session.scalar(query.where(CostRecord.project_id == project_id)),
        session.scalar(query.where(CostRecord.created_at >= month)),
    )


def check_budget(session, settings, project_id, operation, cents, *, reserved=False):
    if not cents:
        return
    delta = 0 if reserved else cents
    if operation == "image":
        project, monthly = totals(session, project_id, "image")
        if (
            project + delta > settings.image_project_budget_cents
            or monthly + delta > settings.image_monthly_budget_cents
        ):
            raise WorkflowError(
                "Оценка генерации превышает бюджет проекта или месячный лимит изображений."
            )
    limits = settings.project_budget_cents, settings.monthly_budget_cents
    if operation != "image" and any(limit is None for limit in limits):
        raise WorkflowError(
            "Настройте PROJECT_BUDGET_CENTS и MONTHLY_BUDGET_CENTS перед платными запросами."
        )
    for used, limit in zip(totals(session, project_id), limits, strict=True):
        if limit is not None and used + delta > limit:
            raise WorkflowError(
                "Операция превышает общий бюджет проекта или месячный лимит."
            )


def reserve_job(session, settings, job, operation):
    existing = session.scalar(select(CostRecord).where(CostRecord.job_id == job.id))
    if existing is not None and existing.released_at is None:
        # A confirmed job may wait across a UTC month boundary. Charge the reservation
        # to its launch month while preserving confirmed_at on the job itself.
        now = datetime.now(UTC)
        if job.started_at is None and (
            existing.created_at.year,
            existing.created_at.month,
        ) != (now.year, now.month):
            existing.created_at = now
            session.flush()
        check_budget(
            session,
            settings,
            job.project_id,
            operation,
            job.estimate_cents,
            reserved=True,
        )
        return existing
    check_budget(session, settings, job.project_id, operation, job.estimate_cents)
    if existing is not None:
        existing.released_at = None
        existing.created_at = datetime.now(UTC)
        return existing
    record = CostRecord(
        project_id=job.project_id,
        job_id=job.id,
        provider=job.provider,
        operation=operation,
        estimate_cents=job.estimate_cents,
    )
    session.add(record)
    session.flush()
    return record


def settle_job(session, job, actual=None, usage=None):
    record = session.scalar(select(CostRecord).where(CostRecord.job_id == job.id))
    if record:
        if actual is not None:
            record.actual_cents = actual
            job.actual_cents = actual
        if usage is not None:
            record.usage = usage


def release_job(session, job):
    record = session.scalar(select(CostRecord).where(CostRecord.job_id == job.id))
    if record:
        record.released_at = datetime.now(UTC)


def image_costs(session, settings, project_id):
    project, month = totals(session, project_id, "image")
    return ImageCosts(
        project_reserved_cents=project,
        month_reserved_cents=month,
        project_budget_cents=settings.image_project_budget_cents,
        monthly_budget_cents=settings.image_monthly_budget_cents,
    )


class Budget:
    def __init__(self, studio, settings):
        self.studio = studio
        self.sessions = studio.sessions
        self.settings = settings

    def costs(self, owner, project_id=None):
        with self.sessions() as session:
            project = self.studio._project(session, owner, project_id)
            project_cents, monthly_cents = totals(session, project.id)
            rows = session.scalars(
                select(CostRecord)
                .where(CostRecord.project_id == project.id)
                .order_by(CostRecord.created_at)
            ).all()
            return CostView(
                project_cents=project_cents,
                monthly_cents=monthly_cents,
                project_limit_cents=self.settings.project_budget_cents,
                monthly_limit_cents=self.settings.monthly_budget_cents,
                records=[
                    {
                        "id": row.id,
                        "job_id": row.job_id,
                        "provider": row.provider,
                        "operation": row.operation,
                        "estimate_cents": row.estimate_cents,
                        "actual_cents": row.actual_cents,
                        "usage": row.usage,
                        "released": row.released_at is not None,
                        "created_at": row.created_at.isoformat(),
                    }
                    for row in rows
                ],
            )

    def reserve_text(self, project_id, operation):
        with self.sessions.begin() as session:
            lock_budget(session)
            cents = self.settings.openai_text_estimate_cents
            if not cents:
                raise WorkflowError(
                    "Настройте OPENAI_TEXT_ESTIMATE_CENTS перед платным текстовым запросом."
                )
            check_budget(session, self.settings, project_id, "text", cents)
            record = CostRecord(
                project_id=project_id,
                provider="openai",
                operation="text",
                estimate_cents=cents,
                usage={"task": operation},
            )
            session.add(record)
            session.flush()
            return record.id

    def text_usage(self, record_id, usage):
        with self.sessions.begin() as session:
            lock_budget(session)
            record = session.get(CostRecord, record_id)
            record.usage = {**(record.usage or {}), **usage}
