from fractions import Fraction
from urllib.parse import quote
from xml.etree import ElementTree as ET


def _time(value):
    value = (
        value if isinstance(value, Fraction) else Fraction(round(value * 48000), 48000)
    )
    return (
        f"{value.numerator}s"
        if value.denominator == 1
        else f"{value.numerator}/{value.denominator}s"
    )


def _xml_text(value):
    return "".join(char for char in str(value) if ord(char) >= 32 or char in "\t\n\r")


def build_fcpxml(timeline):
    root = ET.Element("fcpxml", version="1.10")
    resources = ET.SubElement(root, "resources")
    fps = timeline["fps"]
    ET.SubElement(
        resources,
        "format",
        id="r1",
        frameDuration=f"1/{fps}s",
        width="1080",
        height="1920",
    )
    ET.SubElement(resources, "format", id="r2", name="FFFrameRateUndefined")
    resource_ids = {}

    def resource(path, name, duration, *, video=False, sample_rate=48000, channels=2):
        if path in resource_ids:
            return resource_ids[path]
        ref = f"r{len(resource_ids) + 3}"
        attrs = {
            "id": ref,
            "name": _xml_text(name),
            "start": "0s",
            "duration": _time(duration),
            "format": "r1" if video else "r2",
            "hasVideo": "1" if video else "0",
            "hasAudio": "0" if video else "1",
        }
        if not video:
            attrs.update(
                audioSources="1",
                audioChannels=str(channels),
                audioRate=str(sample_rate),
            )
        asset = ET.SubElement(resources, "asset", attrs)
        ET.SubElement(
            asset, "media-rep", kind="original-media", src="./" + quote(path, safe="/")
        )
        resource_ids[path] = ref
        return ref

    library = ET.SubElement(root, "library")
    event = ET.SubElement(
        library, "event", name=_xml_text(timeline.get("brand_name", "Nizya Studio"))
    )
    project = ET.SubElement(event, "project", name=_xml_text(timeline["title"]))
    sequence = ET.SubElement(
        project,
        "sequence",
        format="r1",
        duration=_time(Fraction(timeline["total_frames"], fps)),
        tcStart="0s",
        tcFormat="NDF",
        audioLayout="stereo",
        audioRate="48k",
    )
    spine = ET.SubElement(sequence, "spine")
    for scene in timeline["scenes"]:
        scene_duration = Fraction(scene["frame_count"], fps)
        video = resource(
            scene["edit_file"],
            f"Scene {scene['number']:03}",
            scene_duration,
            video=True,
        )
        clip = ET.SubElement(
            spine,
            "asset-clip",
            name=f"Scene {scene['number']:03}",
            ref=video,
            offset=_time(Fraction(scene["start_frame"], fps)),
            start="0s",
            duration=_time(scene_duration),
            srcEnable="video",
        )
        for dialogue in scene["dialogues"]:
            ref = resource(
                dialogue["file"],
                f"Scene {scene['number']:03} line {dialogue['line']:02}",
                dialogue["duration_seconds"],
                sample_rate=dialogue["sample_rate"],
                channels=dialogue["channels"],
            )
            audio = ET.SubElement(
                clip,
                "audio",
                ref=ref,
                name=_xml_text(dialogue["character_id"]),
                lane="-1",
                offset=_time(dialogue["offset_seconds"]),
                start="0s",
                duration=_time(dialogue["duration_seconds"]),
                role="dialogue",
            )
            ET.SubElement(audio, "adjust-volume", amount=f"{dialogue['gain_db']:g}dB")
        for index, effect in enumerate(
            item
            for item in timeline["effects"]
            if item["scene_number"] == scene["number"]
        ):
            ref = resource(
                effect["file"],
                effect["name"],
                effect["source_duration_seconds"],
                sample_rate=effect["sample_rate"],
                channels=effect["channels"],
            )
            audio = ET.SubElement(
                clip,
                "audio",
                ref=ref,
                name=_xml_text(effect["name"]),
                lane=str(-3 - index),
                offset=_time(effect["offset_seconds"]),
                start="0s",
                duration=_time(effect["duration_seconds"]),
                role="effects",
            )
            ET.SubElement(audio, "adjust-volume", amount=f"{effect['gain_db']:g}dB")
        if scene["number"] == timeline["scenes"][0]["number"]:
            music = timeline.get("music")
            if music:
                ref = resource(
                    music["bed_file"],
                    music["name"],
                    timeline["duration_seconds"],
                    sample_rate=48000,
                    channels=2,
                )
                audio = ET.SubElement(
                    clip,
                    "audio",
                    ref=ref,
                    name="Music bed",
                    lane="-2",
                    offset="0s",
                    start="0s",
                    duration=_time(Fraction(timeline["total_frames"], fps)),
                    role="music",
                )
                ET.SubElement(audio, "adjust-volume", amount=f"{music['gain_db']:g}dB")
            logo = timeline.get("logo")
            if logo:
                length = Fraction(
                    timeline["end_card"]["start_frame"]
                    if timeline.get("end_card")
                    else timeline["total_frames"],
                    fps,
                )
                ref = resource(logo["overlay_file"], logo["name"], length, video=True)
                ET.SubElement(
                    clip,
                    "asset-clip",
                    name="Brand logo",
                    ref=ref,
                    lane="1",
                    offset="0s",
                    start="0s",
                    duration=_time(length),
                    srcEnable="video",
                )
    if card := timeline.get("end_card"):
        length = Fraction(card["frame_count"], fps)
        ref = resource(card["edit_file"], "End card", length, video=True)
        ET.SubElement(
            spine,
            "asset-clip",
            name="End card",
            ref=ref,
            offset=_time(Fraction(card["start_frame"], fps)),
            start="0s",
            duration=_time(length),
            srcEnable="video",
        )
    ET.indent(root)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n'
        + ET.tostring(root, encoding="unicode")
        + "\n"
    )
