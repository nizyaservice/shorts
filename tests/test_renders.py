import asyncio
import itertools
import json
import subprocess
from io import BytesIO
from unittest.mock import AsyncMock
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from test_production import make_animatic, production_project, run_jobs  # noqa: F401

from app.api.main import create_app
from app.models.render import EffectPlacement, RenderRequest
from app.providers.media.mock import MockAudioProvider
from app.rendering.ffmpeg import probe
from app.rendering.subtitles import ass, build_cues, srt
from app.services.bootstrap import make_studio
from app.workers.main import notify
from app.workflow.engine import WorkflowError


@pytest.fixture
def ready_render(studio, production_project):  # noqa: F811
    pid = production_project
    audio, draft = make_animatic(studio, pid)
    clips = run_jobs(studio, studio.production.prepare_video(11, pid))
    for clip in clips:
        studio.production.approve(11, clip.version_id)
    assert studio.get_project_status(11, pid).stage == "video_approved"
    return pid, audio, draft, clips


def test_final_render_versioning_export_and_approval(studio, settings, ready_render):
    pid, audio, _draft, clips = ready_render
    auth = {"Authorization": "Bearer " + "a" * 32}
    other = {"Authorization": "Bearer " + "b" * 32}
    tone = MockAudioProvider().generate("mock", "Звук", "mock-nizya", {}).data
    image = BytesIO()
    Image.new("RGBA", (160, 80), (255, 0, 0, 180)).save(image, "PNG")
    with TestClient(create_app(settings, studio)) as client:
        path = f"/projects/{pid}/montage-media"
        params = {"kind": "music", "name": "Test music"}
        assert (
            client.post(path, params=params, headers=other, content=tone).status_code
            == 404
        )
        assert (
            client.post(path, params=params, headers=auth, content=b"fake").status_code
            == 422
        )
        response = client.post(path, params=params, headers=auth, content=tone)
        assert response.status_code == 201
        music = response.json()
        effect = studio.project_media.upload(11, pid, "sfx", "Акцент действия", tone)
        logo = studio.project_media.upload(
            11, pid, "logo", "Test logo", image.getvalue()
        )
        assert len(client.get(path, headers=auth).json()) == 3
        assert client.get(path, headers=other).status_code == 404
        with pytest.raises(WorkflowError):
            studio.renders.prepare(
                11,
                pid,
                RenderRequest(
                    effects=[
                        EffectPlacement(
                            media_id=effect.id, scene_number=1, offset_seconds=5
                        )
                    ]
                ),
            )
        another = studio.create_project(22, "Other").id
        foreign = studio.project_media.upload(22, another, "music", "Foreign", tone)
        with pytest.raises(WorkflowError):
            studio.renders.prepare(11, pid, RenderRequest(music_id=foreign.id))
        path = f"/projects/{pid}/renders"
        assert client.post(path, headers=other, json={}).status_code == 404
        # Project-independent approved artwork is frozen before worker startup.
        from test_brand import sample_image

        name = studio.branding.rename(11, "Nizya VPN")
        studio.branding.confirm(11, name["id"])
        card = studio.branding.upload(11, sample_image(), 2)
        studio.branding.confirm(11, card["id"])
        job = client.post(path, headers=auth, json={}).json()
        view = studio.renders.get(11, job["id"])
        assert view.end_card_id == card["id"] and view.end_card_seconds == 2
        assert view.duration_seconds == 17
        studio.branding.confirm(11, studio.branding.remove(11)["id"])
        assert view.music_id == music["id"] and view.logo_id == logo.id
        assert view.effects_count == 3
        studio.jobs.confirm(11, [job["id"]], notify=True)
        restarted = make_studio(settings)
        try:
            result = restarted.jobs.execute(11, job["id"])
            assert result.status == "succeeded", result
        finally:
            restarted.sessions.kw["bind"].dispose()
        render = studio.renders.get(11, result.version_id)
        assert render.version == 1 and render.current and not render.approved
        assert studio.get_project_status(11, pid).stage == "render_review"
        clarify = studio.chat(11, pid, "Утверждаю финальный монтаж")
        assert not clarify.jobs and not clarify.renders[0].approved
        bot = AsyncMock()
        asyncio.run(notify(studio, settings, bot))
        bot.send_message.assert_awaited_once()
        keyboard = bot.send_message.call_args.kwargs["reply_markup"]
        assert (
            keyboard.inline_keyboard[0][0].callback_data == f"rshow:{result.version_id}"
        )
        base = f"/renders/{render.id}"
        assert client.get(base, headers=other).status_code == 404
        assert client.post(base + "/approve", headers=other).status_code == 404
        assert client.get(base + "/files/final", headers=other).status_code == 404
        final = client.get(base + "/files/final", headers=auth)
        assert final.status_code == 200 and final.headers["content-type"] == "video/mp4"
        # Sample the area occupied by the red project logo during the story.
        pixel = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                "pipe:0",
                "-ss",
                "16",
                "-frames:v",
                "1",
                "-vf",
                "crop=32:32:900:130,scale=1:1",
                "-pix_fmt",
                "rgb24",
                "-f",
                "rawvideo",
                "-",
            ],
            input=final.content,
            capture_output=True,
            check=True,
        ).stdout
        assert tuple(pixel) == pytest.approx((35, 187, 90), abs=10)
        info = probe(final.content, "mp4", "video")
        assert (info["width"], info["height"], info["codec"], info["audio_codec"]) == (
            1080,
            1920,
            "h264",
            "aac",
        )
        assert info["fps"] == "24/1" and info["duration_seconds"] == pytest.approx(
            17, abs=0.1
        )
        preview = probe(
            client.get(base + "/files/preview", headers=auth).content, "mp4", "video"
        )
        assert (preview["width"], preview["height"]) == (360, 640)
        assert abs(render.metrics["normalization"]["output_lufs"] + 14) < 1
        with ZipFile(
            BytesIO(client.get(base + "/files/package", headers=auth).content)
        ) as archive:
            assert archive.testzip() is None
            timeline = json.loads(archive.read("timeline.json"))
            assert timeline["total_frames"] == 408
            assert timeline["brand_name"] == "Nizya VPN"
            assert timeline["end_card"]["start_frame"] == 360
            assert timeline["end_card"]["frame_count"] == 48
            assert archive.read(
                timeline["end_card"]["original_file"]
            ) == studio.branding.image(11, card["id"])
            assert (
                probe(archive.read(timeline["end_card"]["edit_file"]), "mp4", "video")[
                    "duration_seconds"
                ]
                == 2
            )
            assert len(timeline["scenes"]) == 3
            assert len(timeline["effects"]) == 3
            for scene, clip in zip(timeline["scenes"], clips, strict=True):
                assert scene["frame_count"] == 120
                assert (
                    archive.read(scene["original_file"])
                    == studio.production.file(11, clip.version_id)[0]
                )
                assert scene["edit_file"] in archive.namelist()
            assert archive.read("subtitles.srt").decode().count("-->") >= 2
            assert "media/mix.wav" in archive.namelist()
            root = ET.fromstring(archive.read("timeline.fcpxml"))
            assert root.attrib["version"] == "1.10"
            for media in root.findall(".//media-rep"):
                assert (
                    unquote(media.attrib["src"]).removeprefix("./")
                    in archive.namelist()
                )
            assert len(root.findall(".//spine/asset-clip")) == 4
            assert (
                root.find(".//spine/asset-clip[@name='End card']").attrib["offset"]
                == "15s"
            )
            assert {item.attrib["role"] for item in root.findall(".//audio")} == {
                "dialogue",
                "effects",
                "music",
            }
        assert client.post(base + "/approve", headers=auth).json()["approved"]
        assert studio.get_project_status(11, pid).stage == "final_approved"
        changed = studio.chat(11, pid, "Сделай музыку тише на 3 дБ")
        assert changed.renders[0].settings.music_gain_db == -25
        second = run_jobs(studio, changed.jobs)[0]
        assert studio.renders.get(11, second.version_id).end_card_id is None
        assert studio.renders.get(11, render.id).approved
        assert studio.renders.approve(11, second.version_id).version == 2
        restored = studio.chat(11, pid, "Верни предыдущий вариант финального монтажа")
        assert restored.renders[0].id == render.id and restored.renders[0].approved
        assert len(studio.renders.list(11, pid)) == 2
        assert studio.renders.options(11, pid).music_gain_db == -22
        studio.revise_scene(11, pid, 2, "Камера ближе")
        assert not studio.renders.get(11, render.id).current
        assert not studio.renders.get(11, second.version_id).current
        assert studio.production.get_version(11, audio[0].version_id).approved
        assert studio.production.get_version(11, clips[2].version_id).approved
        with pytest.raises(WorkflowError):
            studio.renders.approve(11, render.id)
        assert client.get(base + "/files/final", headers=auth).content == final.content


