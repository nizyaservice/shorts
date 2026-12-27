import asyncio
import json
from io import BytesIO

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.types.input_file import BufferedInputFile
from pydantic import ValidationError

from app.bot.memory import show_note
from app.bot.production import send_media, send_production, video_options
from app.bot.renders import send_inputs, send_render, send_render_file, send_render_list
from app.config.logging import configure_events
from app.config.logging import event as log_event
from app.config.settings import Settings
from app.models.media import (
    AudioRequest,
    FrameChatResult,
    FrameRequest,
    ProductionChatResult,
    VoiceRequest,
)
from app.models.render import RenderChatResult, RenderRequest
from app.models.schemas import ChatResult, ProjectView, StoryboardView
from app.security.auth import telegram_allowed
from app.services.bootstrap import make_studio
from app.services.library import Library
from app.storage.local import MAX_REFERENCE_BYTES, LocalStorage
from app.workflow.engine import WorkflowError

HELP = """Nizya Studio — режиссёрский чат.
/new Название — создать проект
/projects — список и выбор проекта
/status — текущий этап и действия
/concept — концепция
/storyboard [версия] — сценарий
/scene НОМЕР [версия сценария] — детали сцены
/history — история версий и правок
/stop, /resume — пауза и возобновление
/library — паспорта персонажей
/brand — название бренда и финальная заставка
/brand_name Название — предложить название для всех проектов
/endcard 2 — подпись к фото или файлу с заставкой на 2 секунды
/endcard_off — предложить отключение заставки
/remember ТЕКСТ — предложить правило для будущих проектов
/memory — замечания, подтверждение и отключение
/remember_from ID ТЕКСТ — обобщить согласованную правку
/frames [сцена] — ключевые кадры и варианты
/frame_gen НОМЕР [количество 1–4] [mock|openai|gemini] — подготовить вариант
/frame_edit НОМЕР ВЕРСИЯ ТЕКСТ — редактировать кадр
/frame_jobs — запросы генерации и повторный просмотр результатов
/frame_reconcile ID ПРОВЕРЕНО — закрыть неоднозначный запрос после проверки у провайдера
/image_costs — оценка расходов на кадры
/production — озвучка, черновик, видеофрагменты
/audio_gen [сцена] [реплика] — подготовить озвучку
/animatic — подготовить черновой монтаж
/video_gen [сцена] [end] [fal|mock] [секунды] [audio|silent] — подготовить видеофрагмент
/voice_set ПЕРСОНАЖ VOICE_ID ПОДТВЕРЖДАЮ — закрепить голос
/jobs — постоянная очередь
/job_reconcile ID [ПРОВЕРЕНО] — проверить неоднозначный запрос
/costs — общий бюджет
/render [JSON] — подготовить финальный монтаж
/renders — история финального монтажа и скачивание пакета
/montage_media — музыка, эффекты и логотипы проекта
Загрузите файл с подписью /music Название, /sfx Название или /logo Название.
Отправьте идею обычным текстом. После согласования концепции выберите «Следующий этап». Правки: «Переделай третью сцену. Низя удивлена».
Референс: отправьте фото или файл с подписью /reference nizya или /reference mozhna; подтвердите добавление кнопкой.
"""


class AccessMiddleware(BaseMiddleware):
    def __init__(self, settings):
        self.settings = settings

    async def __call__(self, handler, event, data):
        message = event.message if isinstance(event, CallbackQuery) else event
        user = event.from_user
        if not message or not telegram_allowed(
            self.settings, user.id if user else None, message.chat.type
        ):
            if isinstance(event, CallbackQuery):
                await event.answer("Доступ запрещён", show_alert=True)
            elif isinstance(event, Message) and event.chat.type == "private":
                await event.answer("Доступ запрещён")
            log_event("telegram_access_denied")
            return None
        try:
            result = await handler(event, data)
            log_event("telegram_update_processed", update_type=type(event).__name__)
            return result
        except WorkflowError as exc:
            log_event("telegram_workflow_rejected", error_type=type(exc).__name__)
            if isinstance(event, CallbackQuery):
                await message.answer(str(exc))
            else:
                await event.answer(str(exc))


