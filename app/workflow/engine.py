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
    AUDIO_REVIEW = "audio_review"
    ANIMATIC_REVIEW = "animatic_review"
    ANIMATIC_APPROVED = "animatic_approved"
    VIDEO_REVIEW = "video_review"
    VIDEO_APPROVED = "video_approved"
    RENDER_REVIEW = "render_review"
    FINAL_APPROVED = "final_approved"


LATER_STAGES = {
    Stage.AUDIO_REVIEW,
    Stage.ANIMATIC_REVIEW,
    Stage.ANIMATIC_APPROVED,
    Stage.VIDEO_REVIEW,
    Stage.VIDEO_APPROVED,
    Stage.RENDER_REVIEW,
    Stage.FINAL_APPROVED,
}
FRAME_STAGES = {
    Stage.SCRIPT_APPROVED,
    Stage.KEYFRAMES_REVIEW,
    Stage.KEYFRAMES_APPROVED,
} | LATER_STAGES
AUDIO_STAGES = {Stage.KEYFRAMES_APPROVED} | LATER_STAGES
VIDEO_STAGES = {
    Stage.ANIMATIC_APPROVED,
    Stage.VIDEO_REVIEW,
    Stage.VIDEO_APPROVED,
    Stage.RENDER_REVIEW,
    Stage.FINAL_APPROVED,
}
RENDER_STAGES = {Stage.VIDEO_APPROVED, Stage.RENDER_REVIEW, Stage.FINAL_APPROVED}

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
        }
        | LATER_STAGES,
        Stage.SCRIPT_REVIEW,
    ),
    "generate_keyframe": (
        FRAME_STAGES,
        Stage.KEYFRAMES_REVIEW,
    ),
    "approve_keyframe": (
        FRAME_STAGES,
        Stage.KEYFRAMES_REVIEW,
    ),
    "approve_keyframes": (
        FRAME_STAGES,
        Stage.KEYFRAMES_APPROVED,
    ),
    "generate_audio": (AUDIO_STAGES, Stage.AUDIO_REVIEW),
    "approve_audio": (AUDIO_STAGES, Stage.AUDIO_REVIEW),
    "generate_animatic": (AUDIO_STAGES, Stage.ANIMATIC_REVIEW),
    "approve_animatic": (AUDIO_STAGES, Stage.ANIMATIC_APPROVED),
    "generate_video": (VIDEO_STAGES, Stage.VIDEO_REVIEW),
    "approve_video": (VIDEO_STAGES, Stage.VIDEO_REVIEW),
    "approve_videos": (VIDEO_STAGES, Stage.VIDEO_APPROVED),
    "generate_render": (RENDER_STAGES, Stage.RENDER_REVIEW),
    "approve_render": (RENDER_STAGES, Stage.FINAL_APPROVED),
    "approve_script": ({Stage.SCRIPT_REVIEW}, Stage.SCRIPT_APPROVED),
}


def transition(stage: str, action: str, paused: bool) -> Stage:
    allowed, result = TRANSITIONS[action]
    if paused:
        raise WorkflowError("Проект на паузе. Сначала возобновите производство.")
    if stage not in allowed:
        raise WorkflowError(f"Операция {action} недоступна на этапе {stage}.")
    return result
