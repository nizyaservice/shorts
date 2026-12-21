import argparse
import json
from pathlib import Path

from pydantic import BaseModel, ValidationError

from app.config.logging import configure_events, event
from app.config.settings import Settings
from app.models.media import FrameRequest
from app.services.bootstrap import make_studio
from app.services.library import Library
from app.storage.local import MAX_REFERENCE_BYTES, LocalStorage
from app.workflow.engine import WorkflowError


def display(result):
    def serialize(value):
        if isinstance(value, BaseModel):
            return value.model_dump(mode="json")
        raise TypeError(type(value))

    print(json.dumps(result, ensure_ascii=False, indent=2, default=serialize))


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
        "demo",
        "frame-demo",
    ):
        commands.add_parser(name)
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
    download = commands.add_parser("frame-download")
    download.add_argument("id")
    download.add_argument("file", type=Path)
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
                result = studio.frames.restore(*common, args.number, args.version)
            case "frame-reconcile":
                result = studio.frames.close_unknown(owner, args.id)
            case "frame-download":
                content = studio.frames.file(owner, args.id)
                with args.file.open("xb") as output:
                    output.write(content)
                result = {"file": str(args.file)}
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
    except (WorkflowError, OSError, ValidationError) as exc:
        event(
            "cli_command_rejected", command=args.command, error_type=type(exc).__name__
        )
        parser.exit(1, f"Ошибка: {exc}\n")


if __name__ == "__main__":
    main()
