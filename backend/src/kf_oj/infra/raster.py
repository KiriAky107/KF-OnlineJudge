from io import BytesIO

from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

MEDIA_TYPES = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}
ANIMATED_MEDIA_TYPES = {**MEDIA_TYPES, "image/gif": "GIF"}
MAX_ANIMATED_FRAMES = 300


def normalize_raster(
    content: bytes,
    media_type: str,
    size: tuple[int, int],
    *,
    allow_animated: bool = False,
) -> bytes:
    allowed = ANIMATED_MEDIA_TYPES if allow_animated else MEDIA_TYPES
    image_format = allowed.get(media_type)
    if image_format is None:
        raise ValueError("invalid image")
    if allow_animated:
        animated = _normalize_animated(content, image_format, size)
        if animated is not None:
            return animated
    image = decode_raster(content, image_format, size)
    result = BytesIO()
    image.save(result, "WEBP", quality=85)
    return result.getvalue()


def _normalize_animated(content: bytes, image_format: str, size: tuple[int, int]) -> bytes | None:
    formats = [image_format]
    try:
        with Image.open(BytesIO(content), formats=formats) as source:
            n_frames = getattr(source, "n_frames", 1)
            if n_frames <= 1:
                return None
            if source.width * source.height > 8_000_000 or n_frames > MAX_ANIMATED_FRAMES:
                raise ValueError("invalid image")
            loop = int(source.info.get("loop", 0) or 0)
            frames: list[Image.Image] = []
            durations: list[int] = []
            for frame in ImageSequence.Iterator(source):
                durations.append(max(int(frame.info.get("duration", 100) or 100), 20))
                rgba = frame.convert("RGBA")
                rgba.thumbnail(size)
                rgba.info.clear()
                frames.append(rgba)
        result = BytesIO()
        frames[0].save(
            result,
            "WEBP",
            save_all=True,
            append_images=frames[1:],
            duration=durations,
            loop=loop,
            quality=80,
            method=4,
        )
        return result.getvalue()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("invalid image") from exc


def decode_raster(content: bytes, image_format: str, size: tuple[int, int]) -> Image.Image:
    formats = [image_format]
    try:
        with Image.open(BytesIO(content), formats=formats) as source:
            if source.width * source.height > 8_000_000 or getattr(source, "n_frames", 1) != 1:
                raise ValueError("invalid image")
            source.verify()
        with Image.open(BytesIO(content), formats=formats) as source:
            source.thumbnail(size)
            image = ImageOps.exif_transpose(source).convert("RGBA")
            image.info.clear()
            return image
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("invalid image") from exc
