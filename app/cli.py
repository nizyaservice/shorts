import argparse
import json
from pathlib import Path
from time import monotonic, sleep

from pydantic import BaseModel, ValidationError

from app.config.logging import configure_events, event
from app.config.settings import Settings
from app.models.media import (
    AudioRequest,
    FrameRequest,
    VideoRequest,
    VoiceRequest,
    VoiceSettings,
)
from app.models.render import RenderRequest
from app.services.bootstrap import make_studio
from app.services.library import Library
from app.storage.local import MAX_REFERENCE_BYTES, MAX_UPLOAD_BYTES, LocalStorage
from app.workflow.engine import WorkflowError


def display(result):
    def serialize(value):
        if isinstance(value, BaseModel):
            return value.model_dump(mode="json")
        raise TypeError(type(value))

    print(json.dumps(result, ensure_ascii=False, indent=2, default=serialize))


def wait_demo_job(studio, owner, job_id):
    deadline = monotonic() + (
        1800 if studio.jobs.get(owner, job_id).operation == "render" else 180
    )
    while monotonic() < deadline:
        job = studio.jobs.get(owner, job_id)
        if job.status == "ready":
            job = studio.jobs.execute(owner, job_id)
        if job.status == "succeeded":
            return job
        if job.status in {"failed", "unknown", "cancelled", "abandoned"}:
            raise WorkflowError(
                job.error or f"Запрос завершился со статусом {job.status}"
            )
        sleep(0.2)
    raise WorkflowError("Не удалось дождаться результата демо. Проверьте очередь.")


