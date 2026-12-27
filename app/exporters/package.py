import json
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

from app.exporters.fcpxml import build_fcpxml

PACKAGE_README = """Nizya Studio — монтажный пакет

final.mp4 — финальный референс с озвучкой, выбранной музыкой, логотипом и субтитрами.
preview.mp4 — лёгкое превью.
timeline.json — точные позиции, длительности, настройки, версии и пути медиа.
timeline.fcpxml — монтажная последовательность FCPXML 1.10 с относительными путями.
subtitles.srt — отдельная дорожка субтитров для импорта в Resolve.
media/video — чистые вертикальные видеофрагменты, приведённые к хронометражу.
media/original-video — оригиналы видео провайдера без перезаписи.
media/dialogue — оригинальные отдельные реплики.
media/music, media/effects, media/brand — использованные исходники и подложки.
media/mix.wav — нормализованный звуковой микс для сравнения.

Распакуйте архив полностью. Импортируйте timeline.fcpxml в DaVinci Resolve через
File → Import Timeline. Если Resolve не разрешит относительные пути, предварительно
добавьте медиафайлы из media/video, dialogue, music, effects и brand в Media Pool
и выполните relink. Файл subtitles.srt импортируйте отдельно.
Сравните импортированный монтаж с final.mp4: глобальная loudness-нормализация и
вшитые субтитры находятся в финальном MP4, таймлайн оставляет дорожки редактируемыми.
Импорт в установленный DaVinci Resolve подлежит проверке на компьютере режиссёра.
"""


def export_package(directory: Path, timeline: dict):
    (directory / "timeline.json").write_text(
        json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (directory / "timeline.fcpxml").write_text(build_fcpxml(timeline), encoding="utf-8")
    readme = PACKAGE_README.replace(
        "Nizya Studio", timeline.get("brand_name", "Nizya Studio"), 1
    )
    if timeline.get("end_card"):
        readme += "\nmedia/brand/end-card.png — утверждённая заставка. media/video/end-card.mp4 — отдельный конечный клип.\n"
    (directory / "README.txt").write_text(readme, encoding="utf-8")
    archive = directory / "resolve-package.zip"
    with ZipFile(archive, "w", compression=ZIP_STORED, allowZip64=True) as output:
        for path in sorted(directory.rglob("*")):
            if path.is_file() and path != archive:
                output.write(path, path.relative_to(directory).as_posix())
    return archive
