import re

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from app.models.db import (
    Approval,
    Asset,
    AssetVersion,
    ConceptVersion,
    Dialogue,
    Project,
    Revision,
    Scene,
    SceneVersion,
    Storyboard,
    StoryboardScene,
    UserMessage,
    UserProfile,
)
from app.models.media import (
    AudioRequest,
    FrameChatResult,
    FrameRequest,
    ProductionChatResult,
    VideoRequest,
)
from app.models.render import RenderChatResult, RenderRequest
from app.models.schemas import (
    ChatResult,
    Concept,
    Intent,
    ProjectView,
    SceneContent,
    SceneView,
    StoryboardView,
)
from app.providers.creative import CreativeProvider
from app.services.branding import check_length
from app.services.library import ensure_library, library_context
from app.services.memory import Memory, approved_revisions, project_notes
from app.workflow.dependencies import invalidated_by
from app.workflow.engine import Conflict, NotFound, Stage, WorkflowError, transition
from app.workflow.media import (
    invalidate_scene_assets,
    keyframes_ready,
)


def project_view(project: Project) -> ProjectView:
    return ProjectView.model_validate(project, from_attributes=True)


def checked_text(value: str, limit: int = 4000) -> str:
    value = value.strip()
    if not value or len(value) > limit:
        raise WorkflowError(f"Введите текст длиной от 1 до {limit} символов.")
    return value


