import re

from app.models.render import MixChange, RenderRequest
from app.models.schemas import Concept, Intent, Line, SceneContent, Script

ORDINALS = {
    "перв": 1,
    "втор": 2,
    "трет": 3,
    "четвёр": 4,
    "четвер": 4,
    "пят": 5,
    "шест": 6,
    "седьм": 7,
    "восьм": 8,
    "девят": 9,
    "десят": 10,
}


def scene_number(text: str) -> int | None:
    match = re.search(r"(?:сцен\w*\s*(?:№\s*)?(\d+)|(\d+)\s*(?:-\w+)?\s+сцен\w*)", text)
    if match:
        return int(match.group(1) or match.group(2))
    for prefix, number in ORDINALS.items():
        if re.search(rf"\b{prefix}\w*\s+сцен\w*", text):
            return number
    return None


class MockProvider:
    def concept(self, idea: str, context: dict) -> Concept:
        characters = ["nizya"]
        if "можн" in idea.lower() or "mozhna" in idea.lower():
            characters.append("mozhna")
        return Concept(
            title=idea[:100],
            hook=f"Неожиданный визуальный поворот: {idea[:180]}",
            plot=f"Низя сталкивается с ситуацией из идеи: {idea}. Затем показывает решение и завершает историю коротким финалом.",
            duration_seconds=48,
            characters=characters,
            brand_integration=f"Упоминание {context['brand']['name']} без неподтверждённых обещаний.",
        )

    def script(self, concept: Concept, context: dict) -> Script:
        beats = [
            concept.hook,
            "Появляется препятствие",
            "Низя реагирует на ситуацию",
            "Проверка возможного решения",
            "Попытка решить проблему",
            "Неожиданная деталь",
            "Поворот сюжета",
            "Демонстрация решения",
            "Упоминание VPN-бренда",
            "Результат действия",
            "Короткая реакция",
            "Финальный кадр",
        ]
        count = round(concept.duration_seconds / 4)
        duration, remainder = divmod(concept.duration_seconds, count)
        notes = context.get("brand", {}).get("director_notes", [])
        guidance = " Замечания режиссёра: " + " / ".join(notes) if notes else ""
        scenes = []
        for index in range(count):
            beat = beats[min(index, len(beats) - 1)]
            characters = concept.characters
            character = characters[index % len(characters)]
            scenes.append(
                SceneContent(
                    duration_seconds=duration + (index < remainder),
                    characters=characters,
                    action=beat,
                    environment="Локация по концепции; детали согласуются с режиссёром.",
                    camera="Вертикальная композиция, средний план"
                    if index % 2 == 0
                    else "Крупный план",
                    dialogues=[
                        Line(
                            character_id=character,
                            text=beat[:120],
                            delivery="Нейтральная пробная реплика",
                        )
                    ]
                    if index % 2 == 0
                    else [],
                    sound_effects=["Акцент действия"],
                    image_prompt=f"9:16. {beat}. Использовать утверждённые референсы {', '.join(characters)}.{guidance}",
                    video_prompt=f"{beat}. Плавное движение в вертикальной композиции.{guidance}",
                )
            )
        return Script(scenes=scenes)

    def revise_scene(
        self, scene: SceneContent, instruction: str, context: dict
    ) -> SceneContent:
        result = scene.model_copy(deep=True)
        lower = instruction.lower()
        if "реплик" in lower or "диалог" in lower:
            character = (
                "mozhna"
                if "можн" in lower
                else "nizya"
                if "низ" in lower
                else scene.characters[0]
            )
            if character not in scene.characters:
                raise ValueError("Указанный персонаж отсутствует в сцене")
            quote = re.search(r'[«"](.+?)[»"]', instruction)
            line = Line(
                character_id=character,
                text=quote.group(1) if quote else f"Пробная правка: {instruction}",
                delivery="Согласовать с режиссёром",
            )
            existing = next(
                (
                    index
                    for index, item in enumerate(result.dialogues)
                    if item.character_id == character
                ),
                None,
            )
            if existing is None:
                result.dialogues.append(line)
            else:
                result.dialogues[existing] = line
        elif "камер" in lower or "ракурс" in lower or "план" in lower:
            result.camera = (
                f"Крупный план. {instruction}" if "ближе" in lower else instruction
            )
            result.image_prompt += f" Камера: {result.camera}."
            result.video_prompt += f" Камера: {result.camera}."
        else:
            result.action += f". Правка режиссёра: {instruction}"
            result.image_prompt += f". {instruction}"
            result.video_prompt += f". {instruction}"
        return SceneContent.model_validate(result.model_dump())

    def interpret(self, text: str, context: dict) -> Intent:
        lower = text.lower().strip().rstrip(".!")
        number = scene_number(lower)
        action = "clarify"
        version = None
        if re.search(
            r"\b(?:во всех роликах|в будущих роликах|всегда|навсегда|глобальн\w*|правил\w* бренда|канон\w*)\b",
            lower,
        ):
            return Intent(
                action="clarify",
                scene_number=None,
                instruction=text,
                version=None,
                reply="Это похоже на изменение постоянной библиотеки. Уточните конкретную правку сцены; глобальные правила требуют отдельного подтверждения. Используйте «Запомни: текст правила».",
            )
        if lower in {
            "утвердить",
            "утверждаю",
            "согласовано",
            "одобряю",
            "approve",
            "остальное устраивает, продолжай",
        }:
            action = "approve"
        elif lower in {"продолжай", "следующий этап", "next"}:
            action = "next"
        elif lower in {"статус", "status"}:
            action = "status"
        elif context["project"]["stage"] in {
            "video_approved",
            "render_review",
            "final_approved",
        } and (
            "финальн" in lower
            or "рендер" in lower
            or any(word in lower for word in ("музык", "субтитр", "логотип", "микс"))
            or ("громче" in lower or "тише" in lower)
            and any(word in lower for word in ("голос", "эффект"))
        ):
            match = re.search(r"(?:верси\w*|вариант\w*|v)\s*(\d+)", lower)
            version = int(match.group(1)) if match else None
            if "верни" in lower or "восстанови" in lower:
                action = "restore_render"
            elif any(word in lower for word in ("утверд", "утверж", "одобр")):
                action = "approve_render"
            elif any(word in lower for word in ("покажи", "список", "версии")):
                action = "renders"
            elif any(
                word in lower
                for word in (
                    "тише",
                    "громче",
                    "без ",
                    "убери",
                    "добавь",
                    "отключи",
                    "включи",
                    "обреж",
                )
            ):
                action = "revise_render"
            else:
                action = "render_video"
        elif "кадр" in lower and context["project"]["stage"] not in {
            "idea",
            "concept_review",
        }:
            match = re.search(r"(?:верси\w*|вариант\w*|v)\s*(\d+)", lower)
            version = int(match.group(1)) if match else None
            if not number and any(
                word in lower for word in ("покажи", "список", "кадры")
            ):
                action = "frames"
            elif number and any(word in lower for word in ("верни", "восстанови")):
                action = "restore_frame"
            elif number and ("утверд" in lower or "одобр" in lower) and version:
                action = "approve_frame"
            elif number and any(
                word in lower for word in ("передел", "измени", "исправ", "редактир")
            ):
                action = "edit_frame"
            elif number and any(
                word in lower for word in ("сгенер", "создай", "новый", "вариант")
            ):
                action = "generate_frame"
            elif number and any(word in lower for word in ("покажи", "просмотр")):
                action = "frames"
        elif context["project"]["stage"] not in {"idea", "concept_review"} and any(
            word in lower for word in ("черновой монтаж", "аниматик")
        ):
            action = (
                "generate_animatic"
                if any(
                    word in lower for word in ("создай", "сделай", "собери", "сгенер")
                )
                else "production"
            )
        elif (
            context["project"]["stage"] not in {"idea", "concept_review"}
            and "озвуч" in lower
        ):
            action = (
                "generate_audio"
                if any(
                    word in lower
                    for word in ("создай", "сделай", "сгенер", "передел", "озвучь")
                )
                else "production"
            )
        elif (
            context["project"]["stage"] not in {"idea", "concept_review"}
            and "видео" in lower
            and any(word in lower for word in ("создай", "сделай", "сгенер", "передел"))
        ):
            action = "generate_video"
        elif number and "верни" in lower:
            action = "restore"
        elif number:
            action = "revise_scene"
        elif context["project"]["stage"] == "idea":
            action = "idea"
        elif context["project"]["stage"] == "concept_review":
            action = "revise_concept"
        return Intent(
            action=action,
            scene_number=number,
            instruction=text,
            version=version,
            reply="Укажите номер сцены и желаемую правку или воспользуйтесь кнопками согласования.",
        )

    def adjust_mix(self, text: str, options: RenderRequest, context: dict) -> MixChange:
        lower = text.lower()
        values = {key: None for key in MixChange.model_fields if key != "reply"}
        values["reply"] = (
            "Укажите изменение громкости музыки, эффектов или голоса, включение субтитров/логотипа."
        )
        match = re.search(r"на\s+(\d+(?:[.,]\d+)?)\s*(?:дб|db)", lower)
        amount = float(match.group(1).replace(",", ".")) if match else 4
        if "тише" in lower or "громче" in lower:
            delta = -amount if "тише" in lower else amount
            for word, field, maximum in (
                ("музык", "music_gain_db", 6),
                ("эффект", "effects_gain_db", 12),
                ("голос", "voice_gain_db", 12),
            ):
                if word in lower:
                    values[field] = max(
                        -60, min(maximum, getattr(options, field) + delta)
                    )
        for word, field in (
            ("музык", "music_enabled"),
            ("субтитр", "burn_subtitles"),
            ("логотип", "logo_enabled"),
            ("эффект", "auto_effects"),
        ):
            if word in lower:
                if any(command in lower for command in ("без ", "убери", "отключи")):
                    values[field] = False
                elif any(command in lower for command in ("добавь", "включи")):
                    values[field] = True
        if "обреж" in lower:
            values["fit"] = "crop"
        return MixChange(**values)
