from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.api.main import create_app
from app.bot.main import AccessMiddleware, make_router, project_keyboard
from app.security.auth import telegram_allowed
from app.services.library import Library
from app.storage.local import LocalStorage
from app.workflow.engine import NotFound, WorkflowError


def test_fastapi_complete_flow(settings, studio):
    with TestClient(create_app(settings, studio)) as client:
        owner = {"Authorization": "Bearer " + "a" * 32}
        other = {"Authorization": "Bearer " + "b" * 32}
        assert client.get("/health").status_code == 200
        assert client.get("/projects").status_code == 401
        assert (
            client.post(
                "/projects",
                headers={"Authorization": "Bearer invalid"},
                json={"title": "x"},
            ).status_code
            == 401
        )
        response = client.post("/projects", headers=owner, json={"title": "API test"})
        assert response.status_code == 201
        pid = response.json()["id"]
        path = f"/projects/{pid}"
        assert client.get(path, headers=other).status_code == 404
        assert (
            client.post(
                path + "/idea",
                headers=owner,
                json={"text": "Низя в необычной ситуации"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                path + "/approve",
                headers=owner,
                json={"stage": "concept", "version": 1},
            ).status_code
            == 200
        )
        assert client.post(path + "/storyboard", headers=owner).status_code == 200
        assert (
            client.post(
                path + "/chat",
                headers=owner,
                json={"text": "В пятой сцене сделай камеру ближе"},
            ).json()["storyboard"]["version"]
            == 2
        )
        assert (
            client.get(path + "/storyboard?version=1", headers=owner).json()["version"]
            == 1
        )
        assert (
            client.post(
                path + "/approve", headers=owner, json={"stage": "script", "version": 1}
            ).status_code
            == 409
        )
        assert (
            client.post(
                path + "/approve", headers=owner, json={"stage": "script", "version": 2}
            ).json()["project"]["stage"]
            == "script_approved"
        )


def test_telegram_allowlist_and_button_registration(settings, studio):
    library = Library(studio.sessions, LocalStorage(settings.data_dir))
    assert telegram_allowed(settings, 11, "private")
    assert not telegram_allowed(settings, 22, "private")
    assert not telegram_allowed(settings, 11, "group")
    assert make_router(settings, studio, library).message.handlers
    project = studio.create_project(11, "Telegram")
    project = studio.submit_idea(11, project.id, "Идея").project
    keyboard = project_keyboard(project)
    assert keyboard.inline_keyboard[0][0].callback_data == f"ac:{project.id}:1"
    assert all(
        len(item.callback_data.encode()) <= 64
        for row in keyboard.inline_keyboard
        for item in row
    )


def test_reference_upload_isolated_and_requires_approval(settings, studio):
    library = Library(studio.sessions, LocalStorage(settings.data_dir))
    source = BytesIO()
    Image.new("RGB", (12, 12), "green").save(source, "PNG")
    ref = library.upload_reference(11, "nizya", source.getvalue())
    character = next(c for c in library.get(11)["characters"] if c["id"] == "nizya")
    assert character["reference_ids"] == []
    assert character["personality"] == ""
    with pytest.raises(NotFound):
        library.approve_reference(22, ref)
    library.approve_reference(11, ref)
    assert (
        ref
        in next(c for c in library.get(11)["characters"] if c["id"] == "nizya")[
            "reference_ids"
        ]
    )
    assert all(ref not in c["reference_ids"] for c in library.get(22)["characters"])
    with pytest.raises(WorkflowError):
        library.upload_reference(11, "nizya", b"not an image")
    with pytest.raises(NotFound):
        library.upload_reference(11, "../../elsewhere", source.getvalue())


def test_telegram_middleware_blocks_unauthorized_message(settings, monkeypatch):
    import asyncio
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock

    from aiogram.types import Chat, Message, User

    answer = AsyncMock()
    monkeypatch.setattr(Message, "answer", answer)
    execute = AsyncMock()
    middleware = AccessMiddleware(settings)

    def message(owner, chat_type):
        return Message(
            message_id=1,
            date=datetime.now(UTC),
            chat=Chat(id=owner, type=chat_type),
            from_user=User(id=owner, is_bot=False, first_name="Test"),
            text="/new Foo",
        )

    asyncio.run(middleware(execute, message(22, "private"), {}))
    execute.assert_not_awaited()
    answer.assert_awaited_once_with("Доступ запрещён")
    asyncio.run(middleware(execute, message(11, "group"), {}))
    execute.assert_not_awaited()
    asyncio.run(middleware(execute, message(11, "private"), {}))
    execute.assert_awaited_once()