class Studio:
    def __init__(self, sessions, agent: CreativeProvider):
        self.sessions = sessions
        self.agent = agent
        self.memory = Memory(self)

    def _project(self, session, owner: int, project_id: str | None) -> Project:
        if project_id is None:
            user = session.get(UserProfile, owner)
            project_id = user.active_project_id if user else None
        project = session.get(Project, project_id) if project_id else None
        if project is None or project.owner_id != owner:
            raise NotFound("Проект не найден. Создайте или выберите проект.")
        return project

    def _current(
        self, session, snapshot: ProjectView, owner: int, action: str
    ) -> Project:
        project = self._project(session, owner, snapshot.id)
        if project.row_version != snapshot.row_version:
            raise Conflict("Проект изменился. Обновите статус и повторите действие.")
        project.stage = transition(project.stage, action, project.paused)
        project.row_version += 1
        try:
            session.flush()
        except StaleDataError as exc:
            raise Conflict("Проект изменился параллельно. Обновите статус.") from exc
        return project

    def create_project(self, owner: int, title: str) -> ProjectView:
        title = checked_text(title, 200)
        try:
            with self.sessions.begin() as session:
                user = ensure_library(session, owner)
                project = Project(owner_id=owner, title=title)
                session.add(project)
                session.flush()
                user.active_project_id = project.id
                return project_view(project)
        except IntegrityError as exc:
            raise Conflict(
                "Параллельное создание библиотеки. Повторите создание проекта."
            ) from exc

    def list_projects(self, owner: int) -> list[ProjectView]:
        with self.sessions() as session:
            return [
                project_view(project)
                for project in session.scalars(
                    select(Project)
                    .where(Project.owner_id == owner)
                    .order_by(Project.created_at.desc())
                )
            ]

    def select_project(self, owner: int, project_id: str) -> ProjectView:
        with self.sessions.begin() as session:
            project = self._project(session, owner, project_id)
            session.get(UserProfile, owner).active_project_id = project.id
            return project_view(project)

    def get_project_status(
        self, owner: int, project_id: str | None = None
    ) -> ProjectView:
        with self.sessions() as session:
            return project_view(self._project(session, owner, project_id))

    def pause(self, owner: int, project_id: str | None, paused: bool) -> ProjectView:
        try:
            with self.sessions.begin() as session:
                project = self._project(session, owner, project_id)
                project.paused = paused
                session.flush()
                return project_view(project)
        except StaleDataError as exc:
            raise Conflict("Проект изменился. Повторите действие.") from exc

    def _concept(self, session, project: Project) -> Concept | None:
        if not project.concept_version:
            return None
        return Concept.model_validate(
            session.get(ConceptVersion, (project.id, project.concept_version)).content
        )

    def get_concept(self, owner: int, project_id: str | None = None) -> Concept | None:
        with self.sessions() as session:
            return self._concept(session, self._project(session, owner, project_id))

    def _storyboard(
        self, session, project: Project, version: int | None = None
    ) -> StoryboardView:
        version = project.storyboard_version if version is None else version
        board = session.scalar(
            select(Storyboard).where(
                Storyboard.project_id == project.id, Storyboard.version == version
            )
        )
        if board is None:
            raise NotFound("Версия сценария не найдена.")
        links = session.execute(
            select(StoryboardScene, SceneVersion)
            .join(SceneVersion, StoryboardScene.scene_version_id == SceneVersion.id)
            .where(StoryboardScene.storyboard_id == board.id)
            .order_by(StoryboardScene.number)
        ).all()
        approved = (
            session.scalar(
                select(Approval.id).where(
                    Approval.project_id == project.id,
                    Approval.stage == "script",
                    Approval.version == version,
                )
            )
            is not None
        )
        return StoryboardView(
            project_id=project.id,
            version=version,
            approved=approved,
            scenes=[
                SceneView(
                    **scene.content,
                    number=link.number,
                    scene_id=scene.scene_id,
                    version=scene.version,
                )
                for link, scene in links
            ],
        )

    def get_storyboard(
        self, owner: int, project_id: str | None = None, version: int | None = None
    ) -> StoryboardView:
        with self.sessions() as session:
            return self._storyboard(
                session, self._project(session, owner, project_id), version
            )

    def _context(self, session, project: Project) -> dict:
        context = library_context(session, project.owner_id)
        context["project"] = project_view(project).model_dump()
        context["brand"]["director_notes"] = project_notes(session, project)
        concept = self._concept(session, project)
        context["concept"] = concept.model_dump() if concept else None
        messages = session.scalars(
            select(UserMessage)
            .where(UserMessage.project_id == project.id)
            .order_by(UserMessage.created_at.desc())
            .limit(12)
        ).all()
        context["recent_messages"] = [message.text for message in reversed(messages)]
        if project.storyboard_version:
            storyboard = self._storyboard(session, project)
            context["storyboard"] = storyboard.model_dump()
            assets = session.scalars(
                select(Asset).where(
                    Asset.project_id == project.id, Asset.kind == "keyframe"
                )
            ).all()
            numbers = {scene.scene_id: scene.number for scene in storyboard.scenes}
            context["keyframes"] = [
                {
                    "scene_number": numbers[asset.scene_id],
                    "approved_version": asset.approved_version,
                    "current_versions": list(
                        session.scalars(
                            select(AssetVersion.version)
                            .where(
                                AssetVersion.asset_id == asset.id,
                                AssetVersion.epoch == asset.epoch,
                                AssetVersion.invalidated.is_(False),
                            )
                            .order_by(AssetVersion.version)
                        )
                    ),
                }
                for asset in assets
            ]
        return context

    def _snapshot(self, owner, project_id, action=None, expected=None):
        with self.sessions() as session:
            project = self._project(session, owner, project_id)
            if expected is not None and project.row_version != expected:
                raise Conflict("Проект изменился. Обновите статус.")
            if action:
                transition(project.stage, action, project.paused)
            return project_view(project), self._context(session, project)

    def _message(self, session, project, text):
        session.add(
            UserMessage(project_id=project.id, user_id=project.owner_id, text=text)
        )

    def submit_idea(
        self, owner: int, project_id: str | None, idea: str, expected: int | None = None
    ) -> ChatResult:
        idea = checked_text(idea)
        snapshot, context = self._snapshot(owner, project_id, "idea", expected)
        prompt = (
            idea
            if snapshot.stage == Stage.IDEA
            else f"Исходная идея: {snapshot.idea}\nПравка: {idea}"
        )
        concept = self.agent.concept(prompt, context)
        check_length(concept.duration_seconds, context["brand"]["end_card"])
        allowed = {character["id"] for character in context["characters"]}
        if not set(concept.characters) <= allowed or len(
            set(concept.characters)
        ) != len(concept.characters):
            raise WorkflowError(
                "Концепция содержит неизвестных или повторяющихся персонажей."
            )
        with self.sessions.begin() as session:
            project = self._current(session, snapshot, owner, "idea")
            if snapshot.stage == Stage.IDEA:
                project.idea = idea
            project.concept_version += 1
            session.add(
                ConceptVersion(
                    project_id=project.id,
                    version=project.concept_version,
                    content=concept.model_dump(),
                )
            )
            self._message(session, project, idea)
            session.flush()
            return ChatResult(
                message="Концепция готова к согласованию.",
                project=project_view(project),
                concept=concept,
            )

    def approve_stage(
        self,
        owner: int,
        project_id: str | None,
        stage: str,
        version: int,
        expected: int | None = None,
        message: str = "Утвердить",
    ) -> ChatResult:
        if stage not in {"concept", "script"}:
            raise WorkflowError("Неизвестный этап согласования.")
        action = f"approve_{stage}"
        snapshot, _ = self._snapshot(owner, project_id, action, expected)
        if version <= 0 or version != (
            snapshot.concept_version
            if stage == "concept"
            else snapshot.storyboard_version
        ):
            raise Conflict("Устаревшая версия. Утвердите текущий материал.")
        with self.sessions.begin() as session:
            project = self._current(session, snapshot, owner, action)
            session.add(
                Approval(
                    project_id=project.id,
                    stage=stage,
                    version=version,
                    approved_by=owner,
                )
            )
            self._message(session, project, message)
            session.flush()
            if stage == "script":
                board = self._storyboard(session, project)
                if keyframes_ready(
                    session, project.id, {scene.scene_id for scene in board.scenes}
                ):
                    project.stage = transition(
                        project.stage, "approve_keyframes", project.paused
                    )
                    session.flush()
            text = (
                "Концепция утверждена. Можно создать сценарий."
                if stage == "concept"
                else "Сценарий утверждён. Можно работать с ключевыми кадрами."
            )
            revisions = {}
            if stage == "script":
                revisions = {
                    item.scene_number: item.id
                    for item in session.scalars(
                        approved_revisions(owner).where(
                            Revision.project_id == project.id,
                            Storyboard.version == version,
                        )
                    )
                }
            return ChatResult(
                message=text,
                project=project_view(project),
                approved_revisions=revisions,
            )

    def _new_scene_version(
        self, session, scene_id: str, content: SceneContent
    ) -> SceneVersion:
        version = (
            session.scalar(
                select(func.max(SceneVersion.version)).where(
                    SceneVersion.scene_id == scene_id
                )
            )
            or 0
        ) + 1
        data = content.model_dump(exclude={"dialogues"})
        # Dialogue rows are also addressable for subsequent audio generation.
        scene_version = SceneVersion(
            scene_id=scene_id,
            version=version,
            content={
                **data,
                "dialogues": [line.model_dump() for line in content.dialogues],
            },
        )
        session.add(scene_version)
        session.flush()
        for number, line in enumerate(content.dialogues, 1):
            session.add(
                Dialogue(
                    scene_version_id=scene_version.id,
                    number=number,
                    **line.model_dump(),
                )
            )
        return scene_version

    def _new_board(self, session, project: Project) -> Storyboard:
        project.storyboard_version += 1
        board = Storyboard(
            project_id=project.id,
            version=project.storyboard_version,
            concept_version=project.concept_version,
        )
        session.add(board)
        session.flush()
        return board

    def generate_storyboard(
        self, owner: int, project_id: str | None = None, expected: int | None = None
    ) -> ChatResult:
        snapshot, context = self._snapshot(
            owner, project_id, "generate_script", expected
        )
        concept = Concept.model_validate(context["concept"])
        script = self.agent.script(concept, context)
        if (
            sum(scene.duration_seconds for scene in script.scenes)
            != concept.duration_seconds
        ):
            raise WorkflowError(
                "Хронометраж сценария не совпадает с утверждённой концепцией."
            )
        if any(
            not set(scene.characters) <= set(concept.characters)
            for scene in script.scenes
        ):
            raise WorkflowError("В сценарии есть персонажи вне утверждённой концепции.")
        with self.sessions.begin() as session:
            project = self._current(session, snapshot, owner, "generate_script")
            board = self._new_board(session, project)
            for number, content in enumerate(script.scenes, 1):
                scene = Scene(project_id=project.id, number=number)
                session.add(scene)
                session.flush()
                version = self._new_scene_version(session, scene.id, content)
                session.add(
                    StoryboardScene(
                        storyboard_id=board.id,
                        number=number,
                        scene_version_id=version.id,
                    )
                )
            self._message(session, project, "Создать сценарий")
            session.flush()
            return ChatResult(
                message="Сценарий готов. Проверьте сцены и утвердите версию.",
                project=project_view(project),
                storyboard=self._storyboard(session, project),
            )

    def _scene_from_context(self, context, number: int) -> SceneView:
        for scene in context["storyboard"]["scenes"]:
            if scene["number"] == number:
                return SceneView.model_validate(scene)
        raise NotFound("Сцена не найдена.")

    @staticmethod
    def _content(scene: SceneView) -> SceneContent:
        return SceneContent.model_validate(
            scene.model_dump(include=set(SceneContent.model_fields))
        )

    def revise_scene(
        self,
        owner: int,
        project_id: str | None,
        number: int,
        instruction: str,
        expected: int | None = None,
    ) -> ChatResult:
        instruction = checked_text(instruction)
        snapshot, context = self._snapshot(owner, project_id, "revise_scene", expected)
        scene = self._scene_from_context(context, number)
        original = self._content(scene)
        try:
            replacement = self.agent.revise_scene(original, instruction, context)
        except (ValueError, ValidationError) as exc:
            raise WorkflowError(
                "Не удалось сформировать корректную правку сцены."
            ) from exc
        if not set(replacement.characters) <= set(context["concept"]["characters"]):
            raise WorkflowError("Правка добавляет персонажа вне концепции.")
        total = (
            sum(item["duration_seconds"] for item in context["storyboard"]["scenes"])
            - original.duration_seconds
            + replacement.duration_seconds
        )
        check_length(total, context["brand"]["end_card"])
        if not 15 <= total <= 60:
            raise WorkflowError("Новый хронометраж выходит за диапазон 15–60 секунд.")
        return self._save_revision(owner, snapshot, scene, replacement, instruction)

    def _save_revision(self, owner, snapshot, scene, replacement, instruction):
        original = self._content(scene)
        invalidated = invalidated_by(original, replacement)
        if replacement == original:
            return ChatResult(
                message="Содержимое сцены уже совпадает с правкой.",
                project=snapshot,
                storyboard=self.get_storyboard(
                    owner, snapshot.id, snapshot.storyboard_version
                ),
            )
        with self.sessions.begin() as session:
            project = self._current(session, snapshot, owner, "revise_scene")
            old_board = session.scalar(
                select(Storyboard).where(
                    Storyboard.project_id == project.id,
                    Storyboard.version == snapshot.storyboard_version,
                )
            )
            old_links = session.scalars(
                select(StoryboardScene).where(
                    StoryboardScene.storyboard_id == old_board.id
                )
            ).all()
            version = self._new_scene_version(session, scene.scene_id, replacement)
            board = self._new_board(session, project)
            for link in old_links:
                session.add(
                    StoryboardScene(
                        storyboard_id=board.id,
                        number=link.number,
                        scene_version_id=version.id
                        if link.number == scene.number
                        else link.scene_version_id,
                    )
                )
            session.add(
                Revision(
                    project_id=project.id,
                    storyboard_version=board.version,
                    scene_number=scene.number,
                    previous_scene_version=scene.version,
                    new_scene_version=version.version,
                    instruction=instruction,
                    invalidated=invalidated,
                )
            )
            changed_dialogues = {
                index + 1
                for index in range(
                    max(len(original.dialogues), len(replacement.dialogues))
                )
                if original.dialogues[index : index + 1]
                != replacement.dialogues[index : index + 1]
            }
            invalidate_scene_assets(
                session, project.id, scene.scene_id, invalidated, changed_dialogues
            )
            self._message(session, project, instruction)
            session.flush()
            return ChatResult(
                message=f"Сцена {scene.number}: версия {version.version}. Требуется согласование сценария. Зависимости: {', '.join(invalidated)}.",
                project=project_view(project),
                storyboard=self._storyboard(session, project),
            )

    def restore_scene(
        self,
        owner: int,
        project_id: str | None,
        number: int,
        version: int | None = None,
        expected: int | None = None,
    ) -> ChatResult:
        snapshot, context = self._snapshot(owner, project_id, "revise_scene", expected)
        scene = self._scene_from_context(context, number)
        requested = scene.version - 1 if version is None else version
        with self.sessions() as session:
            previous = session.scalar(
                select(SceneVersion).where(
                    SceneVersion.scene_id == scene.scene_id,
                    SceneVersion.version == requested,
                )
            )
            if previous is None:
                raise NotFound("Предыдущая версия сцены отсутствует.")
            replacement = SceneContent.model_validate(previous.content)
        total = (
            sum(item["duration_seconds"] for item in context["storyboard"]["scenes"])
            - scene.duration_seconds
            + replacement.duration_seconds
        )
        if not 15 <= total <= 60:
            raise WorkflowError(
                "Восстановление выходит за пределы хронометража 15–60 секунд."
            )
        return self._save_revision(
            owner,
            snapshot,
            scene,
            replacement,
            f"Восстановить сцену {number}, версию {requested}",
        )

    def history(self, owner: int, project_id: str | None = None) -> dict:
        with self.sessions() as session:
            project = self._project(session, owner, project_id)
            boards = session.scalars(
                select(Storyboard)
                .where(Storyboard.project_id == project.id)
                .order_by(Storyboard.version)
            ).all()
            revisions = session.scalars(
                select(Revision)
                .where(Revision.project_id == project.id)
                .order_by(Revision.storyboard_version)
            ).all()
            approvals = session.scalars(
                select(Approval)
                .where(Approval.project_id == project.id)
                .order_by(Approval.created_at)
            ).all()
            concepts = session.scalars(
                select(ConceptVersion)
                .where(ConceptVersion.project_id == project.id)
                .order_by(ConceptVersion.version)
            ).all()
            return {
                "storyboards": [
                    {
                        "version": board.version,
                        "approved": any(
                            a.stage == "script" and a.version == board.version
                            for a in approvals
                        ),
                    }
                    for board in boards
                ],
                "concepts": [
                    {
                        "version": concept.version,
                        "content": concept.content,
                        "approved": any(
                            a.stage == "concept" and a.version == concept.version
                            for a in approvals
                        ),
                    }
                    for concept in concepts
                ],
                "revisions": [
                    {
                        key: getattr(revision, key)
                        for key in (
                            "storyboard_version",
                            "scene_number",
                            "id",
                            "previous_scene_version",
                            "new_scene_version",
                            "instruction",
                            "invalidated",
                        )
                    }
                    for revision in revisions
                ],
            }

    def chat(
        self, owner: int, project_id: str | None, text: str
    ) -> ChatResult | FrameChatResult | ProductionChatResult | RenderChatResult:
        text = checked_text(text)
        snapshot, context = self._snapshot(owner, project_id)
        args = (owner, snapshot.id)
        remember = re.fullmatch(
            r"запомни(?: для (?:следующих|будущих) (?:роликов|видео))?(?:\s*[:—,]\s*|\s+)(.*)"
            r"|в (?:следующих|будущих) (?:роликах|видео)(?:\s*[:—,]\s*|\s+)(.*)",
            text,
            re.DOTALL | re.IGNORECASE,
        )
        if remember:
            instruction = (remember[1] or remember[2] or "").strip()
            if re.fullmatch(
                r"(?:это|(?:эту|последнюю) (?:правку|поправку))(?: для (?:следующих|будущих) (?:роликов|видео))?[.!]?",
                instruction,
                re.IGNORECASE,
            ):
                revisions = self.history(*args)["revisions"]
                if not revisions:
                    raise WorkflowError("Уточните замечание через /remember ТЕКСТ.")
                note = self.memory.propose(*args, revision_id=revisions[-1]["id"])
            else:
                note = self.memory.propose(*args, instruction)
            return ChatResult(
                message="Подтвердите замечание для будущих проектов.",
                project=snapshot,
                note=note,
            )
        normalized = text.lower().strip().rstrip(".!")
        explicit_actions = {
            "утвердить": "approve",
            "утверждаю": "approve",
            "согласовано": "approve",
            "одобряю": "approve",
            "approve": "approve",
            "остальное устраивает, продолжай": "approve",
            "следующий этап": "next",
            "продолжай": "next",
            "next": "next",
            "статус": "status",
            "status": "status",
        }
        if normalized in explicit_actions:
            intent = Intent(
                action=explicit_actions[normalized],
                scene_number=None,
                instruction=text,
                version=None,
                reply="",
            )
        else:
            if snapshot.paused:
                raise WorkflowError(
                    "Проект на паузе. Сначала возобновите производство."
                )
            intent = self.agent.interpret(text, context)
        expected = snapshot.row_version
        if intent.action in {"idea", "revise_concept"}:
            return self.submit_idea(*args, text, expected=expected)
        if intent.action == "revise_scene" and intent.scene_number:
            return self.revise_scene(
                *args,
                intent.scene_number,
                intent.instruction or text,
                expected=expected,
            )
        if intent.action == "restore" and intent.scene_number:
            return self.restore_scene(
                *args, intent.scene_number, intent.version, expected=expected
            )
        if intent.action in {
            "generate_frame",
            "edit_frame",
            "restore_frame",
            "approve_frame",
            "frames",
        }:
            if intent.action == "frames":
                return FrameChatResult(
                    message="Ключевые кадры",
                    project=snapshot,
                    frames=self.frames.status(*args, intent.scene_number),
                )
            if not intent.scene_number:
                return ChatResult(message="Укажите номер сцены.", project=snapshot)
            number = intent.scene_number
            if intent.action == "restore_frame":
                version = self.frames.restore(
                    *args, number, intent.version, expected=expected
                )
                return FrameChatResult(
                    message="Вариант кадра восстановлен и утверждён.",
                    project=self.get_project_status(*args),
                    frame=version,
                )
            current = self.frames.status(*args, number).scenes[0]
            if intent.action == "approve_frame":
                version = next(
                    (
                        item
                        for item in current.versions
                        if item.version == intent.version
                    ),
                    None,
                )
                if version is None:
                    return ChatResult(
                        message="Укажите точную версию кадра для согласования.",
                        project=snapshot,
                    )
                version = self.frames.approve(owner, version.id, expected=expected)
                return FrameChatResult(
                    message="Кадр утверждён.",
                    project=self.get_project_status(*args),
                    frame=version,
                )
            base = None
            if intent.action == "edit_frame":
                base = (
                    intent.version
                    or current.approved_version
                    or next(
                        (
                            item.version
                            for item in reversed(current.versions)
                            if item.current
                        ),
                        None,
                    )
                )
                if base is None:
                    return ChatResult(
                        message="Сначала создайте ключевой кадр сцены.",
                        project=snapshot,
                    )
            jobs = self.frames.prepare(
                *args,
                number,
                FrameRequest(instruction=intent.instruction or text, base_version=base),
                expected=expected,
            )
            return FrameChatResult(
                message="Запросы кадров подготовлены. Подтвердите запуск.",
                project=self.get_project_status(*args),
                jobs=jobs,
            )
        if intent.action in {
            "generate_audio",
            "generate_animatic",
            "generate_video",
            "production",
        }:
            if intent.action == "production":
                return ProductionChatResult(
                    message="Медиаматериалы проекта",
                    project=snapshot,
                    media=self.production.status(*args),
                )
            if intent.action == "generate_audio":
                jobs = self.production.prepare_audio(
                    *args, intent.scene_number, AudioRequest()
                )
            elif intent.action == "generate_animatic":
                jobs = [self.production.prepare_animatic(*args)]
            else:
                jobs = self.production.prepare_video(
                    *args,
                    intent.scene_number,
                    VideoRequest(instruction=intent.instruction or text),
                )
            return ProductionChatResult(
                message="Подготовлены запросы. Подтвердите запуск.",
                project=self.get_project_status(*args),
                jobs=jobs,
                media=self.production.status(*args) if not jobs else None,
            )
        if intent.action in {
            "renders",
            "render_video",
            "revise_render",
            "approve_render",
            "restore_render",
        }:
            if intent.action == "renders":
                return RenderChatResult(
                    message="Версии финального монтажа",
                    project=snapshot,
                    renders=self.renders.list(*args),
                )
            if intent.action == "restore_render":
                result = self.renders.restore(*args, intent.version, expected=expected)
                return RenderChatResult(
                    message="Предыдущий вариант монтажа восстановлен.",
                    project=self.get_project_status(*args),
                    renders=[result],
                )
            if intent.action == "approve_render":
                if intent.version is None:
                    return RenderChatResult(
                        message="Выберите точную версию финального монтажа для согласования.",
                        project=snapshot,
                        renders=self.renders.list(*args),
                    )
                target = next(
                    (
                        item
                        for item in self.renders.list(*args)
                        if item.version == intent.version
                    ),
                    None,
                )
                if not target:
                    return ChatResult(
                        message="Укажите точную версию готового монтажа.",
                        project=snapshot,
                    )
                result = self.renders.approve(owner, target.id, expected=expected)
                return RenderChatResult(
                    message="Финальный монтаж утверждён.",
                    project=self.get_project_status(*args),
                    renders=[result],
                )
            request = None
            if intent.action == "revise_render":
                options = self.renders.options(*args)
                change = self.agent.adjust_mix(
                    intent.instruction or text, options, context
                )
                updates = change.model_dump(exclude={"reply"}, exclude_none=True)
                if not updates:
                    return ChatResult(
                        message=change.reply or "Уточните правку финального монтажа.",
                        project=snapshot,
                    )
                request = RenderRequest.model_validate(
                    {**options.model_dump(), **updates}
                )
            job = self.renders.prepare(*args, request, expected=expected)
            return RenderChatResult(
                message="Подготовлен запрос финального монтажа. Подтвердите запуск.",
                project=self.get_project_status(*args),
                jobs=[job],
                renders=[self.renders.get(owner, job.id)],
            )
        if intent.action == "approve":
            if snapshot.stage == Stage.CONCEPT_REVIEW:
                return self.approve_stage(
                    *args,
                    "concept",
                    snapshot.concept_version,
                    expected=expected,
                    message=text,
                )
            if snapshot.stage == Stage.SCRIPT_REVIEW:
                return self.approve_stage(
                    *args,
                    "script",
                    snapshot.storyboard_version,
                    expected=expected,
                    message=text,
                )
            if snapshot.stage in {Stage.RENDER_REVIEW, Stage.FINAL_APPROVED}:
                return RenderChatResult(
                    message="Выберите точную версию финального монтажа для согласования.",
                    project=snapshot,
                    renders=self.renders.list(*args),
                )
            raise WorkflowError("На текущем этапе нет материала для согласования.")
        if intent.action == "next":
            if snapshot.stage in {
                Stage.VIDEO_APPROVED,
                Stage.RENDER_REVIEW,
                Stage.FINAL_APPROVED,
            }:
                return RenderChatResult(
                    message="Финальный монтаж и монтажный пакет",
                    project=snapshot,
                    renders=self.renders.list(*args),
                )
            if snapshot.stage in {
                Stage.KEYFRAMES_APPROVED,
                Stage.AUDIO_REVIEW,
                Stage.ANIMATIC_REVIEW,
                Stage.ANIMATIC_APPROVED,
                Stage.VIDEO_REVIEW,
                Stage.VIDEO_APPROVED,
            }:
                return ProductionChatResult(
                    message="Выберите следующее действие производства.",
                    project=snapshot,
                    media=self.production.status(*args),
                )
            if snapshot.stage in {
                Stage.SCRIPT_APPROVED,
                Stage.KEYFRAMES_REVIEW,
                Stage.KEYFRAMES_APPROVED,
            }:
                return FrameChatResult(
                    message="Выберите сцены для генерации и согласования ключевых кадров.",
                    project=snapshot,
                    frames=self.frames.status(*args),
                )
            return self.generate_storyboard(*args, expected=expected)
        if intent.action == "status":
            return ChatResult(message=f"Этап: {snapshot.stage}", project=snapshot)
        return ChatResult(
            message=intent.reply or "Уточните действие.", project=snapshot
        )
