import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.bot.memory import show_note
from app.services.bootstrap import make_studio
from app.workflow.engine import Conflict, NotFound, WorkflowError


def test_future_projects_only_and_persistence(studio, settings):
    origin = studio.create_project(11, "Первый")
    text = "Для эмоциональных реплик используй крупный план."
    draft = studio.chat(11, origin.id, f"Запомни для следующих роликов: {text}").note
    assert draft.status == "draft" and draft.text == text
    early = studio.create_project(11, "До подтверждения")
    active = studio.memory.confirm(11, draft.id)
    assert active.project_id == origin.id and active.status == "active"
    assert studio.memory.confirm(11, draft.id).confirmed_at.replace(
        tzinfo=None
    ) == active.confirmed_at.replace(tzinfo=None)
    restarted = make_studio(settings)
    try:
        for pid in (origin.id, early.id):
            assert not restarted._snapshot(11, pid)[1]["brand"]["director_notes"]
        pid = restarted.create_project(11, "Следующий").id
        assert restarted._snapshot(11, pid)[1]["brand"]["director_notes"] == [text]
        restarted.submit_idea(11, pid, "Пример")
        restarted.approve_stage(11, pid, "concept", 1)
        board = restarted.generate_storyboard(11, pid).storyboard
        assert (
            text in board.scenes[0].image_prompt
            and text in board.scenes[0].video_prompt
        )
        assert text not in board.scenes[0].dialogues[0].text
        other = restarted.create_project(22, "Чужой")
        assert not restarted._snapshot(22, other.id)[1]["brand"]["director_notes"]
        assert not restarted.memory.history(22)
        for action in (restarted.memory.confirm, restarted.memory.disable):
            with pytest.raises(NotFound):
                action(22, draft.id)
        disabled = restarted.memory.disable(11, draft.id)
        assert disabled.status == "disabled" and disabled.confirmed_at
        with pytest.raises(Conflict):
            restarted.memory.confirm(11, draft.id)
        assert not restarted._snapshot(11, pid)[1]["brand"]["director_notes"]
        assert restarted.get_storyboard(11, pid) == board
    finally:
        restarted.sessions.kw["bind"].dispose()


def test_explicit_revision_memory_and_telegram(studio, script):
    pid, _ = script
    studio.chat(11, pid, "В третьей сцене сделай камеру ближе")
    assert not studio.memory.history(11)
    revision = studio.history(11, pid)["revisions"][0]
    with pytest.raises(Conflict):
        studio.memory.propose(11, revision_id=revision["id"])
    studio.chat(11, pid, "В пятой сцене сделай камеру ближе")
    approved = studio.approve_stage(11, pid, "script", 3)
    assert not studio.memory.history(11)
    assert set(approved.approved_revisions) == {3, 5}
    assert approved.approved_revisions[3] == revision["id"]
    latest = studio.chat(11, pid, "Запомни эту правку для следующих роликов").note
    assert latest.revision_id == approved.approved_revisions[5]
    assert latest.status == "draft"
    studio.create_project(11, "Другой")
    draft = studio.memory.propose(11, revision_id=revision["id"])
    assert draft.project_id == pid and draft.text == revision["instruction"]
    message = AsyncMock()
    asyncio.run(show_note(message, draft))
    buttons = message.answer.call_args.kwargs["reply_markup"].inline_keyboard
    assert buttons[0][0].callback_data == f"noteok:{draft.id}"
    assert buttons[1][0].callback_data == f"noteoff:{draft.id}"
    studio.memory.disable(11, draft.id)
    revised = studio.memory.propose(
        11, text="Показывать эмоции крупным планом", revision_id=revision["id"]
    )
    assert revised.status == "draft" and revised.text != draft.text
    with pytest.raises(NotFound):
        studio.memory.propose(22, revision_id=revision["id"])
    assert studio.memory.confirm(11, revised.id).status == "active"
    assert studio.get_storyboard(11, pid).approved


def test_memory_api_and_duplicates(studio, settings):
    auth = {"Authorization": "Bearer " + "a" * 32}
    other = {"Authorization": "Bearer " + "b" * 32}
    pid = studio.create_project(11, "Ролик").id
    with TestClient(create_app(settings, studio)) as client:
        path = f"/projects/{pid}/notes"
        assert client.get("/library/notes").status_code == 401
        assert (
            client.post(path, headers=other, json={"text": "Свет"}).status_code == 404
        )
        assert (
            client.post(
                path, headers=auth, json={"text": "Свет", "confirmed": True}
            ).status_code
            == 422
        )
        draft = client.post(path, headers=auth, json={"text": "Мягкий свет"}).json()
        assert draft["status"] == "draft"
        url = "/library/notes/" + draft["id"]
        assert client.post(url + "/confirm", headers=other).status_code == 404
        assert client.post(url + "/confirm", headers=auth).json()["status"] == "active"
        duplicate = studio.memory.propose(11, pid, "МЯГКИЙ   свет")
        with pytest.raises(Conflict):
            studio.memory.confirm(11, duplicate.id)
        assert (
            client.post(url + "/disable", headers=auth).json()["status"] == "disabled"
        )
        assert len(client.get("/library/notes", headers=auth).json()) == 2
        assert not client.get("/library/notes", headers=other).json()
        for value in (" ", "x" * 401):
            with pytest.raises(WorkflowError):
                studio.memory.propose(11, pid, value)


def test_parallel_confirmation_and_limit(studio):
    from concurrent.futures import ThreadPoolExecutor

    pid = studio.create_project(11, "Память").id
    rules = [studio.memory.propose(11, pid, f"Правило {i}") for i in range(21)]
    for item in rules[:19]:
        studio.memory.confirm(11, item.id)

    def try_confirm(note):
        try:
            return studio.memory.confirm(11, note.id).status
        except Conflict:
            return "limit"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(try_confirm, rules[19:])) == ["active", "limit"]
    assert sum(item.status == "active" for item in studio.memory.history(11)) == 20
