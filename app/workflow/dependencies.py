from app.models.schemas import SceneContent

# Revision plans cover both existing assets and media products added in later iterations.
DEPENDENTS = {
    "keyframe": {"video", "animatic"},
    "video": {"lip_sync", "render"},
    "audio": {"subtitles", "lip_sync", "animatic", "timing_review"},
    "timing_review": {"timeline"},
    "timeline": {"subtitles", "animatic", "render"},
    "sound_effects": {"render"},
    "subtitles": {"render"},
    "lip_sync": {"render"},
    "animatic": {"render"},
    "render": {"preview", "resolve_export"},
}
FIELD_ROOTS = {
    "action": {"keyframe", "video"},
    "environment": {"keyframe"},
    "camera": {"keyframe", "video"},
    "characters": {"keyframe", "audio"},
    "image_prompt": {"keyframe"},
    "video_prompt": {"video"},
    "dialogues": {"audio"},
    "duration_seconds": {"timeline", "video", "timing_review"},
    "sound_effects": {"sound_effects"},
}


def invalidated_by(before: SceneContent, after: SceneContent) -> list[str]:
    pending = set()
    for field, roots in FIELD_ROOTS.items():
        if getattr(before, field) != getattr(after, field):
            pending.update(roots)
    invalidated = set()
    while pending:
        node = pending.pop()
        if node not in invalidated:
            invalidated.add(node)
            pending.update(DEPENDENTS.get(node, set()))
    return sorted(invalidated)