def test_render_queue_cancellation_and_staleness(studio, ready_render):
    pid, _, _, _ = ready_render
    job = studio.renders.prepare(11, pid)
    view = studio.renders.get(11, job.id)
    assert view.music_id is None and view.logo_id is None
    assert any("Фоновая музыка" in warning for warning in view.warnings)
    assert any("Логотип" in warning for warning in view.warnings)
    studio.jobs.confirm(11, [job.id])
    assert studio.jobs.cancel(11, job.id).status == "cancelled"
    assert studio.jobs.execute(11, job.id).status == "cancelled"
    job = studio.renders.prepare(11, pid)
    studio.jobs.confirm(11, [job.id])
    studio.revise_scene(11, pid, 2, "Камера ближе")
    assert studio.jobs.execute(11, job.id).status in {"cancelled", "failed"}
    assert not studio.renders.get(11, job.id).current


def test_subtitles_alignment_and_wrapping():
    text = "Это довольно длинная реплика, которую необходимо разделить на несколько коротких субтитров."
    line = {
        "text": text,
        "line": 1,
        "start_seconds": 2,
        "duration_seconds": 5,
        "alignment": {
            "characters": list(text),
            "character_start_times_seconds": [
                index * 0.04 for index in range(len(text))
            ],
            "character_end_times_seconds": [
                (index + 1) * 0.04 for index in range(len(text))
            ],
        },
    }
    timeline = {"scenes": [{"number": 1, "dialogues": [line]}]}
    cues = build_cues(timeline)
    assert len(cues) >= 2
    assert cues[0]["start_ms"] == 2000
    assert cues[-1]["end_ms"] == 2000 + len(text) * 40
    assert all(len(cue["text"].splitlines()) <= 2 for cue in cues)
    assert all(a["end_ms"] <= b["start_ms"] for a, b in itertools.pairwise(cues))
    assert "00:00:02,000 -->" in srt(cues)
    assert "Dialogue: 0,0:00:02.00" in ass(cues)
    line["alignment"] = None
    assert build_cues(timeline)[-1]["end_ms"] == 7000
