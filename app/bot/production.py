import asyncio

from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup


def _button(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


def _markup(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def send_production(message, status):
    pid = status.project_id
    rows = []
    if status.stage in {
        "keyframes_approved",
        "audio_review",
        "animatic_review",
        "animatic_approved",
        "video_review",
        "video_approved",
    }:
        if status.missing_audio:
            rows.append([_button("Подготовить озвучку", f"agen:{pid}")])
        else:
            rows.append([_button("Подготовить черновик", f"dgen:{pid}")])
    if (
        status.stage in {"animatic_approved", "video_review", "video_approved"}
        and status.missing_videos
    ):
        rows.append([_button("Подготовить видео", f"vgen:{pid}")])
    if status.stage in {"video_approved", "render_review", "final_approved"}:
        rows.append([_button("Финальный монтаж", f"renders:{pid}")])
    await message.answer(
        f"Производство · {status.stage}\nРеплик к согласованию: {len(status.missing_audio)}\nВидеосцен к согласованию: {len(status.missing_videos)}",
        reply_markup=_markup(rows),
    )
    for versions in (status.audio, status.animatics, status.videos):
        for version in versions[-30:]:
            flag = (
                "утверждён"
                if version.approved
                else "на проверке"
                if version.current
                else "устарел"
            )
            duration = (
                f" · {version.duration_seconds:.2f} сек."
                if version.duration_seconds is not None
                else ""
            )
            await message.answer(
                f"Сцена {version.scene_number} · {version.kind} v{version.version}{duration} · {flag}",
                reply_markup=_markup([[_button("Посмотреть", f"mshow:{version.id}")]]),
            )


async def send_media(message, studio, owner, version_id, *, download=False):
    version = await asyncio.to_thread(studio.production.get_version, owner, version_id)
    content, mime = await asyncio.to_thread(studio.production.file, owner, version_id)
    rows = [[_button("Скачать", f"mfile:{version_id}")]]
    if version.current and not version.approved:
        rows.insert(0, [_button("Утвердить", f"mapprove:{version_id}")])
    duration = (
        f" · {version.duration_seconds:.2f} сек."
        if version.duration_seconds is not None
        else ""
    )
    caption = f"Сцена {version.scene_number} · {version.kind} v{version.version}{duration} · {version.provider}"
    if len(content) > 45 * 1024 * 1024:
        await message.answer(
            caption + "\nФайл превышает лимит Telegram. Скачайте через CLI/API.",
            reply_markup=_markup(rows[:1])
            if version.current and not version.approved
            else None,
        )
        return
    extension = (
        "mp3" if mime == "audio/mpeg" else "wav" if mime == "audio/wav" else "mp4"
    )
    file = BufferedInputFile(
        content, filename=f"scene-{version.scene_number}-v{version.version}.{extension}"
    )
    if download or mime == "audio/wav":
        await message.answer_document(file, caption=caption, reply_markup=_markup(rows))
    elif mime == "audio/mpeg":
        await message.answer_audio(file, caption=caption, reply_markup=_markup(rows))
    else:
        await message.answer_video(file, caption=caption, reply_markup=_markup(rows))
