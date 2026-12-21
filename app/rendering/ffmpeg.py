import json
import math
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from app.workflow.engine import WorkflowError


def _run(args, timeout=180, cwd=None):
    try:
        result = subprocess.run(
            args, cwd=cwd, capture_output=True, check=True, timeout=timeout
        )
        return result.stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise WorkflowError(
            "Не удалось обработать медиаматериал FFmpeg/FFprobe."
        ) from exc


def probe_path(
    path: Path, stream_type: str, *, max_duration=180, input_format=None
) -> dict:
    args = ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe"]
    if input_format:
        args.extend(["-f", input_format])
    args.extend(["-show_format", "-show_streams", "-of", "json", str(path)])
    result = _run(args, timeout=30)
    try:
        info = json.loads(result)
        stream = next(
            item for item in info["streams"] if item["codec_type"] == stream_type
        )
        duration = float(info["format"]["duration"])
        if not math.isfinite(duration) or not 0 < duration <= max_duration:
            raise ValueError
        if stream_type == "video" and (
            not 0 < stream.get("width", 0) <= 4096
            or not 0 < stream.get("height", 0) <= 4096
        ):
            raise ValueError
        audio = next(
            (item for item in info["streams"] if item["codec_type"] == "audio"), {}
        )
        return {
            "duration_seconds": duration,
            "width": stream.get("width"),
            "height": stream.get("height"),
            "codec": stream.get("codec_name"),
            "fps": stream.get("avg_frame_rate"),
            "frame_count": stream.get("nb_frames"),
            "audio_codec": audio.get("codec_name"),
            "sample_rate": audio.get("sample_rate"),
            "channels": audio.get("channels"),
            "format": info["format"].get("format_name"),
        }
    except (KeyError, StopIteration, ValueError, TypeError) as exc:
        raise WorkflowError(
            "Не удалось проверить длительность или тип медиаматериала."
        ) from exc


def probe(data: bytes, extension: str, stream_type: str) -> dict:
    if (
        extension not in {"mp3", "wav", "mp4"}
        or not data
        or len(data) > 100 * 1024 * 1024
    ):
        raise WorkflowError("Недопустимый формат или размер медиаматериала.")
    with TemporaryDirectory(prefix="nizya-probe-") as directory:
        path = Path(directory) / f"input.{extension}"
        path.write_bytes(data)
        return probe_path(
            path, stream_type, input_format="mov" if extension == "mp4" else extension
        )


VIDEO_FILTER = "scale=360:640:force_original_aspect_ratio=decrease,pad=360:640:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"


def _segment(
    directory: Path, index: int, frame: bytes, duration: float, audio: list[dict]
):
    image = directory / f"frame-{index:03}.png"
    image.write_bytes(frame)
    output = directory / f"segment-{index:03}.mp4"
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-filter_threads",
        "1",
        "-filter_complex_threads",
        "1",
        "-loop",
        "1",
        "-framerate",
        "24",
        "-i",
        str(image),
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=48000:cl=mono",
    ]
    filters = []
    for number, line in enumerate(audio, 2):
        path = directory / f"line-{index:03}-{number}.{line['format']}"
        path.write_bytes(line["data"])
        command.extend(["-protocol_whitelist", "file,pipe", "-i", str(path)])
        milliseconds = round(line["start"] * 1000)
        filters.append(
            f"[{number}:a]aresample=48000,aformat=channel_layouts=mono,adelay={milliseconds}:all=1[a{number}]"
        )
    command.extend(["-map", "0:v:0"])
    if audio:
        mix = "[1:a]" + "".join(f"[a{number}]" for number in range(2, len(audio) + 2))
        filters.append(
            f"{mix}amix=inputs={len(audio) + 1}:duration=first:normalize=0[audio]"
        )
        command.extend(["-filter_complex", ";".join(filters), "-map", "[audio]"])
    else:
        command.extend(["-map", "1:a:0"])
    command.extend(
        [
            "-vf",
            VIDEO_FILTER,
            "-t",
            f"{duration:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "24",
            "-threads",
            "1",
            "-c:a",
            "aac",
            "-b:a",
            "64k",
            "-ar",
            "48000",
            "-ac",
            "1",
            "-movflags",
            "+faststart",
            str(output),
        ]
    )
    _run(command)
    return output


def _concat(directory, segments):
    listing = directory / "concat.txt"
    listing.write_text(
        "".join(f"file '{segment.name}'\n" for segment in segments), encoding="utf-8"
    )
    output = directory / "result.mp4"
    _run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-f",
            "concat",
            "-safe",
            "1",
            "-i",
            str(listing),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(output),
        ]
    )
    return output.read_bytes()


def render_animatic(scenes: list[dict]) -> bytes:
    with TemporaryDirectory(prefix="nizya-animatic-") as folder:
        directory = Path(folder)
        segments = [
            _segment(
                directory, index, scene["frame"], scene["duration"], scene["audio"]
            )
            for index, scene in enumerate(scenes, 1)
        ]
        return _concat(directory, segments)


def mock_clip(first: bytes, duration: float, last: bytes | None = None) -> bytes:
    with TemporaryDirectory(prefix="nizya-clip-") as folder:
        directory = Path(folder)
        image = directory / "first.png"
        image.write_bytes(first)
        output = directory / "clip.mp4"
        if last:
            return render_animatic(
                [
                    {"frame": first, "duration": duration / 2, "audio": []},
                    {"frame": last, "duration": duration / 2, "audio": []},
                ]
            )
        _run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-filter_threads",
                "1",
                "-loop",
                "1",
                "-framerate",
                "24",
                "-i",
                str(image),
                "-t",
                str(duration),
                "-vf",
                VIDEO_FILTER,
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "24",
                "-threads",
                "1",
                "-movflags",
                "+faststart",
                str(output),
            ]
        )
        return output.read_bytes()
