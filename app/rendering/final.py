import json
import math
import subprocess
from fractions import Fraction
from pathlib import Path

from PIL import Image, ImageOps

from app.exporters.package import export_package
from app.rendering.ffmpeg import _run, probe_path
from app.rendering.subtitles import ass, build_cues, srt
from app.workflow.engine import WorkflowError


def _base():
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-filter_threads",
        "1",
        "-filter_complex_threads",
        "1",
    ]


def _codec(config):
    return [
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        str(config["crf"]),
        "-maxrate",
        f"{config['maxrate_kbps']}k",
        "-bufsize",
        f"{config['maxrate_kbps'] * 2}k",
        "-threads",
        str(config["threads"]),
        "-pix_fmt",
        "yuv420p",
    ]


def _conform(source, destination, scene, timeline, config):
    if timeline["options"]["fit"] == "crop":
        sizing = "scale=1080:1920:force_original_aspect_ratio=increase:force_divisible_by=2,crop=1080:1920"
    else:
        sizing = "scale=1080:1920:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1080:1920:(ow-iw)/2:(oh-ih)/2"
    filters = f"fps={timeline['fps']},{sizing},setsar=1,tpad=stop_mode=clone:stop_duration=0.1,format=yuv420p"
    _run(
        [
            *_base(),
            "-protocol_whitelist",
            "file,pipe",
            "-f",
            "mov",
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-an",
            "-vf",
            filters,
            "-frames:v",
            str(scene["frame_count"]),
            *_codec(config),
            "-movflags",
            "+faststart",
            str(destination),
        ],
        timeout=config["timeout_seconds"],
    )
    info = probe_path(destination, "video")
    if (
        info["width"] != 1080
        or info["height"] != 1920
        or info["codec"] != "h264"
        or int(info.get("frame_count") or 0) != scene["frame_count"]
    ):
        raise WorkflowError(
            f"Не удалось точно привести видеосцену {scene['number']} к таймлайну."
        )


