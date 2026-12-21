import math
import struct
import wave
from io import BytesIO

from app.providers.media.base import AudioResult
from app.rendering.ffmpeg import mock_clip


class MockAudioProvider:
    def generate(self, model, text, voice_id, voice_settings):
        seconds = max(0.55, min(5.5, len(text) / 18))
        rate = 16000
        frequency = 370 if voice_id == "mock-nizya" else 290
        output = BytesIO()
        with wave.open(output, "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(rate)
            samples = [
                int(
                    1400
                    * math.sin(2 * math.pi * frequency * i / rate)
                    * min(1, i / 300, (int(seconds * rate) - i) / 300)
                )
                for i in range(int(seconds * rate))
            ]
            stream.writeframes(struct.pack(f"<{len(samples)}h", *samples))
        starts = [index * seconds / len(text) for index in range(len(text))]
        ends = [(index + 1) * seconds / len(text) for index in range(len(text))]
        return AudioResult(
            output.getvalue(),
            "wav",
            {
                "characters": list(text),
                "character_start_times_seconds": starts,
                "character_end_times_seconds": ends,
            },
        )


class MockVideoProvider:
    def generate(
        self, start: bytes, duration: float, last: bytes | None = None
    ) -> bytes:
        return mock_clip(start, duration, last)
