from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


async def show_note(message, note):
    actions = []
    state = {"active": "Действует", "draft": "Черновик", "disabled": "Отключено"}[
        note.status
    ]
    if note.status == "draft":
        actions.append(
            InlineKeyboardButton(
                text="Запомнить для следующих роликов",
                callback_data=f"noteok:{note.id}",
            )
        )
    if note.status != "disabled":
        actions.append(
            InlineKeyboardButton(
                text="Отменить" if note.status == "draft" else "Отключить",
                callback_data=f"noteoff:{note.id}",
            )
        )
    text = f"{state} · {note.project_title}\n{note.text}"
    if note.status == "draft":
        text += "\nПосле подтверждения правило будет учитываться в новых проектах. Проверьте, подходит ли формулировка для других роликов."
        if note.revision_id:
            text += f"\nДля другого текста отправьте /remember_from {note.revision_id} ТЕКСТ"
    elif note.status == "active":
        text += f"\nПодтверждено {note.confirmed_at:%d.%m.%Y %H:%M} UTC"
    keyboard = (
        InlineKeyboardMarkup(inline_keyboard=[[action] for action in actions])
        if actions
        else None
    )
    await message.answer(text, reply_markup=keyboard)
