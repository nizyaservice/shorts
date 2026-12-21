import re
import textwrap


def _groups(text: str):
    words = list(re.finditer(r"\S+", text))
    group = []
    for word in words:
        candidate = " ".join(item.group() for item in [*group, word])
        if group and (
            len(candidate) > 54
            or len(
                textwrap.wrap(
                    candidate, width=28, break_long_words=False, break_on_hyphens=False
                )
            )
            > 2
        ):
            yield group
            group = []
        group.append(word)
    if group:
        yield group


def build_cues(timeline: dict) -> list[dict]:
    cues = []
    for scene in timeline["scenes"]:
        for line in scene["dialogues"]:
            text = line["text"]
            duration = line["duration_seconds"]
            alignment = line.get("alignment") or {}
            characters = alignment.get("characters", [])
            starts = alignment.get("character_start_times_seconds", [])
            ends = alignment.get("character_end_times_seconds", [])
            aligned = "".join(characters) == text and len(text) == len(
                characters
            ) == len(starts) == len(ends)
            previous_end = 0.0
            for group in _groups(text):
                left, right = group[0].start(), group[-1].end()
                start = starts[left] if aligned else duration * left / max(len(text), 1)
                end = (
                    ends[right - 1] if aligned else duration * right / max(len(text), 1)
                )
                start = max(previous_end, min(duration, start), 0.0)
                end = min(duration, max(start, end))
                if end - start < 0.001:
                    continue
                previous_end = end
                value = " ".join(item.group() for item in group)
                wrapped = "\n".join(
                    textwrap.wrap(
                        value, width=28, break_long_words=False, break_on_hyphens=False
                    )
                )
                cues.append(
                    {
                        "start_ms": round((line["start_seconds"] + start) * 1000),
                        "end_ms": round((line["start_seconds"] + end) * 1000),
                        "text": wrapped,
                        "scene_number": scene["number"],
                        "line": line["line"],
                    }
                )
    return [cue for cue in cues if cue["end_ms"] > cue["start_ms"]]


def _srt_time(milliseconds):
    seconds, ms = divmod(milliseconds, 1000)
    minutes, sec = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:02}:{minute:02}:{sec:02},{ms:03}"


def srt(cues):
    return "\n\n".join(
        f"{index}\n{_srt_time(cue['start_ms'])} --> {_srt_time(cue['end_ms'])}\n{cue['text'].replace('<', '&lt;').replace('>', '&gt;')}"
        for index, cue in enumerate(cues, 1)
    ) + ("\n" if cues else "")


def _ass_time(milliseconds):
    seconds, cs = divmod(round(milliseconds / 10), 100)
    minutes, sec = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours}:{minute:02}:{sec:02}.{cs:02}"


def ass(cues):
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,58,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,4,1,2,100,100,210,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    for cue in cues:
        start = _ass_time(cue["start_ms"])
        end = _ass_time(cue["end_ms"])
        if start == end:
            continue
        # Escape override syntax rather than allowing dialogue to inject ASS formatting.
        text = (
            cue["text"]
            .replace("\\", "＼")
            .replace("{", "｛")
            .replace("}", "｝")
            .replace("\n", r"\N")
        )
        lines.append(f"Dialogue: 0,{start},{end},Default,,0,0,0,,{text}")
    return header + "\n".join(lines) + "\n"
