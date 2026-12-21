from hashlib import sha256
from io import BytesIO

from PIL import Image, ImageDraw

from app.providers.images.base import ImageInput, ImageResult


class MockImageProvider:
    def generate(
        self,
        model: str,
        prompt: str,
        inputs: list[ImageInput],
        parameters: dict,
        request_id: str,
    ) -> ImageResult:
        fingerprint = sha256((prompt + request_id).encode()).digest()
        color = tuple(40 + value % 150 for value in fingerprint[:3])
        image = Image.new("RGB", (540, 960), color)
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((36, 90, 504, 870), radius=35, outline="white", width=4)
        draw.text((64, 130), "NIZYA STUDIO", fill="white", font_size=28)
        draw.text((64, 190), "MOCK KEYFRAME", fill="white", font_size=26)
        draw.text((64, 260), f"ID {request_id[:8]}", fill="white", font_size=22)
        draw.text((64, 320), f"Inputs: {len(inputs)}", fill="white", font_size=22)
        if inputs:
            with Image.open(BytesIO(inputs[0].data)) as first:
                thumb = first.convert("RGB")
                thumb.thumbnail((380, 420))
                image.paste(thumb, ((540 - thumb.width) // 2, 400))
        content = BytesIO()
        image.save(content, format="PNG")
        return ImageResult(content.getvalue(), f"mock-{request_id}")
