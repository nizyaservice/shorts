import asyncio

from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup


def _button(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


def _markup(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def send_render_list(message, project_id, renders):
    rows = [
        [
            _button("Подготовить монтаж", f"render:{project_id}"),
            _button("Музыка, эффекты, логотипы", f"rinputs:{project_id}"),
        ]
    ]
    if any(
        item.current and item.previously_approved and not item.approved
        for item in renders
    ):
        rows.append(
            [_button("Предыдущая утверждённая версия", f"rrestore:{project_id}")]
        )
    await message.answer("Финальный монтаж", reply_markup=_markup(rows))
    for render in renders[-20:]:
        flag = (
            "утверждён"
            if render.approved
            else "на проверке"
            if render.current
            else "устарел"
        )
        title = (
            f"Монтаж v{render.version}"
            if render.version is not None
            else f"Запрос {render.job_id[:8]}"
        )
        await message.answer(
            f"{title} · {render.status} · {flag} · {render.duration_seconds:.2f} сек.",
            reply_markup=_markup([[_button("Открыть", f"rshow:{render.id}")]]),
        )


async def send_render(message, studio, owner, identifier, *, preview=True):
    render = await asyncio.to_thread(studio.renders.get, owner, identifier)
    title = (
        f"Монтаж v{render.version}"
        if render.version is not None
        else f"Запрос {render.job_id[:8]}"
    )
    flag = (
        "утверждён" if render.approved else "актуален" if render.current else "устарел"
    )
    label = f"{title} · {render.status} · {flag}\n{render.duration_seconds:.2f} сек. · звуковых эффектов {render.effects_count}\nМузыка: {render.music_id or '—'}\nЛоготип: {render.logo_id or '—'}\nСубтитры в кадре: {'да' if render.settings.burn_subtitles else 'нет'}"
    if render.metrics.get("normalization"):
        loudness = render.metrics["normalization"].get("output_lufs")
        if loudness is not None:
            label += f"\nГромкость микса: {loudness:.1f} LUFS"
    if render.warnings:
        label += "\n" + "\n".join(warning[:200] for warning in render.warnings[:6])
        if len(render.warnings) > 6:
            label += f"\nЕщё предупреждений: {len(render.warnings) - 6}"
    rows = []
    if render.status == "queued":
        rows.append([_button("Подтвердить рендер", f"frun:{render.job_id}")])
    if render.status == "succeeded" and render.current and not render.approved:
        rows.append([_button("Утвердить финальный ролик", f"rapprove:{render.id}")])
    if render.files:
        rows.extend(
            [
                [
                    _button("MP4 1080×1920", f"rfile:{render.id}:final"),
                    _button("Пакет Resolve", f"rfile:{render.id}:package"),
                ],
                [
                    _button("Субтитры SRT", f"rfile:{render.id}:subtitles"),
                    _button("FCPXML", f"rfile:{render.id}:fcpxml"),
                ],
                [_button("Таймлайн JSON", f"rfile:{render.id}:timeline")],
            ]
        )
    if preview and "preview" in render.files:
        file = await asyncio.to_thread(
            studio.renders.artifact, owner, render.id, "preview"
        )
        content = await asyncio.to_thread(
            lambda: b"".join(studio.renders.storage.iter_bytes(file["key"]))
        )
        await message.answer_video(
            BufferedInputFile(content, filename="preview.mp4"),
            caption=f"{title} · превью",
        )
    await message.answer(label, reply_markup=_markup(rows))


async def send_render_file(message, studio, owner, identifier, kind):
    artifact = await asyncio.to_thread(studio.renders.artifact, owner, identifier, kind)
    if artifact["size"] > 45 * 1024 * 1024:
        await message.answer(
            f"Файл {artifact['filename']} превышает лимит Telegram. Скачайте через REST API или CLI: nizya --owner {owner} render-download {identifier} {kind} {artifact['filename']}"
        )
        return
    content = await asyncio.to_thread(
        lambda: b"".join(studio.renders.storage.iter_bytes(artifact["key"]))
    )
    await message.answer_document(
        BufferedInputFile(content, filename=artifact["filename"])
    )


async def send_inputs(message, studio, owner, project_id=None):
    rows = await asyncio.to_thread(studio.project_media.list, owner, project_id)
    if not rows:
        await message.answer(
            "Исходники проекта пока отсутствуют. Отправьте MP3/WAV с подписью /music Название или /sfx Название, изображение с подписью /logo Название."
        )
        return
    for item in rows:
        extra = (
            f" · {item.details['duration_seconds']:.2f} сек."
            if "duration_seconds" in item.details
            else ""
        )
        await message.answer(f"{item.kind} · {item.name}{extra}\nID: {item.id}")