def button(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


def markup(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[list(row) for row in rows])


def project_keyboard(project: ProjectView):
    pid = project.id
    if project.paused:
        return markup([button("Возобновить", f"resume:{pid}")])
    rows = []
    if project.stage == "concept_review":
        rows.append(
            [
                button("Утвердить", f"ac:{pid}:{project.concept_version}"),
                button("Переделать", f"edit:{pid}"),
            ]
        )
    elif project.stage == "script_pending":
        rows.append([button("Следующий этап", f"next:{pid}:{project.row_version}")])
    elif project.stage == "script_review":
        rows.append(
            [
                button("Утвердить", f"as:{pid}:{project.storyboard_version}"),
                button("Переделать", f"edit:{pid}"),
            ]
        )
    elif project.stage in {
        "script_approved",
        "keyframes_review",
        "keyframes_approved",
        "audio_review",
        "animatic_review",
        "animatic_approved",
        "video_review",
        "video_approved",
        "render_review",
        "final_approved",
    }:
        rows.append([button("Ключевые кадры", f"frames:{pid}")])
        if project.stage not in {"script_approved", "keyframes_review"}:
            rows.append([button("Озвучка и видео", f"production:{pid}")])
        if project.stage in {"video_approved", "render_review", "final_approved"}:
            rows.append([button("Финальный монтаж", f"renders:{pid}")])
    rows.append([button("Остановить генерацию", f"stop:{pid}")])
    return markup(*rows)


def project_text(project):
    return f"{project.title}\nID: {project.id}\nЭтап: {project.stage}\nПауза: {'да' if project.paused else 'нет'}\nКонцепция v{project.concept_version}, сценарий v{project.storyboard_version}"


async def send_json(message, title, payload):
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode()
    await message.answer_document(BufferedInputFile(encoded, filename=title + ".json"))


async def send_text(message, text, keyboard=None):
    while len(text) > 3500:
        split = text.rfind("\n", 0, 3500)
        split = split if split > 0 else 3500
        await message.answer(text[:split])
        text = text[split:].lstrip("\n")
    await message.answer(text or "—", reply_markup=keyboard)


async def send_storyboard(message, storyboard: StoryboardView):
    lines = [
        f"Сценарий v{storyboard.version} · {storyboard.duration_seconds} сек. · {'утверждён' if storyboard.approved else 'на согласовании'}"
    ]
    for scene in storyboard.scenes:
        lines.append(
            f"\n{scene.number}. {scene.duration_seconds} сек. (v{scene.version})\n{scene.action}\n{scene.camera}"
        )
        lines.extend(f"{line.character_id}: {line.text}" for line in scene.dialogues)
    await send_text(message, "\n".join(lines))
    await send_json(
        message, f"storyboard-v{storyboard.version}", storyboard.model_dump()
    )


async def send_jobs(message, jobs, *, allow_batch=False):
    batches = {}
    for job in jobs:
        if job.batch_id:
            batches.setdefault(job.batch_id, []).append(job)
    for batch in batches.values():
        if (
            allow_batch
            and len(batch) > 1
            and all(job.status == "queued" for job in batch)
        ):
            cents = sum(job.estimate_cents for job in batch)
            await message.answer(
                f"Пакет: {len(batch)} запросов, оценка {cents / 100:.2f} USD",
                reply_markup=markup(
                    [button("Подтвердить весь пакет", f"jbatch:{batch[0].id}")]
                ),
            )
    for job in jobs:
        label = f"Сцена {job.scene_number} · {job.asset_kind} · {job.provider} · {job.model} · {job.operation}\nID: {job.id}\nОценка: {job.estimate_cents / 100:.2f} USD · {job.status}"
        if job.video_settings:
            video = job.video_settings
            label += f"\n{video['duration']} с · звук: {'да' if video['generate_audio'] else 'нет'} · конечный кадр: {'да' if video['use_end_frame'] else 'нет'}"
            if "cfg_scale" in video:
                label += f" · CFG {video['cfg_scale']}"
            label += f"\nИсключить: {video['negative_prompt'][:300]}"
        if job.external_request_id and job.provider == "fal":
            label += f"\nfal request_id: {job.external_request_id}"
        if job.error:
            label += f"\n{job.error}"
        rows = []
        if job.status == "queued":
            rows.append(
                [
                    button("Подтвердить генерацию", f"frun:{job.id}"),
                    button("Отменить", f"jcancel:{job.id}"),
                ]
            )
        elif job.status in {"ready", "running", "polling"}:
            rows.append([button("Отменить", f"jcancel:{job.id}")])
        elif job.status == "unknown" and job.provider in {"fal", "kling"}:
            if job.provider == "fal" and not job.external_request_id:
                label += f"\nПроверьте расходы и историю fal.ai. После проверки: /job_reconcile {job.id} ПРОВЕРЕНО"
            else:
                rows.append(
                    [button(f"Проверить {job.provider}", f"jreconcile:{job.id}")]
                )
        elif job.version_id:
            prefix = (
                "fshow"
                if job.operation in {"generate", "edit"}
                else "rshow"
                if job.operation == "render"
                else "mshow"
            )
            rows.append([button("Посмотреть результат", f"{prefix}:{job.version_id}")])
        await message.answer(label, reply_markup=markup(*rows) if rows else None)


async def send_frames(message, status, *, scene_detail=False):
    approved = sum(item.approved_version is not None for item in status.scenes)
    await message.answer(
        f"Ключевые кадры · {status.stage} · утверждено {approved}/{len(status.scenes)}"
    )
    for scene in status.scenes:
        current = [version for version in scene.versions if version.current]
        label = (
            f"Сцена {scene.scene_number} · утверждён v{scene.approved_version}"
            if scene.approved_version
            else f"Сцена {scene.scene_number} · ожидает утверждения"
        )
        label += f" · вариантов {len(current)}"
        pid = status.project_id
        rows = [
            [
                button("1 вариант", f"fgen:{pid}:{scene.scene_number}:1"),
                button("2 варианта", f"fgen:{pid}:{scene.scene_number}:2"),
            ]
        ]
        if scene_detail:
            rows.append([button("Конечный кадр", f"fend:{pid}:{scene.scene_number}")])
            for version in scene.versions[-20:] + scene.end_versions[-10:]:
                flag = (
                    "утверждён"
                    if version.approved
                    else "актуален"
                    if version.current
                    else "устарел"
                )
                rows.append(
                    [
                        button(
                            f"{'конец ' if version.slot == 'end' else ''}v{version.version} · {flag}",
                            f"fshow:{version.id}",
                        )
                    ]
                )
            if any(
                version.current and version.previously_approved and not version.approved
                for version in scene.versions
            ):
                rows.append(
                    [
                        button(
                            "Предыдущая утверждённая версия",
                            f"frestore:{pid}:{scene.scene_number}",
                        )
                    ]
                )
        else:
            rows.append([button("Все варианты", f"fscene:{pid}:{scene.scene_number}")])
        await message.answer(label, reply_markup=markup(*rows))


async def send_frame(message, service, owner, version):
    preview = await asyncio.to_thread(service.file, owner, version.id, preview=True)
    label = f"Сцена {version.scene_number} · {'конечный ' if version.slot == 'end' else ''}кадр v{version.version} · {version.width}×{version.height} · {version.provider}"
    label += (
        "\nУтверждён"
        if version.approved
        else "\nНа согласовании"
        if version.current
        else "\nУстаревший вариант"
    )
    rows = [
        [
            button("Переделать", f"fedit:{version.id}"),
            button("Оригинал PNG", f"ffile:{version.id}"),
        ]
    ]
    if version.current and not version.approved:
        rows.insert(0, [button("Утвердить", f"fapprove:{version.id}")])
    await message.answer_photo(
        BufferedInputFile(
            preview, filename=f"scene-{version.scene_number}-v{version.version}.jpg"
        ),
        caption=label,
        reply_markup=markup(*rows),
    )


async def send_result(message, result: ChatResult, frames_service=None):
    if result.note:
        await show_note(message, result.note)
        return
    if result.approved_revisions:
        await message.answer(
            "Сохранить замечание для будущих роликов? Выберите правку и проверьте текст.",
            reply_markup=markup(
                *[
                    [
                        button(
                            f"Сцена {number} · запомнить правку",
                            f"noterev:{identifier}",
                        )
                    ]
                    for number, identifier in result.approved_revisions.items()
                ]
            ),
        )
    if result.concept:
        concept = result.concept
        await send_text(
            message,
            f"Концепция v{result.project.concept_version}\n{concept.title}\nХук: {concept.hook}\nСюжет: {concept.plot}\nДлительность: {concept.duration_seconds} сек.\nПерсонажи: {', '.join(concept.characters)}\nБренд: {concept.brand_integration}",
        )
    if result.storyboard:
        await send_storyboard(message, result.storyboard)
    if isinstance(result, FrameChatResult):
        if result.jobs:
            await send_jobs(message, result.jobs, allow_batch=True)
        if result.frames:
            await send_frames(
                message, result.frames, scene_detail=len(result.frames.scenes) == 1
            )
        if result.frame and frames_service:
            await send_frame(
                message, frames_service, message.from_user.id, result.frame
            )
    if isinstance(result, ProductionChatResult):
        if result.jobs:
            await send_jobs(message, result.jobs, allow_batch=True)
        if result.media:
            await send_production(message, result.media)
    if isinstance(result, RenderChatResult):
        if result.jobs:
            await send_jobs(message, result.jobs)
        await send_render_list(message, result.project.id, result.renders)
    await send_text(message, result.message, project_keyboard(result.project))


def make_router(settings, studio, library):
    router = Router()
    router.message.outer_middleware(AccessMiddleware(settings))
    router.callback_query.outer_middleware(AccessMiddleware(settings))

    @router.message(Command("start", "help"))
    async def help_command(message: Message):
        data = await asyncio.to_thread(library.get, message.from_user.id)
        await message.answer(HELP.replace("Nizya Studio", data["brand"]["name"], 1))

    @router.message(Command("new"))
    async def new(message: Message, command: CommandObject):
        if not command.args:
            await message.answer("Используйте /new Название проекта")
            return
        project = await asyncio.to_thread(
            studio.create_project, message.from_user.id, command.args
        )
        await message.answer(
            f"Проект «{project.title}» создан. Отправьте идею обычным текстом."
        )

    @router.message(Command("projects"))
    async def projects(message: Message):
        items = await asyncio.to_thread(studio.list_projects, message.from_user.id)
        if not items:
            await message.answer("Проектов пока нет. Используйте /new Название.")
            return
        for offset in range(0, len(items), 20):
            await message.answer(
                "Выберите проект",
                reply_markup=markup(
                    *[
                        [button(f"{p.title[:40]} · {p.stage}", f"select:{p.id}")]
                        for p in items[offset : offset + 20]
                    ]
                ),
            )

    @router.message(Command("status"))
    async def status(message: Message):
        project = await asyncio.to_thread(
            studio.get_project_status, message.from_user.id
        )
        await message.answer(
            project_text(project), reply_markup=project_keyboard(project)
        )

    @router.message(Command("stop", "resume"))
    async def pause(message: Message, command: CommandObject):
        project = await asyncio.to_thread(
            studio.pause, message.from_user.id, None, command.command == "stop"
        )
        await message.answer(
            project_text(project), reply_markup=project_keyboard(project)
        )

    @router.message(Command("concept"))
    async def concept(message: Message):
        project = await asyncio.to_thread(
            studio.get_project_status, message.from_user.id
        )
        result = await asyncio.to_thread(
            studio.get_concept, message.from_user.id, project.id
        )
        await send_result(
            message,
            ChatResult(message="Текущая концепция", project=project, concept=result),
        )

    @router.message(Command("storyboard", "scene"))
    async def storyboard(message: Message, command: CommandObject):
        try:
            args = [int(value) for value in (command.args or "").split()]
            if (
                command.command == "scene"
                and len(args) not in {1, 2}
                or command.command == "storyboard"
                and len(args) > 1
            ):
                raise ValueError
        except ValueError:
            await message.answer("/storyboard [версия] или /scene НОМЕР [версия]")
            return
        project = await asyncio.to_thread(
            studio.get_project_status, message.from_user.id
        )
        version = (
            args[-1]
            if (command.command == "storyboard" and args) or len(args) == 2
            else None
        )
        board = await asyncio.to_thread(
            studio.get_storyboard, message.from_user.id, project.id, version
        )
        if command.command == "storyboard":
            await send_storyboard(message, board)
            if board.version == project.storyboard_version:
                await message.answer("Действия", reply_markup=project_keyboard(project))
        else:
            scene = next(
                (scene for scene in board.scenes if scene.number == args[0]), None
            )
            if scene is None:
                raise WorkflowError("Сцена не найдена.")
            await send_text(
                message, json.dumps(scene.model_dump(), ensure_ascii=False, indent=2)
            )
            if (
                board.version == project.storyboard_version
                and scene.version > 1
                and not project.paused
            ):
                await message.answer(
                    "Варианты сцены",
                    reply_markup=markup(
                        [
                            button(
                                "Предыдущая версия",
                                f"prev:{project.id}:{scene.number}:{project.row_version}",
                            )
                        ]
                    ),
                )

    @router.message(Command("history"))
    async def history(message: Message):
        result = await asyncio.to_thread(studio.history, message.from_user.id)
        await send_json(message, "history", result)
        await message.answer(
            "Сравнить сценарии: /storyboard 1, /storyboard 2. Сравнить сцены: /scene 3 1, /scene 3 2."
        )

    @router.message(Command("remember", "remember_from"))
    async def remember(message: Message, command: CommandObject):
        text = command.args or ""
        revision_id = None
        if command.command == "remember_from":
            revision_id, _, text = text.partition(" ")
            if not revision_id or not text.strip():
                raise WorkflowError("Используйте /remember_from ID ТЕКСТ")
        note = await asyncio.to_thread(
            studio.memory.propose,
            message.from_user.id,
            text=text,
            revision_id=revision_id,
        )
        await show_note(message, note)

    @router.message(Command("memory"))
    async def memory(message: Message, command: CommandObject):
        notes = await asyncio.to_thread(studio.memory.history, message.from_user.id)
        try:
            page = int(command.args or 1)
        except ValueError as exc:
            raise WorkflowError("Укажите номер страницы /memory 1") from exc
        if page < 1 or page > max(1, (len(notes) + 6) // 7):
            raise WorkflowError("Страница отсутствует. Откройте /memory.")
        if not notes:
            await message.answer("Замечаний пока нет. Используйте /remember ТЕКСТ.")
        for note in notes[(page - 1) * 7 : page * 7]:
            await show_note(message, note)
        if page * 7 < len(notes):
            await message.answer(f"Далее /memory {page + 1}")

    async def brand_review(message, change):
        if change["kind"] == "name":
            title = f"Установить название бренда «{change['name']}» для всех проектов?"
        elif change["duration_seconds"]:
            title = f"Добавлять этот кадр на {change['duration_seconds']} с в конец каждого нового монтажа всех проектов? Изображение войдёт целиком, соотношение сторон сохранится."
        else:
            title = "Отключить финальную заставку для всех новых монтажей?"
        await message.reply(
            title,
            reply_markup=markup(
                [button("Подтвердить для всех проектов", f"brandok:{change['id']}")]
            ),
        )

    @router.message(Command("brand"))
    async def brand_info(message: Message):
        owner = message.from_user.id
        data = await asyncio.to_thread(library.get, owner)
        brand = data["brand"]
        await message.answer(
            f"Бренд: {brand['name']}\nДля сюжета доступно {brand['max_story_seconds']} с.\n/brand_name Название — изменить бренд. Пришлите файл с подписью /endcard 2 для заставки. Отключение: /endcard_off"
        )
        if card := brand["end_card"]:
            data = await asyncio.to_thread(studio.branding.image, owner, card["id"])
            await message.answer_document(
                BufferedInputFile(data, filename="end-card.png"),
                caption=f"Заставка · {card['duration_seconds']} с",
            )

    @router.message(F.text, Command("brand_name", "endcard_off", "endcard"))
    async def brand_setting(message: Message, command: CommandObject):
        owner = message.from_user.id
        if command.command == "endcard":
            await message.answer(
                "Прикрепите готовое изображение Низи с логотипом и добавьте подпись /endcard 2 (1–5 с)."
            )
            return
        if command.command == "brand_name":
            change = await asyncio.to_thread(
                studio.branding.rename, owner, command.args or ""
            )
        else:
            change = await asyncio.to_thread(studio.branding.remove, owner)
        await brand_review(message, change)

    @router.message(Command("library"))
    async def show_library(message: Message):
        await send_json(
            message,
            "library",
            await asyncio.to_thread(library.get, message.from_user.id),
        )

    @router.message(Command("frames"))
    async def frames_command(message: Message, command: CommandObject):
        try:
            number = int(command.args) if command.args else None
        except ValueError:
            await message.answer("/frames [номер сцены]")
            return
        status = await asyncio.to_thread(
            studio.frames.status, message.from_user.id, None, number
        )
        await send_frames(message, status, scene_detail=number is not None)

    @router.message(Command("frame_gen", "frame_edit"))
    async def prepare_frame(message: Message, command: CommandObject):
        try:
            parts = (command.args or "").split(maxsplit=2)
            number = int(parts[0])
            if command.command == "frame_edit":
                instruction = parts[2]
                slot = "end" if instruction.startswith("end ") else "start"
                request = FrameRequest(
                    base_version=int(parts[1]),
                    instruction=instruction[4:] if slot == "end" else instruction,
                    slot=slot,
                )
            else:
                request = FrameRequest(
                    variants=int(parts[1]) if len(parts) > 1 else 1,
                    provider=parts[2] if len(parts) > 2 else None,
                )
        except (ValueError, IndexError, ValidationError):
            await message.answer(
                "/frame_gen НОМЕР [количество] [провайдер] или /frame_edit НОМЕР ВЕРСИЯ ТЕКСТ"
            )
            return
        await send_jobs(
            message,
            await asyncio.to_thread(
                studio.frames.prepare, message.from_user.id, None, number, request
            ),
        )

    @router.message(Command("frame_jobs"))
    async def frame_jobs(message: Message):
        jobs = await asyncio.to_thread(studio.frames.jobs, message.from_user.id)
        if not jobs:
            await message.answer("Запросов генерации пока нет.")
            return
        await send_jobs(message, jobs[-20:])
        if len(jobs) > 20:
            await message.answer(
                "Показаны последние 20 запросов. Полная история доступна через API и CLI."
            )

    @router.message(Command("frame_reconcile"))
    async def frame_reconcile(message: Message, command: CommandObject):
        parts = (command.args or "").split()
        if len(parts) != 2 or parts[1] != "ПРОВЕРЕНО":
            await message.answer(
                "После проверки у провайдера: /frame_reconcile ID ПРОВЕРЕНО. Оценка останется учтённой в бюджете."
            )
            return
        await send_jobs(
            message,
            [
                await asyncio.to_thread(
                    studio.frames.close_unknown, message.from_user.id, parts[0]
                )
            ],
        )

    @router.message(Command("image_costs"))
    async def image_costs(message: Message):
        costs = await asyncio.to_thread(studio.frames.costs, message.from_user.id)
        await message.answer(
            f"Резерв проекта: {costs.project_reserved_cents / 100:.2f} / {costs.project_budget_cents / 100:.2f} USD\nРезерв месяца: {costs.month_reserved_cents / 100:.2f} / {costs.monthly_budget_cents / 100:.2f} USD"
        )

    @router.message(Command("production"))
    async def production_command(message: Message):
        await send_production(
            message,
            await asyncio.to_thread(studio.production.status, message.from_user.id),
        )

    @router.message(Command("audio_gen", "video_gen", "animatic"))
    async def production_prepare(message: Message, command: CommandObject):
        owner = message.from_user.id
        try:
            args = (
                (command.args or "").split(maxsplit=1)
                if command.command == "video_gen"
                else (command.args or "").split()
            )
            if command.command == "animatic":
                jobs = [
                    await asyncio.to_thread(studio.production.prepare_animatic, owner)
                ]
            elif command.command == "audio_gen":
                number = int(args[0]) if args else None
                line = int(args[1]) if len(args) > 1 else None
                jobs = await asyncio.to_thread(
                    studio.production.prepare_audio,
                    owner,
                    None,
                    number,
                    AudioRequest(line=line),
                )
            else:
                number = int(args[0]) if args else None
                jobs = await asyncio.to_thread(
                    studio.production.prepare_video,
                    owner,
                    None,
                    number,
                    video_options(
                        args[1:]
                        if len(args) < 2 or args[1].startswith("{")
                        else args[1].split()
                    ),
                )
        except (ValueError, ValidationError):
            await message.answer(
                "/audio_gen [сцена] [реплика], /animatic, /video_gen [сцена] [end] [fal|mock] [секунды] [audio|silent]"
            )
            return
        if not jobs:
            await message.answer("Все нужные материалы уже утверждены.")
        await send_jobs(message, jobs, allow_batch=True)

    @router.message(Command("jobs"))
    async def jobs_command(message: Message):
        jobs = await asyncio.to_thread(studio.jobs.list, message.from_user.id)
        await send_jobs(message, jobs[-30:])
        if not jobs:
            await message.answer("Очередь пуста.")

    @router.message(Command("job_reconcile"))
    async def reconcile_job(message: Message, command: CommandObject):
        parts = (command.args or "").split()
        if not parts or len(parts) > 2:
            await message.answer("/job_reconcile ID [ПРОВЕРЕНО]")
            return
        job = await asyncio.to_thread(
            studio.jobs.reconcile,
            message.from_user.id,
            parts[0],
            len(parts) == 2 and parts[1] == "ПРОВЕРЕНО",
        )
        await send_jobs(message, [job])

    @router.message(Command("costs"))
    async def costs_command(message: Message):
        costs = await asyncio.to_thread(studio.budget.costs, message.from_user.id)
        await message.answer(
            f"Оценка проекта: {costs.project_cents / 100:.2f} USD\nМесяц: {costs.monthly_cents / 100:.2f} USD\nЛимиты в центах: {costs.project_limit_cents}, {costs.monthly_limit_cents}"
        )

    @router.message(Command("voice_set"))
    async def set_voice(message: Message, command: CommandObject):
        args = (command.args or "").split()
        if len(args) != 3 or args[2] != "ПОДТВЕРЖДАЮ":
            await message.answer(
                "Изменение постоянного паспорта: /voice_set nizya VOICE_ID ПОДТВЕРЖДАЮ"
            )
            return
        try:
            request = VoiceRequest(voice_id=args[1], confirmed=True)
        except ValidationError:
            await message.answer("Некорректный voice_id.")
            return
        await asyncio.to_thread(
            library.set_voice, message.from_user.id, args[0], request
        )
        await message.answer("Голос персонажа утверждён в постоянной библиотеке.")

    @router.message(Command("render"))
    async def render_command(message: Message, command: CommandObject):
        owner = message.from_user.id
        request = None
        if command.args:
            try:
                current = await asyncio.to_thread(studio.renders.options, owner)
                update = json.loads(command.args)
                if not isinstance(update, dict):
                    raise TypeError
                request = RenderRequest.model_validate(
                    {**current.model_dump(), **update}
                )
            except (TypeError, ValueError, ValidationError):
                await message.answer(
                    'Укажите параметры JSON, например /render {"music_gain_db":-28,"burn_subtitles":true}'
                )
                return
        job = await asyncio.to_thread(studio.renders.prepare, owner, None, request)
        await send_render(message, studio, owner, job.id, preview=False)

    @router.message(Command("renders"))
    async def renders_command(message: Message):
        owner = message.from_user.id
        project = await asyncio.to_thread(studio.get_project_status, owner)
        await send_render_list(
            message,
            project.id,
            await asyncio.to_thread(studio.renders.list, owner, project.id),
        )

    @router.message(Command("montage_media"))
    async def montage_media_command(message: Message):
        await send_inputs(message, studio, message.from_user.id)

    @router.message(F.photo | F.document | F.audio)
    async def reference(message: Message, bot: Bot):
        raw_caption = (message.caption or "").split(maxsplit=1)
        if raw_caption and raw_caption[0] == "/endcard":
            args = raw_caption[1] if len(raw_caption) > 1 else "2"
            if args not in {"1", "2", "3", "4", "5"}:
                raise WorkflowError(
                    "Подпись к изображению: /endcard 2 (от 1 до 5 секунд)."
                )
            file = message.document or (message.photo[-1] if message.photo else None)
            if (
                not file
                or file.file_size is None
                or file.file_size > MAX_REFERENCE_BYTES
            ):
                raise WorkflowError("Выберите изображение до 10 МБ.")
            target = BytesIO()
            await bot.download(file.file_id, destination=target)
            change = await asyncio.to_thread(
                studio.branding.upload,
                message.from_user.id,
                target.getvalue(),
                int(args),
            )
            await brand_review(message, change)
            return
        if raw_caption and raw_caption[0] in {"/music", "/sfx", "/logo"}:
            owner = message.from_user.id
            project = await asyncio.to_thread(studio.get_project_status, owner)
            kind = raw_caption[0][1:]
            name = raw_caption[1] if len(raw_caption) > 1 else kind
            file = (
                message.document
                or message.audio
                or (message.photo[-1] if message.photo else None)
            )
            if not file or file.file_size is None or file.file_size > 20 * 1024 * 1024:
                raise WorkflowError(
                    "Telegram: файл должен быть не более 20 МБ. Для больших файлов используйте CLI/API."
                )
            target = BytesIO()
            await bot.download(file.file_id, destination=target)
            item = await asyncio.to_thread(
                studio.project_media.upload,
                owner,
                project.id,
                kind,
                name,
                target.getvalue(),
            )
            await message.answer(
                f"Исходник добавлен: {item.name} ({item.kind}). ID: {item.id}"
            )
            return
        caption = (message.caption or "").split()
        if (
            len(caption) != 2
            or caption[0] != "/reference"
            or caption[1] not in {"nizya", "mozhna"}
        ):
            await message.answer(
                "Отправьте изображение с подписью /reference nizya или /reference mozhna"
            )
            return
        file = message.document or (message.photo[-1] if message.photo else None)
        if (
            file is None
            or file.file_size is None
            or file.file_size > MAX_REFERENCE_BYTES
        ):
            raise WorkflowError("Файл должен быть не более 10 МБ.")
        target = BytesIO()
        await bot.download(file.file_id, destination=target)
        ref = await asyncio.to_thread(
            library.upload_reference,
            message.from_user.id,
            caption[1],
            target.getvalue(),
        )
        await message.answer(
            "Референс загружен. Подтвердите его добавление в постоянную библиотеку.",
            reply_markup=markup([button("Утвердить референс", f"ref:{ref}")]),
        )

    @router.callback_query(F.data)
    async def callbacks(query: CallbackQuery):
        await query.answer()
        if not isinstance(query.message, Message):
            return
        message = query.message
        parts = query.data.split(":")
        action, owner = parts[0], query.from_user.id
        if len(parts) < 2:
            return
        pid = parts[1]
        try:
            if action == "select" and len(parts) == 2:
                project = await asyncio.to_thread(studio.select_project, owner, pid)
                await message.answer(
                    project_text(project), reply_markup=project_keyboard(project)
                )
            elif action in {"ac", "as"} and len(parts) == 3:
                result = await asyncio.to_thread(
                    studio.approve_stage,
                    owner,
                    pid,
                    "concept" if action == "ac" else "script",
                    int(parts[2]),
                )
                await send_result(message, result)
            elif action == "next" and len(parts) == 3:
                await message.answer("Создаю сценарий…")
                await send_result(
                    message,
                    await asyncio.to_thread(
                        studio.generate_storyboard, owner, pid, int(parts[2])
                    ),
                )
            elif action in {"stop", "resume"} and len(parts) == 2:
                project = await asyncio.to_thread(
                    studio.pause, owner, pid, action == "stop"
                )
                await message.answer(
                    project_text(project), reply_markup=project_keyboard(project)
                )
            elif action == "edit" and len(parts) == 2:
                project = await asyncio.to_thread(studio.select_project, owner, pid)
                await message.answer(
                    f"Проект «{project.title}» активен. Напишите правку, для сценария укажите номер сцены."
                )
            elif action == "prev" and len(parts) == 4:
                result = await asyncio.to_thread(
                    studio.restore_scene, owner, pid, int(parts[2]), None, int(parts[3])
                )
                await send_result(message, result)
            elif action == "frames" and len(parts) == 2:
                await send_frames(
                    message, await asyncio.to_thread(studio.frames.status, owner, pid)
                )
            elif action == "fscene" and len(parts) == 3:
                await send_frames(
                    message,
                    await asyncio.to_thread(
                        studio.frames.status, owner, pid, int(parts[2])
                    ),
                    scene_detail=True,
                )
            elif action == "fgen" and len(parts) == 4:
                request = FrameRequest(variants=int(parts[3]))
                await send_jobs(
                    message,
                    await asyncio.to_thread(
                        studio.frames.prepare, owner, pid, int(parts[2]), request
                    ),
                )
            elif action == "fend" and len(parts) == 3:
                await send_jobs(
                    message,
                    await asyncio.to_thread(
                        studio.frames.prepare,
                        owner,
                        pid,
                        int(parts[2]),
                        FrameRequest(slot="end"),
                    ),
                )
            elif action == "renders" and len(parts) == 2:
                await send_render_list(
                    message,
                    pid,
                    await asyncio.to_thread(studio.renders.list, owner, pid),
                )
            elif action == "rinputs" and len(parts) == 2:
                await send_inputs(message, studio, owner, pid)
            elif action == "render" and len(parts) == 2:
                job = await asyncio.to_thread(studio.renders.prepare, owner, pid)
                await send_render(message, studio, owner, job.id, preview=False)
            elif action == "rshow" and len(parts) == 2:
                await send_render(message, studio, owner, pid)
            elif action == "rrestore" and len(parts) == 2:
                render = await asyncio.to_thread(studio.renders.restore, owner, pid)
                await message.answer("Предыдущий финальный монтаж восстановлен.")
                await send_render(message, studio, owner, render.id, preview=False)
            elif action == "rapprove" and len(parts) == 2:
                render = await asyncio.to_thread(studio.renders.approve, owner, pid)
                await message.answer("Финальный ролик утверждён.")
                await send_render(message, studio, owner, render.id, preview=False)
            elif action == "rfile" and len(parts) == 3:
                await send_render_file(message, studio, owner, pid, parts[2])
            elif action == "production" and len(parts) == 2:
                await send_production(
                    message,
                    await asyncio.to_thread(studio.production.status, owner, pid),
                )
            elif action == "agen" and len(parts) == 2:
                jobs = await asyncio.to_thread(
                    studio.production.prepare_audio, owner, pid
                )
                await send_jobs(message, jobs, allow_batch=True)
            elif action == "dgen" and len(parts) == 2:
                await send_jobs(
                    message,
                    [
                        await asyncio.to_thread(
                            studio.production.prepare_animatic, owner, pid
                        )
                    ],
                )
            elif action == "vgen" and len(parts) == 2:
                await send_jobs(
                    message,
                    await asyncio.to_thread(
                        studio.production.prepare_video, owner, pid
                    ),
                    allow_batch=True,
                )
            elif action in {"mshow", "mfile"} and len(parts) == 2:
                await send_media(
                    message, studio, owner, pid, download=action == "mfile"
                )
            elif action == "mapprove" and len(parts) == 2:
                version = await asyncio.to_thread(studio.production.approve, owner, pid)
                project = await asyncio.to_thread(
                    studio.get_project_status, owner, version.project_id
                )
                await message.answer(
                    f"Материал утверждён. Этап: {project.stage}",
                    reply_markup=project_keyboard(project),
                )
            elif action == "jcancel" and len(parts) == 2:
                job = await asyncio.to_thread(studio.jobs.cancel, owner, pid)
                await message.answer(
                    f"Запрос: {job.status}. Отмена запрошена: {job.cancel_requested}"
                )
            elif action == "jreconcile" and len(parts) == 2:
                await send_jobs(
                    message,
                    [await asyncio.to_thread(studio.jobs.reconcile, owner, pid)],
                )
            elif action == "jbatch" and len(parts) == 2:
                jobs = await asyncio.to_thread(
                    studio.jobs.confirm_batch, owner, pid, notify=True
                )
                await message.answer(
                    f"Пакет из {len(jobs)} запросов поставлен в очередь. Результаты придут в этот чат."
                )
            elif action == "frun" and len(parts) == 2:
                jobs = await asyncio.to_thread(
                    studio.jobs.confirm, owner, [pid], notify=True
                )
                await message.answer(
                    "Запрос подтверждён и поставлен в очередь. Результат придёт в этот чат."
                )
                await send_jobs(message, jobs)
            elif action == "fshow" and len(parts) == 2:
                version = await asyncio.to_thread(studio.frames.get_version, owner, pid)
                await send_frame(message, studio.frames, owner, version)
            elif action == "fapprove" and len(parts) == 2:
                version = await asyncio.to_thread(studio.frames.approve, owner, pid)
                await send_frame(message, studio.frames, owner, version)
                project = await asyncio.to_thread(
                    studio.get_project_status, owner, version.project_id
                )
                await message.answer(
                    project_text(project), reply_markup=project_keyboard(project)
                )
            elif action == "frestore" and len(parts) == 3:
                version = await asyncio.to_thread(
                    studio.frames.restore, owner, pid, int(parts[2])
                )
                await send_frame(message, studio.frames, owner, version)
            elif action == "fedit" and len(parts) == 2:
                version = await asyncio.to_thread(studio.frames.get_version, owner, pid)
                await asyncio.to_thread(
                    studio.select_project, owner, version.project_id
                )
                await message.answer(
                    f"Проект выбран. Отправьте /frame_edit {version.scene_number} {version.version} {'end ' if version.slot == 'end' else ''}ВАША_ПРАВКА"
                )
            elif action == "ffile" and len(parts) == 2:
                version = await asyncio.to_thread(studio.frames.get_version, owner, pid)
                content = await asyncio.to_thread(studio.frames.file, owner, version.id)
                await message.answer_document(
                    BufferedInputFile(
                        content,
                        filename=f"scene-{version.scene_number}-v{version.version}.png",
                    )
                )
            elif action in {"noterev", "noteok", "noteoff"} and len(parts) == 2:
                if action == "noterev":
                    note = await asyncio.to_thread(
                        studio.memory.propose, owner, revision_id=pid
                    )
                else:
                    change = (
                        studio.memory.confirm
                        if action == "noteok"
                        else studio.memory.disable
                    )
                    note = await asyncio.to_thread(change, owner, pid)
                await show_note(message, note)
            elif action == "brandok" and len(parts) == 2:
                change = await asyncio.to_thread(studio.branding.confirm, owner, pid)
                await message.answer(
                    f"Название бренда утверждено: {change['name']}."
                    if change["kind"] == "name"
                    else f"Заставка включена для новых монтажей: {change['duration_seconds']} с."
                    if change["duration_seconds"]
                    else "Заставка отключена для новых монтажей."
                )
            elif action == "ref" and len(parts) == 2:
                await asyncio.to_thread(library.approve_reference, owner, pid)
                await message.answer("Референс утверждён в библиотеке.")
        except ValueError:
            await message.answer("Некорректная кнопка. Используйте /status.")

    @router.message(F.text.startswith("/"))
    async def unknown_command(message: Message):
        await message.answer("Неизвестная команда. /help")

    @router.message(F.text)
    async def chat(message: Message):
        await message.answer("Обрабатываю запрос…")
        result = await asyncio.to_thread(
            studio.chat, message.from_user.id, None, message.text
        )
        await send_result(message, result, studio.frames)

    return router


async def run():
    configure_events()
    settings = Settings()
    if (
        not settings.telegram_bot_token.get_secret_value()
        or not settings.telegram_allowed_user_ids
    ):
        raise SystemExit(
            "Укажите TELEGRAM_BOT_TOKEN и TELEGRAM_ALLOWED_USER_IDS в окружении"
        )
    studio = make_studio(settings)
    library = Library(studio.sessions, LocalStorage(settings.data_dir))
    bot = Bot(token=settings.telegram_bot_token.get_secret_value())
    dispatcher = Dispatcher()
    dispatcher.include_router(make_router(settings, studio, library))
    await dispatcher.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(run())
