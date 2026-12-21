import asyncio
import signal
from datetime import UTC, datetime

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select

from app.config.logging import configure_events, event
from app.config.settings import Settings
from app.models.db import GenerationJob
from app.services.bootstrap import make_studio
from app.services.budget import lock_budget
from app.services.jobs import IMAGE_OPERATIONS, TERMINAL


def pending_notifications(studio, settings):
    with studio.sessions.begin() as session:
        lock_budget(session)
        jobs = session.scalars(
            select(GenerationJob)
            .where(
                GenerationJob.notify_chat_id.is_not(None),
                GenerationJob.status.in_(TERMINAL),
                GenerationJob.notified_at.is_(None),
                GenerationJob.notification_attempts < 5,
            )
            .limit(10)
        ).all()
        pending = []
        for job in jobs:
            if job.notify_chat_id not in settings.telegram_allowed_user_ids:
                continue
            job.notification_attempts += 1
            pending.append((job.notify_chat_id, studio.frames._job_view(session, job)))
        return pending


async def notify(studio, settings, bot):
    for chat_id, job in await asyncio.to_thread(
        pending_notifications, studio, settings
    ):
        keyboard = None
        if job.version_id:
            prefix = (
                "fshow"
                if job.operation in IMAGE_OPERATIONS
                else "rshow"
                if job.operation == "render"
                else "mshow"
            )
            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="Посмотреть результат",
                            callback_data=f"{prefix}:{job.version_id}",
                        )
                    ]
                ]
            )
        try:
            await bot.send_message(
                chat_id,
                f"Запрос {job.operation}, сцена {job.scene_number}: {job.status}.\nID: {job.id}\n{job.error or ''}",
                reply_markup=keyboard,
            )
        except Exception as exc:  # noqa: BLE001 - notification failure never reruns a generation
            event("notification_failed", error_type=type(exc).__name__)
            continue
        with studio.sessions.begin() as session:
            lock_budget(session)
            session.get(GenerationJob, job.id).notified_at = datetime.now(UTC)


async def run():
    configure_events()
    settings = Settings()
    studio = make_studio(settings)
    bot = (
        Bot(token=settings.telegram_bot_token.get_secret_value())
        if settings.telegram_bot_token.get_secret_value()
        else None
    )
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stopped.set)
    try:
        while not stopped.is_set():
            due = []
            try:
                await asyncio.to_thread(studio.jobs.recover)
                due = await asyncio.to_thread(studio.jobs.due)
                outcomes = await asyncio.gather(
                    *(
                        asyncio.to_thread(studio.jobs.execute, owner, identifier)
                        for identifier, owner in due
                    ),
                    return_exceptions=True,
                )
                for outcome in outcomes:
                    if isinstance(outcome, BaseException):
                        event("worker_job_error", error_type=type(outcome).__name__)
                if bot:
                    await notify(studio, settings, bot)
            except Exception as exc:  # noqa: BLE001 - keep the persistent dispatcher available
                event("worker_cycle_error", error_type=type(exc).__name__)
            try:
                await asyncio.wait_for(
                    stopped.wait(), timeout=1 if due else settings.worker_poll_seconds
                )
            except TimeoutError:
                pass
    finally:
        if bot:
            await bot.session.close()


if __name__ == "__main__":
    asyncio.run(run())
