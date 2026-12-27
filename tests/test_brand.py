from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.api.main import create_app
from app.services.branding import check_length
from app.workflow.engine import Conflict, NotFound, WorkflowError


def sample_image():
    image = BytesIO()
    Image.new("RGB", (270, 480), (35, 187, 90)).save(image, "PNG")
    return image.getvalue()


def test_brand_review_and_ownership(studio, settings):
    auth = {"Authorization": "Bearer " + "a" * 32}
    other = {"Authorization": "Bearer " + "b" * 32}
    with TestClient(create_app(settings, studio)) as client:
        path = "/library/brand"
        assert client.get("/library").status_code == 401
        before = client.get("/library", headers=auth).json()
        proposal = client.post(
            path + "/name", headers=auth, json={"title": "Nizya VPN"}
        )
        assert proposal.status_code == 201
        key = proposal.json()["id"]
        assert client.get("/library", headers=auth).json() == before
        assert client.post(f"{path}/{key}/confirm", headers=other).status_code == 404
        assert client.post(f"{path}/{key}/confirm", headers=auth).json()["confirmed"]
        assert (
            client.get("/library", headers=auth).json()["brand"]["name"] == "Nizya VPN"
        )
        assert (
            client.get("/library", headers=other).json()["brand"]["name"]
            == before["brand"]["name"]
        )
        assert (
            client.post(path + "/end-card", headers=auth, content=b"fake").status_code
            == 422
        )
        assert (
            client.post(
                path + "/end-card?seconds=0", headers=auth, content=sample_image()
            ).status_code
            == 422
        )
        card = client.post(
            path + "/end-card", headers=auth, content=sample_image()
        ).json()
        assert (
            studio._snapshot(11, studio.create_project(11, "One").id)[1]["brand"][
                "end_card"
            ]
            is None
        )
        image_path = f"{path}/{card['id']}/image"
        assert client.get(image_path, headers=other).status_code == 404
        assert client.get(image_path, headers=auth).content.startswith(
            bytes.fromhex("89504e47")
        )
        studio.branding.confirm(11, card["id"])
        current = client.get("/library", headers=auth).json()
        assert current["characters"] == before["characters"]
        assert current["brand"]["end_card"]["id"] == card["id"]
        assert current["brand"]["max_story_seconds"] == 58
        assert client.get("/library", headers=other).json()["brand"]["end_card"] is None
        pid = studio.create_project(11, "Two").id
        concept = studio.submit_idea(11, pid, "Идея").concept
        assert "Nizya VPN" in concept.brand_integration
        assert (
            studio._snapshot(11, pid)[1]["brand"]["end_card"]["duration_seconds"] == 2
        )
        check_length(58, current["brand"]["end_card"])
        with pytest.raises(WorkflowError):
            check_length(58.1, current["brand"]["end_card"])


def test_confirm_specific_brand_version_only(studio):
    draft = studio.branding.upload(11, sample_image(), 3)
    stale = studio.branding.upload(11, sample_image(), 4)
    with pytest.raises(NotFound):
        studio.branding.confirm(22, draft["id"])
    studio.branding.confirm(11, draft["id"])
    assert studio.branding.confirm(11, draft["id"])["confirmed"]
    with pytest.raises(Conflict):
        studio.branding.confirm(11, stale["id"])
    off = studio.branding.remove(11)
    assert studio.branding.confirm(11, off["id"])["duration_seconds"] == 0
    with pytest.raises(Conflict):
        studio.branding.confirm(11, draft["id"])
    assert studio.branding.image(11, draft["id"])
    with pytest.raises(WorkflowError):
        studio.branding.rename(11, "  ")


def test_telegram_card_caption(settings, studio, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from aiogram.types import Message

    from app.bot.main import make_router
    from app.services.library import Library
    from app.storage.local import LocalStorage

    router = make_router(
        settings, studio, Library(studio.sessions, LocalStorage(settings.data_dir))
    )
    reply = AsyncMock()
    monkeypatch.setattr(Message, "reply", reply)
    bot = AsyncMock()
    bot.download.side_effect = lambda key, destination: destination.write(
        sample_image()
    )
    msg = Message.model_validate(
        {
            "message_id": 1,
            "date": 1000,
            "chat": {"id": 11, "type": "private"},
            "from": {"id": 11, "is_bot": False, "first_name": "Test"},
            "caption": "/endcard 3",
            "document": {
                "file_id": "png",
                "file_unique_id": "id",
                "file_size": len(sample_image()),
            },
        }
    )
    asyncio.run(router.propagate_event("message", msg, bot=bot))
    button = reply.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
    prefix, key = button.callback_data.split(":")
    assert prefix == "brandok"
    assert studio.branding.confirm(11, key)["duration_seconds"] == 3