def main():
    configure_events()
    parser = argparse.ArgumentParser(
        prog="nizya", description="Nizya Studio — локальный интерфейс оператора"
    )
    parser.add_argument("--owner", type=int, default=1)
    parser.add_argument("--project", help="ID проекта; по умолчанию активный проект")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("new").add_argument("title")
    for name in (
        "projects",
        "status",
        "concept",
        "next",
        "history",
        "stop",
        "resume",
        "library",
        "memory",
        "demo",
        "frame-demo",
        "production-demo",
        "render-demo",
        "render-list",
        "montage-media",
        "production",
        "jobs",
        "costs",
        "worker-drain",
        "animatic-prepare",
    ):
        commands.add_parser(name)
    remember = commands.add_parser("remember")
    remember.add_argument("text", nargs="?")
    remember.add_argument("--revision")
    for action in ("memory-confirm", "memory-disable"):
        commands.add_parser(action).add_argument("id")
    commands.add_parser("brand-name").add_argument("name")
    card = commands.add_parser("end-card")
    card.add_argument("file", type=Path)
    card.add_argument("--seconds", type=int, default=2)
    commands.add_parser("end-card-off")
    commands.add_parser("brand-confirm").add_argument("id")
    commands.add_parser("select").add_argument("id")
    for name in ("chat", "idea"):
        commands.add_parser(name).add_argument("text")
    commands.add_parser("storyboard").add_argument("--version", type=int)
    approve = commands.add_parser("approve")
    approve.add_argument("stage", choices=["concept", "script"])
    approve.add_argument("version", type=int)
    revise = commands.add_parser("revise")
    revise.add_argument("number", type=int)
    revise.add_argument("text")
    restore = commands.add_parser("restore")
    restore.add_argument("number", type=int)
    restore.add_argument("--version", type=int)
    reference = commands.add_parser("reference")
    reference.add_argument("character", choices=["nizya", "mozhna"])
    reference.add_argument("file", type=Path)
    commands.add_parser("approve-reference").add_argument("id")
    frames = commands.add_parser("frames")
    frames.add_argument("--scene", type=int)
    prepare = commands.add_parser("frame-prepare")
    prepare.add_argument("number", type=int)
    prepare.add_argument("--variants", type=int, default=1)
    prepare.add_argument("--provider", choices=["mock", "openai", "gemini"])
    prepare.add_argument("--slot", choices=["start", "end"], default="start")
    prepare.add_argument("--base-version", type=int)
    prepare.add_argument("--instruction", default="")
    for name in ("frame-run", "frame-approve", "frame-job"):
        commands.add_parser(name).add_argument("id")
    commands.add_parser("frame-jobs")
    commands.add_parser("image-costs")
    reconcile = commands.add_parser("frame-reconcile")
    reconcile.add_argument("id")
    reconcile.add_argument("--checked-provider", action="store_true", required=True)
    frame_restore = commands.add_parser("frame-restore")
    frame_restore.add_argument("number", type=int)
    frame_restore.add_argument("--version", type=int)
    frame_restore.add_argument("--slot", choices=["start", "end"], default="start")
    download = commands.add_parser("frame-download")
    download.add_argument("id")
    download.add_argument("file", type=Path)
    audio = commands.add_parser("audio-prepare")
    audio.add_argument("--scene", type=int)
    audio.add_argument("--line", type=int)
    audio.add_argument("--provider", choices=["mock", "elevenlabs"])
    video = commands.add_parser("video-prepare")
    video.add_argument("--scene", type=int)
    video.add_argument("--provider", choices=["mock", "fal"])
    video.add_argument("--instruction", default="")
    video.add_argument("--end-frame", action="store_true")
    video.add_argument("--duration", type=int)
    video.add_argument("--cfg-scale", type=float)
    video.add_argument("--negative-prompt")
    video.add_argument(
        "--generate-audio", action=argparse.BooleanOptionalAction, default=None
    )
    voice = commands.add_parser("voice-set")
    voice.add_argument("character", choices=["nizya", "mozhna"])
    voice.add_argument("voice_id")
    voice.add_argument("--settings", default="{}")
    voice.add_argument("--confirm", action="store_true", required=True)
    commands.add_parser("job-confirm").add_argument("ids", nargs="+")
    for name in ("job-status", "job-cancel", "media-approve"):
        commands.add_parser(name).add_argument("id")
    reconcile_job = commands.add_parser("job-reconcile")
    reconcile_job.add_argument("id")
    reconcile_job.add_argument("--checked-provider", action="store_true")
    media_download = commands.add_parser("media-download")
    media_download.add_argument("id")
    media_download.add_argument("file", type=Path)
    render = commands.add_parser("render-prepare")
    render.add_argument(
        "--options", help="JSON с параметрами монтажа; остальные настройки сохраняются"
    )
    restore_render = commands.add_parser("render-restore")
    restore_render.add_argument("--version", type=int)
    for name in ("render-status", "render-approve"):
        commands.add_parser(name).add_argument("id")
    render_download = commands.add_parser("render-download")
    render_download.add_argument("id")
    render_download.add_argument(
        "kind",
        choices=[
            "final",
            "preview",
            "subtitles",
            "timeline",
            "fcpxml",
            "package",
            "mix",
        ],
    )
    render_download.add_argument("file", type=Path)
    upload = commands.add_parser("montage-upload")
    upload.add_argument("kind", choices=["music", "sfx", "logo"])
    upload.add_argument("name")
    upload.add_argument("file", type=Path)
    args = parser.parse_args()
    settings = Settings()
    studio = make_studio(settings)
    library = Library(studio.sessions, LocalStorage(settings.data_dir))
    owner, project = args.owner, args.project
    common = (owner, project)
    try:
        match args.command:
            case "new":
                result = studio.create_project(owner, args.title)
            case "projects":
                result = studio.list_projects(owner)
            case "select":
                result = studio.select_project(owner, args.id)
            case "status":
                result = studio.get_project_status(*common)
            case "idea":
                result = studio.submit_idea(*common, args.text)
            case "concept":
                result = studio.get_concept(*common)
            case "chat":
                result = studio.chat(*common, args.text)
            case "next":
                result = studio.generate_storyboard(*common)
            case "storyboard":
                result = studio.get_storyboard(*common, args.version)
            case "approve":
                result = studio.approve_stage(*common, args.stage, args.version)
            case "revise":
                result = studio.revise_scene(*common, args.number, args.text)
            case "restore":
                result = studio.restore_scene(*common, args.number, args.version)
            case "history":
                result = studio.history(*common)
            case "stop" | "resume":
                result = studio.pause(*common, args.command == "stop")
            case "remember":
                result = studio.memory.propose(*common, args.text, args.revision)
            case "memory":
                result = studio.memory.history(owner)
            case "memory-confirm":
                result = studio.memory.confirm(owner, args.id)
            case "memory-disable":
                result = studio.memory.disable(owner, args.id)
            case "brand-name":
                result = studio.branding.rename(owner, args.name)
            case "end-card":
                if args.file.stat().st_size > MAX_REFERENCE_BYTES:
                    raise WorkflowError("Файл должен быть не более 10 МБ.")
                result = studio.branding.upload(
                    owner, args.file.read_bytes(), args.seconds
                )
            case "end-card-off":
                result = studio.branding.remove(owner)
            case "brand-confirm":
                result = studio.branding.confirm(owner, args.id)
            case "library":
                result = library.get(owner)
            case "reference":
                if args.file.stat().st_size > MAX_REFERENCE_BYTES:
                    raise WorkflowError("Референс должен быть не более 10 МБ.")
                result = {
                    "reference_id": library.upload_reference(
                        owner, args.character, args.file.read_bytes()
                    ),
                    "status": "pending",
                }
            case "approve-reference":
                library.approve_reference(owner, args.id)
                result = {"approved": args.id}
            case "frames":
                result = studio.frames.status(*common, args.scene)
            case "frame-prepare":
                result = studio.frames.prepare(
                    *common,
                    args.number,
                    FrameRequest(
                        provider=args.provider,
                        variants=args.variants,
                        instruction=args.instruction,
                        base_version=args.base_version,
                        slot=args.slot,
                    ),
                )
            case "frame-run":
                result = studio.frames.run(owner, args.id)
            case "frame-job":
                result = studio.frames.get_job(owner, args.id)
            case "frame-jobs":
                result = studio.frames.jobs(*common)
            case "image-costs":
                result = studio.frames.costs(*common)
            case "frame-approve":
                result = studio.frames.approve(owner, args.id)
            case "frame-restore":
                result = studio.frames.restore(
                    *common, args.number, args.version, slot=args.slot
                )
            case "frame-reconcile":
                result = studio.frames.close_unknown(owner, args.id)
            case "frame-download":
                content = studio.frames.file(owner, args.id)
                with args.file.open("xb") as output:
                    output.write(content)
                result = {"file": str(args.file)}
            case "voice-set":
                result = library.set_voice(
                    owner,
                    args.character,
                    VoiceRequest(
                        voice_id=args.voice_id,
                        settings=VoiceSettings.model_validate_json(args.settings),
                        confirmed=args.confirm,
                    ),
                )
            case "production":
                result = studio.production.status(*common)
            case "audio-prepare":
                result = studio.production.prepare_audio(
                    *common,
                    args.scene,
                    AudioRequest(provider=args.provider, line=args.line),
                )
            case "animatic-prepare":
                result = studio.production.prepare_animatic(*common)
            case "video-prepare":
                result = studio.production.prepare_video(
                    *common,
                    args.scene,
                    VideoRequest(
                        provider=args.provider,
                        instruction=args.instruction,
                        use_end_frame=args.end_frame,
                        duration=args.duration,
                        cfg_scale=args.cfg_scale,
                        negative_prompt=args.negative_prompt,
                        generate_audio=args.generate_audio,
                    ),
                )
            case "jobs":
                result = studio.jobs.list(*common)
            case "job-confirm":
                result = studio.jobs.confirm(owner, args.ids)
            case "job-status":
                result = studio.jobs.get(owner, args.id)
            case "job-cancel":
                result = studio.jobs.cancel(owner, args.id)
            case "job-reconcile":
                result = studio.jobs.reconcile(owner, args.id, args.checked_provider)
            case "worker-drain":
                if (
                    settings.agent_mode != "mock"
                    or settings.image_provider != "mock"
                    or settings.audio_provider != "mock"
                    or settings.video_provider != "mock"
                ):
                    raise WorkflowError(
                        "Для ручного тестового запуска используйте mock-конфигурацию."
                    )
                result = {"processed": studio.jobs.drain_ready(owner)}
            case "media-approve":
                result = studio.production.approve(owner, args.id)
            case "media-download":
                content, _ = studio.production.file(owner, args.id)
                with args.file.open("xb") as output:
                    output.write(content)
                result = {"file": str(args.file)}
            case "montage-upload":
                limit = MAX_REFERENCE_BYTES if args.kind == "logo" else MAX_UPLOAD_BYTES
                if args.file.stat().st_size > limit:
                    raise WorkflowError("Файл превышает лимит загрузки.")
                result = studio.project_media.upload(
                    *common, args.kind, args.name, args.file.read_bytes()
                )
            case "montage-media":
                result = studio.project_media.list(*common)
            case "render-prepare":
                if args.options and not isinstance(json.loads(args.options), dict):
                    raise WorkflowError("Параметры монтажа должны быть объектом JSON.")
                request = (
                    RenderRequest.model_validate(
                        {
                            **studio.renders.options(*common).model_dump(),
                            **json.loads(args.options),
                        }
                    )
                    if args.options
                    else None
                )
                result = studio.renders.prepare(*common, request)
            case "render-list":
                result = studio.renders.list(*common)
            case "render-status":
                result = studio.renders.get(owner, args.id)
            case "render-approve":
                result = studio.renders.approve(owner, args.id)
            case "render-restore":
                result = studio.renders.restore(*common, args.version)
            case "render-download":
                artifact = studio.renders.artifact(owner, args.id, args.kind)
                studio.renders.storage.copy_to(artifact["key"], args.file)
                result = {"file": str(args.file), "size": artifact["size"]}
            case "production-demo" | "render-demo":
                if any(
                    mode != "mock"
                    for mode in (
                        settings.agent_mode,
                        settings.image_provider,
                        settings.audio_provider,
                        settings.video_provider,
                    )
                ):
                    raise WorkflowError(
                        "Демо производства доступно только в mock-режиме."
                    )
                project = studio.create_project(owner, "Демо озвучки и видео")
                common = (owner, project.id)
                studio.submit_idea(*common, "Низя объясняет Можне новую ситуацию")
                studio.approve_stage(*common, "concept", 1)
                board = studio.generate_storyboard(*common).storyboard
                studio.approve_stage(*common, "script", board.version)
                frame_jobs = [
                    studio.frames.prepare(*common, scene.number, FrameRequest())[0]
                    for scene in board.scenes
                ]
                studio.jobs.confirm(owner, [job.id for job in frame_jobs])
                for job in frame_jobs:
                    completed = wait_demo_job(studio, owner, job.id)
                    studio.frames.approve(owner, completed.version_id)
                audio_jobs = studio.production.prepare_audio(*common)
                if audio_jobs:
                    studio.jobs.confirm(owner, [job.id for job in audio_jobs])
                for job in audio_jobs:
                    completed = wait_demo_job(studio, owner, job.id)
                    studio.production.approve(owner, completed.version_id)
                animatic_job = studio.production.prepare_animatic(*common)
                studio.jobs.confirm(owner, [animatic_job.id])
                animatic = wait_demo_job(studio, owner, animatic_job.id)
                studio.production.approve(owner, animatic.version_id)
                video_jobs = studio.production.prepare_video(*common)
                studio.jobs.confirm(owner, [job.id for job in video_jobs])
                for job in video_jobs:
                    completed = wait_demo_job(studio, owner, job.id)
                    studio.production.approve(owner, completed.version_id)
                if args.command == "render-demo":
                    # Demo-only attachments are explicitly labelled mock, never brand canon.
                    from io import BytesIO

                    from PIL import Image, ImageDraw

                    from app.providers.media.mock import MockAudioProvider

                    tone = (
                        MockAudioProvider()
                        .generate("mock", "Тестовая подложка", "mock-nizya", {})
                        .data
                    )
                    studio.project_media.upload(*common, "music", "Mock music", tone)
                    studio.project_media.upload(*common, "sfx", "Акцент действия", tone)
                    logo = Image.new("RGBA", (240, 100), (180, 130, 250, 210))
                    ImageDraw.Draw(logo).text(
                        (24, 28), "MOCK", fill="black", font_size=32
                    )
                    image = BytesIO()
                    logo.save(image, "PNG")
                    studio.project_media.upload(
                        *common, "logo", "Mock logo", image.getvalue()
                    )
                    job = studio.renders.prepare(*common)
                    studio.jobs.confirm(owner, [job.id])
                    completed = wait_demo_job(studio, owner, job.id)
                    final = studio.renders.approve(owner, completed.version_id)
                    result = {
                        "project": studio.get_project_status(*common),
                        "render": final,
                        "costs": studio.budget.costs(*common),
                    }
                else:
                    result = {
                        "project": studio.get_project_status(*common),
                        "production": studio.production.status(*common),
                        "animatic_id": animatic.version_id,
                        "costs": studio.budget.costs(*common),
                    }
            case "frame-demo":
                if settings.agent_mode != "mock" or settings.image_provider != "mock":
                    raise WorkflowError(
                        "Демо кадров доступно только в mock-режиме агента и изображений."
                    )
                project = studio.create_project(owner, "Демо ключевых кадров")
                common = (owner, project.id)
                studio.submit_idea(
                    *common, "Низя и Можна попадают в неожиданную ситуацию"
                )
                studio.approve_stage(*common, "concept", 1)
                board = studio.generate_storyboard(*common).storyboard
                studio.approve_stage(*common, "script", board.version)
                for scene in board.scenes:
                    jobs = studio.frames.prepare(
                        *common,
                        scene.number,
                        FrameRequest(variants=2 if scene.number == 3 else 1),
                    )
                    completed = [studio.frames.run(owner, job.id) for job in jobs]
                    studio.frames.approve(owner, completed[0].version_id)
                edited_job = studio.frames.prepare(
                    *common,
                    3,
                    FrameRequest(
                        base_version=1, instruction="Сделай выражение лица удивлённым"
                    ),
                )[0]
                edited = studio.frames.run(owner, edited_job.id)
                studio.frames.approve(owner, edited.version_id)
                restored = studio.frames.restore(*common, 3)
                studio.revise_scene(*common, 3, "Камера ближе")
                studio.approve_stage(*common, "script", 2)
                regenerated_job = studio.frames.prepare(*common, 3, FrameRequest())[0]
                regenerated = studio.frames.run(owner, regenerated_job.id)
                studio.frames.approve(owner, regenerated.version_id)
                status = studio.frames.status(*common)
                result = {
                    "project": studio.get_project_status(*common),
                    "approved_scenes": sum(
                        item.approved_version is not None for item in status.scenes
                    ),
                    "restored_version": restored.version,
                    "revised_scene": status.scenes[2],
                    "costs": studio.frames.costs(*common),
                }
            case "demo":
                if settings.agent_mode != "mock":
                    raise WorkflowError("Демо доступно только в mock-режиме.")
                project = studio.create_project(owner, "Демо Shorts")
                common = (owner, project.id)
                concept = studio.chat(
                    *common, "Низя и Можна попадают в неожиданную ситуацию с VPN"
                )
                studio.approve_stage(
                    *common, "concept", concept.project.concept_version
                )
                first = studio.generate_storyboard(*common).storyboard
                second = studio.chat(
                    *common, "Переделай третью сцену. Низя должна выглядеть удивлённой"
                ).storyboard
                approval = studio.approve_stage(*common, "script", second.version)
                result = {
                    "project": approval.project,
                    "before": first.scenes[2],
                    "after": second.scenes[2],
                    "history": studio.history(*common),
                    "duration_seconds": second.duration_seconds,
                }
        display(result)
        event("cli_command_completed", command=args.command)
    except (WorkflowError, OSError, ValidationError, json.JSONDecodeError) as exc:
        event(
            "cli_command_rejected", command=args.command, error_type=type(exc).__name__
        )
        parser.exit(1, f"Ошибка: {exc}\n")


if __name__ == "__main__":
    main()