def _render_end_card(directory, timeline, source_keys, storage, config):
    card = timeline["end_card"]
    card["original_file"] = "media/brand/end-card.png"
    card["edit_file"] = "media/video/end-card.mp4"
    source = directory / card["original_file"]
    storage.copy_to(source_keys[card["id"]], source)
    # Fit the whole approved image. Flatten transparency on black, never crop a logo.
    with Image.open(source) as image:
        fitted = ImageOps.contain(
            image.convert("RGBA"), (1080, 1920), Image.Resampling.LANCZOS
        )
        canvas = Image.new("RGB", (1080, 1920), "black")
        canvas.paste(
            fitted, ((1080 - fitted.width) // 2, (1920 - fitted.height) // 2), fitted
        )
        canvas.save(directory / "end-card-canvas.png", format="PNG")
    _run(
        [
            *_base(),
            "-loop",
            "1",
            "-framerate",
            str(timeline["fps"]),
            "-i",
            str(directory / "end-card-canvas.png"),
            "-an",
            "-frames:v",
            str(card["frame_count"]),
            *_codec(config),
            "-movflags",
            "+faststart",
            str(directory / card["edit_file"]),
        ],
        timeout=config["timeout_seconds"],
    )
    (directory / "end-card-canvas.png").unlink()


def _concat(directory, work, timeline, config):
    listing = directory / "concat.txt"
    clips = list(timeline["scenes"])
    if timeline.get("end_card"):
        clips.append(timeline["end_card"])
    listing.write_text(
        "".join(f"file '{scene['edit_file']}'\n" for scene in clips),
        encoding="utf-8",
    )
    clean = work / "clean.mp4"
    try:
        _run(
            [
                *_base(),
                "-f",
                "concat",
                "-safe",
                "1",
                "-i",
                str(listing),
                "-map",
                "0:v:0",
                "-c:v",
                "copy",
                "-an",
                str(clean),
            ],
            timeout=config["timeout_seconds"],
        )
    finally:
        listing.unlink(missing_ok=True)
    return clean


def _music_bed(directory, timeline, config):
    music = timeline.get("music")
    if not music:
        return
    duration = timeline["duration_seconds"]
    fade = min(0.35, duration / 4)
    filters = f"aresample=48000,aformat=channel_layouts=stereo,afade=t=in:st=0:d={fade},afade=t=out:st={duration - fade:.6f}:d={fade}"
    _run(
        [
            *_base(),
            "-protocol_whitelist",
            "file,pipe",
            "-stream_loop",
            "-1",
            "-i",
            str(directory / music["file"]),
            "-map",
            "0:a:0",
            "-af",
            filters,
            "-t",
            f"{duration:.6f}",
            "-ac",
            "2",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(directory / music["bed_file"]),
        ],
        timeout=config["timeout_seconds"],
    )


def _mix_audio(directory, work, timeline, config):
    duration = timeline["duration_seconds"]
    tracks = [
        line for scene in timeline["scenes"] for line in scene["dialogues"]
    ] + list(timeline["effects"])
    if timeline.get("music"):
        music = timeline["music"]
        tracks.append(
            {
                "file": music["bed_file"],
                "gain_db": music["gain_db"],
                "start_seconds": 0,
                "duration_seconds": duration,
            }
        )
    command = [*_base(), "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    filters = []
    for index, track in enumerate(tracks, 1):
        command.extend(
            ["-protocol_whitelist", "file,pipe", "-i", str(directory / track["file"])]
        )
        filters.append(
            f"[{index}:a:0]aresample=48000,aformat=channel_layouts=stereo,atrim=duration={track['duration_seconds']:.6f},asetpts=PTS-STARTPTS,volume={track['gain_db']:g}dB,adelay={round(track['start_seconds'] * 1000)}:all=1[a{index}]"
        )
    raw = work / "mix-raw.wav"
    if tracks:
        inputs = "[0:a]" + "".join(f"[a{index}]" for index in range(1, len(tracks) + 1))
        filters.append(
            f"{inputs}amix=inputs={len(tracks) + 1}:duration=first:normalize=0[mix]"
        )
        script = work / "mix-filter.txt"
        script.write_text(";\n".join(filters), encoding="utf-8")
        command.extend(["-filter_complex_script", str(script), "-map", "[mix]"])
    else:
        command.extend(["-map", "0:a:0"])
    command.extend(
        [
            "-t",
            f"{duration:.6f}",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_f32le",
            str(raw),
        ]
    )
    _run(command, timeout=config["timeout_seconds"])
    return raw


def _measure(path, target, timeout):
    try:
        result = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-nostdin",
                "-i",
                str(path),
                "-af",
                f"loudnorm=I={target:g}:TP=-1.5:LRA=11:print_format=json",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            check=True,
            timeout=timeout,
        )
        output = result.stderr.decode("utf-8", errors="replace")
        return json.loads(output[output.rfind("{") : output.rfind("}") + 1])
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def _normalize_audio(raw, output, timeline, config):
    target = timeline["options"]["loudness_lufs"]
    measurement = _measure(raw, target, config["timeout_seconds"])
    args = [*_base(), "-i", str(raw)]
    values = {
        "measured_I": measurement.get("input_i"),
        "measured_TP": measurement.get("input_tp"),
        "measured_LRA": measurement.get("input_lra"),
        "measured_thresh": measurement.get("input_thresh"),
        "offset": measurement.get("target_offset"),
    }
    try:
        valid = all(math.isfinite(float(value)) for value in values.values())
    except (ValueError, TypeError):
        valid = False
    if valid:
        expression = f"loudnorm=I={target:g}:TP=-1.5:LRA=11:linear=true:" + ":".join(
            f"{key}={value}" for key, value in values.items()
        )
        mode = "two-pass"
    elif measurement.get("input_i") == "-inf":
        expression = "anull"
        mode = "silence"
    else:
        expression = f"loudnorm=I={target:g}:TP=-1.5:LRA=11"
        mode = "single-pass"
    args.extend(
        [
            "-af",
            expression,
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(output),
        ]
    )
    _run(args, timeout=config["timeout_seconds"])
    final_measurement = _measure(output, target, config["timeout_seconds"])

    def finite(value):
        try:
            number = float(value)
            return number if math.isfinite(number) else None
        except (ValueError, TypeError):
            return None

    timeline["normalization"] = {
        "mode": mode,
        "target_lufs": target,
        "input_lufs": finite(measurement.get("input_i")),
        "output_lufs": finite(final_measurement.get("input_i")),
        "output_true_peak_db": finite(final_measurement.get("input_tp")),
    }


def _final_mux(directory, clean, timeline, config):
    args = [*_base(), "-i", str(clean), "-i", str(directory / "media/mix.wav")]
    filters = []
    current = "[0:v]"
    if timeline.get("logo"):
        args.extend(["-i", str(directory / timeline["logo"]["overlay_file"])])
        # Exclude the end card from project-level watermarking.
        gate = (
            f":enable='lt(n,{timeline['end_card']['start_frame']})'"
            if timeline.get("end_card")
            else ""
        )
        filters.append(
            f"{current}[2:v]overlay=0:0:eof_action=repeat:format=auto{gate}[logo]"
        )
        current = "[logo]"
    if timeline["options"]["burn_subtitles"] and timeline["subtitles"]:
        filters.append(f"{current}ass=subtitles.ass[subtitled]")
        current = "[subtitled]"
    if filters:
        args.extend(
            ["-filter_complex", ";".join(filters), "-map", current, *_codec(config)]
        )
    else:
        args.extend(["-map", "0:v:0", "-c:v", "copy"])
    final = directory / "final.mp4"
    args.extend(
        [
            "-map",
            "1:a:0",
            "-t",
            f"{timeline['duration_seconds']:.6f}",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            str(final),
        ]
    )
    _run(args, timeout=config["timeout_seconds"], cwd=directory)
    info = probe_path(final, "video")
    try:
        valid_fps = Fraction(info["fps"]) == timeline["fps"]
    except (ValueError, TypeError, ZeroDivisionError):
        valid_fps = False
    if (
        (
            info["width"],
            info["height"],
            info["codec"],
            info["audio_codec"],
            info["channels"],
            info["sample_rate"],
        )
        != (1080, 1920, "h264", "aac", 2, "48000")
        or not valid_fps
        or abs(info["duration_seconds"] - timeline["duration_seconds"]) > 0.1
    ):
        raise WorkflowError("Финальный файл не прошёл проверку формата и хронометража.")
    return info


def build_final_package(
    directory, work, timeline, source_keys, storage, config, heartbeat
):
    # Every working path is generated from verified project-owned identifiers.
    for scene in timeline["scenes"]:
        heartbeat()
        number = scene["number"]
        scene["original_file"] = (
            f"media/original-video/scene-{number:03}-v{scene['video_version']}.mp4"
        )
        scene["edit_file"] = f"media/video/scene-{number:03}.mp4"
        source = directory / scene["original_file"]
        storage.copy_to(source_keys[scene["video_version_id"]], source)
        destination = directory / scene["edit_file"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        _conform(source, destination, scene, timeline, config)
        for dialogue in scene["dialogues"]:
            key = source_keys[dialogue["version_id"]]
            extension = Path(key).suffix.removeprefix(".")
            dialogue["file"] = (
                f"media/dialogue/scene-{number:03}-line-{dialogue['line']:02}-v{dialogue['version']}.{extension}"
            )
            source_audio = directory / dialogue["file"]
            storage.copy_to(key, source_audio)
            audio_info = probe_path(source_audio, "audio", input_format=extension)
            dialogue["sample_rate"] = int(audio_info["sample_rate"])
            dialogue["channels"] = audio_info["channels"]
    copied_effects = {}
    for effect in timeline["effects"]:
        identifier = effect["media_id"]
        if identifier not in copied_effects:
            key = source_keys[identifier]
            extension = Path(key).suffix.removeprefix(".")
            path = f"media/effects/effect-{len(copied_effects) + 1:02}-{identifier[:8]}.{extension}"
            storage.copy_to(key, directory / path)
            copied_effects[identifier] = path
        effect["file"] = copied_effects[identifier]
    music = timeline.get("music")
    if music:
        key = source_keys[music["media_id"]]
        music["file"] = f"media/music/music-original{Path(key).suffix}"
        music["bed_file"] = "media/music/music-bed.wav"
        storage.copy_to(key, directory / music["file"])
        heartbeat()
        _music_bed(directory, timeline, config)
    logo = timeline.get("logo")
    if logo:
        logo["file"] = "media/brand/logo.png"
        logo["overlay_file"] = "media/brand/logo-overlay.png"
        storage.copy_to(source_keys[logo["media_id"]], directory / logo["file"])
        with Image.open(directory / logo["file"]) as original:
            image = ImageOps.contain(original.convert("RGBA"), (190, 160))
            canvas = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
            x, y = 1080 - image.width - 54, 100
            canvas.alpha_composite(image, (x, y))
            canvas.save(directory / logo["overlay_file"], format="PNG")
            logo["position"] = {
                "x": x,
                "y": y,
                "width": image.width,
                "height": image.height,
            }
    timeline["subtitles"] = build_cues(timeline)
    (directory / "subtitles.srt").write_text(
        srt(timeline["subtitles"]), encoding="utf-8"
    )
    (directory / "subtitles.ass").write_text(
        ass(timeline["subtitles"]), encoding="utf-8"
    )
    heartbeat()
    if timeline.get("end_card"):
        _render_end_card(directory, timeline, source_keys, storage, config)
        heartbeat()
    clean = _concat(directory, work, timeline, config)
    raw = _mix_audio(directory, work, timeline, config)
    heartbeat()
    _normalize_audio(raw, directory / "media/mix.wav", timeline, config)
    heartbeat()
    info = _final_mux(directory, clean, timeline, config)
    heartbeat()
    _run(
        [
            *_base(),
            "-i",
            str(directory / "final.mp4"),
            "-vf",
            "scale=360:640",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "27",
            "-maxrate",
            "1000k",
            "-bufsize",
            "2000k",
            "-threads",
            str(config["threads"]),
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            str(directory / "preview.mp4"),
        ],
        timeout=config["timeout_seconds"],
    )
    preview = probe_path(directory / "preview.mp4", "video")
    if (
        preview["width"],
        preview["height"],
        preview["codec"],
        preview["audio_codec"],
    ) != (360, 640, "h264", "aac"):
        raise WorkflowError("Не удалось проверить облегчённое превью.")
    timeline["rendered_media"] = {
        "final": "final.mp4",
        "preview": "preview.mp4",
        "audio_mix": "media/mix.wav",
        "subtitles": "subtitles.srt",
    }
    heartbeat()
    export_package(directory, timeline)
    return info
