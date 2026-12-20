import pytest
from sqlalchemy import select

from app.models.db import Approval, Dialogue, SceneVersion, StoryboardScene
from app.providers.mock import MockProvider
from app.services.bootstrap import make_studio
from app.workflow.engine import Conflict, NotFound, WorkflowError


def test_create_project_and_concept(studio):
    project = studio.create_project(11, "Shorts #1")
    assert project.stage == "idea"
    assert studio.get_project_status(11).id == project.id
    result = studio.chat(11, None, "Низя и Можна попадают в историю")
    assert result.project.stage == "concept_review"
    assert result.concept.characters == ["nizya", "mozhna"]
    assert result.concept.duration_seconds == 48
    revised = studio.submit_idea(11, project.id, "Сделай хук ярче")
    assert revised.project.concept_version == 2
    assert len(studio.history(11, project.id)["concepts"]) == 2
    with pytest.raises(Conflict):
        studio.approve_stage(11, project.id, "concept", 1)


def test_transition_and_pause(studio):
    project = studio.create_project(11, "Тест")
    with pytest.raises(WorkflowError):
        studio.generate_storyboard(11, project.id)
    studio.pause(11, project.id, True)
    with pytest.raises(WorkflowError):
        studio.submit_idea(11, project.id, "Идея")
    studio.pause(11, project.id, False)
    studio.submit_idea(11, project.id, "Идея")
    with pytest.raises(WorkflowError):
        studio.approve_stage(11, project.id, "script", 1)
    studio.approve_stage(11, project.id, "concept", 1)
    assert studio.generate_storyboard(11, project.id).project.stage == "script_review"
    with pytest.raises(WorkflowError):
        studio.generate_storyboard(11, project.id)


def test_scene_revision_history_and_approval(studio, script):
    pid, first = script
    assert len(first.scenes) == 12
    assert first.duration_seconds == 48
    assert all(3 <= scene.duration_seconds <= 5 for scene in first.scenes)
    original_approval = studio.approve_stage(11, pid, "script", first.version)
    assert original_approval.project.stage == "script_approved"
    result = studio.chat(
        11, pid, "Переделай третью сцену. Низя должна выглядеть удивлённой"
    )
    second = result.storyboard
    assert result.project.stage == "script_review"
    assert second.version == 2 and not second.approved
    assert second.scenes[2].version == 2
    assert second.scenes[2].scene_id == first.scenes[2].scene_id
    assert "удивлённой" in second.scenes[2].action
    assert second.scenes[:2] == first.scenes[:2]
    assert second.scenes[3:] == first.scenes[3:]
    assert studio.get_storyboard(11, pid, 1).scenes == first.scenes
    assert studio.get_storyboard(11, pid, 1).approved
    history = studio.history(11, pid)
    assert history["storyboards"] == [
        {"version": 1, "approved": True},
        {"version": 2, "approved": False},
    ]
    invalidated = history["revisions"][0]["invalidated"]
    assert {"keyframe", "video", "render"} <= set(invalidated)
    assert "audio" not in invalidated
    with pytest.raises(Conflict):
        studio.approve_stage(11, pid, "script", 1)
    studio.approve_stage(11, pid, "script", 2)
    restored = studio.restore_scene(11, pid, 3, 1).storyboard
    assert restored.version == 3 and restored.scenes[2].version == 3
    assert restored.scenes[2].action == first.scenes[2].action
    assert restored.scenes[3:] == first.scenes[3:]
    with studio.sessions() as session:
        assert len(session.scalars(select(SceneVersion)).all()) == 14
        assert len(session.scalars(select(Approval)).all()) == 3
        assert session.scalars(select(Dialogue)).all()
        assert len(session.scalars(select(StoryboardScene)).all()) == 36


def test_dialogue_only_dependency_plan(studio, script):
    pid, first = script
    second = studio.revise_scene(
        11, pid, 1, "Замени реплику Низи на «Привет!»"
    ).storyboard
    before, after = first.scenes[0], second.scenes[0]
    assert after.dialogues[0].text == "Привет!"
    assert before.image_prompt == after.image_prompt
    assert before.video_prompt == after.video_prompt
    invalidated = studio.history(11, pid)["revisions"][0]["invalidated"]
    assert {"audio", "subtitles", "lip_sync", "timing_review", "render"} <= set(
        invalidated
    )
    assert not {"keyframe", "video"} & set(invalidated)


def test_project_owner_access(studio, script):
    pid, _ = script
    assert studio.list_projects(22) == []
    for method, args in [
        (studio.get_project_status, ()),
        (studio.get_storyboard, ()),
        (studio.history, ()),
        (studio.select_project, ()),
        (studio.revise_scene, (1, "правка")),
        (studio.approve_stage, ("script", 1)),
        (studio.pause, (True,)),
    ]:
        with pytest.raises(NotFound):
            method(22, pid, *args)


def test_concurrent_pause_rejects_late_generation(studio, script):
    pid, board = script

    class PausingProvider(MockProvider):
        def revise_scene(self, scene, instruction, context):
            studio.pause(11, pid, True)
            return super().revise_scene(scene, instruction, context)

    studio.agent = PausingProvider()
    with pytest.raises(Conflict):
        studio.revise_scene(11, pid, 3, "Камера ближе")
    assert studio.get_storyboard(11, pid).version == board.version
    assert studio.get_project_status(11, pid).paused


def test_invalid_provider_result_does_not_transition(studio):
    class BadProvider(MockProvider):
        def script(self, concept, context):
            result = super().script(concept, context)
            result.scenes.pop()
            return result

    studio.agent = BadProvider()
    pid = studio.create_project(11, "Неверная длительность").id
    studio.submit_idea(11, pid, "Идея")
    studio.approve_stage(11, pid, "concept", 1)
    with pytest.raises(WorkflowError):
        studio.generate_storyboard(11, pid)
    assert studio.get_project_status(11, pid).stage == "script_pending"


def test_restart_preserves_active_project_and_history(studio, settings, script):
    pid, first = script
    studio.revise_scene(11, pid, 3, "Камера ближе")
    restarted = make_studio(settings)
    try:
        assert restarted.get_project_status(11).id == pid
        assert restarted.get_storyboard(11, pid, 1) == first
        assert restarted.get_storyboard(11, pid).version == 2
    finally:
        restarted.sessions.kw["bind"].dispose()


def test_global_rule_is_not_a_local_revision(studio, script):
    pid, first = script
    result = studio.chat(
        11, pid, "Во всех роликах Низя всегда должна носить красную куртку"
    )
    assert "глобальные правила" in result.message
    assert studio.get_storyboard(11, pid) == first


def test_paused_chat_does_not_call_agent(studio, script):
    from unittest.mock import Mock

    pid, _ = script
    studio.pause(11, pid, True)
    studio.agent = Mock()
    with pytest.raises(WorkflowError):
        studio.chat(11, pid, "В третьей сцене сделай камеру ближе")
    studio.agent.interpret.assert_not_called()
