import argparse
import json
from pathlib import Path

from pydantic import BaseModel

from app.config.logging import configure_events, event
from app.config.settings import Settings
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
    except (WorkflowError, OSError) as exc:
        event(
            "cli_command_rejected", command=args.command, error_type=type(exc).__name__
        )
        parser.exit(1, f"Ошибка: {exc}\n")


if __name__ == "__main__":
    main()
