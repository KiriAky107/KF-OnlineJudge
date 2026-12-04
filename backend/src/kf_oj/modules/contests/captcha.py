"""Render short human-readable challenges with the existing image library."""

from base64 import b64encode
from hashlib import sha256
from io import BytesIO
from random import SystemRandom
from uuid import UUID

from PIL import Image, ImageDraw, ImageFont

ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
random = SystemRandom()


def generate_code() -> str:
    return "".join(random.choices(ALPHABET, k=5))


def code_digest(captcha_id: UUID, code: str) -> str:
    return sha256(captcha_id.bytes + code.upper().encode()).hexdigest()


def render_captcha(code: str) -> str:
    image = Image.new("RGB", (176, 60), "#eef2f7")
    draw = ImageDraw.Draw(image)
    for _ in range(5):
        draw.line(
            (0, random.randrange(image.height), image.width, random.randrange(image.height)),
            fill="#b2c0cf",
            width=1,
        )
    font = ImageFont.load_default(size=34)
    for index, character in enumerate(code):
        glyph = Image.new("RGBA", (38, 44))
        ImageDraw.Draw(glyph).text((19, 22), character, font=font, anchor="mm", fill="#152f49")
        glyph = glyph.rotate(random.randint(-19, 19), resample=Image.Resampling.BICUBIC)
        image.paste(glyph, (4 + index * 33, random.randint(6, 10)), glyph)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + b64encode(buffer.getvalue()).decode("ascii")
