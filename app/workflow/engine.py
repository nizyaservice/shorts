from enum import StrEnum


class WorkflowError(Exception):
    pass


class Conflict(WorkflowError):
    pass


class NotFound(WorkflowError):
    pass


class Stage(StrEnum):
    IDEA = "idea"
    CONCEPT_REVIEW = "concept_review"
    SCRIPT_PENDING = "script_pending"
    SCRIPT_REVIEW = "script_review"
    SCRIPT_APPROVED = "script_approved"
    KEYFRAMES_REVIEW = "keyframes_review"
    KEYFRAMES_APPROVED = "keyframes_approved"


TRANSITIONS = {
    "idea": ({Stage.IDEA, Stage.CONCEPT_REVIEW}, Stage.CONCEPT_REVIEW),
    "approve_concept": ({Stage.CONCEPT_REVIEW}, Stage.SCRIPT_PENDING),
    "generate_script": ({Stage.SCRIPT_PENDING}, Stage.SCRIPT_REVIEW),
    "revise_scene": (
        {
            Stage.SCRIPT_REVIEW,
            Stage.SCRIPT_APPROVED,
            Stage.KEYFRAMES_REVIEW,
            Stage.KEYFRAMES_APPROVED,
        },
        Stage.SCRIPT_REVIEW,
    ),
    "generate_keyframe": (
        {Stage.SCRIPT_APPROVED, Stage.KEYFRAMES_REVIEW, Stage.KEYFRAMES_APPROVED},
        Stage.KEYFRAMES_REVIEW,
    ),
    "approve_keyframe": (
        {Stage.SCRIPT_APPROVED, Stage.KEYFRAMES_REVIEW, Stage.KEYFRAMES_APPROVED},
        Stage.KEYFRAMES_REVIEW,
    ),
    "approve_keyframes": (
        {Stage.SCRIPT_APPROVED, Stage.KEYFRAMES_REVIEW, Stage.KEYFRAMES_APPROVED},
        Stage.KEYFRAMES_APPROVED,
    ),
    "approve_script": ({Stage.SCRIPT_REVIEW}, Stage.SCRIPT_APPROVED),
}


def transition(stage: str, action: str, paused: bool) -> Stage:
    allowed, result = TRANSITIONS[action]
    if paused:
        raise WorkflowError("Проект на паузе. Сначала возобновите производство.")
    if stage not in allowed:
        raise WorkflowError(f"Операция {action} недоступна на этапе {stage}.")
    return result
