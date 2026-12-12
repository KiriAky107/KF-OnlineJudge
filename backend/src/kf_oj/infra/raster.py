from io import BytesIO

from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

MEDIA_TYPES = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}
ANIMATED_MEDIA_TYPES = {**MEDIA_TYPES, "image/gif": "GIF"}
MAX_ANIMATED_FRAMES = 300
# At most 64 MiB of RGBA frame pixels, before encoder/decoder overhead.
MAX_ANIMATED_PIXELS = 16 * 1024 * 1024
MAX_FRAME_PIXELS = 8_000_000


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
            if source.width * source.height > MAX_FRAME_PIXELS:
                raise ValueError("invalid image")
            # GIF n_frames can scan the entire stream. Stop at the first over-budget frame.
            if not getattr(source, "is_animated", False):
                return None
            if image_format != "GIF" and (
                source.n_frames > MAX_ANIMATED_FRAMES
                or source.width * source.height * source.n_frames > MAX_ANIMATED_PIXELS
            ):
                raise ValueError("invalid image")
            remaining = MAX_ANIMATED_PIXELS
            loop = int(source.info.get("loop", 0) or 0)
            frames: list[Image.Image] = []
            durations: list[int] = []
            for frame in ImageSequence.Iterator(source):
                pixels = frame.width * frame.height
                remaining -= pixels
                if pixels > MAX_FRAME_PIXELS or remaining < 0 or len(frames) >= MAX_ANIMATED_FRAMES:
                    raise ValueError("invalid image")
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
            if source.width * source.height > MAX_FRAME_PIXELS or getattr(
                source, "is_animated", False
            ):
                raise ValueError("invalid image")
            source.verify()
        with Image.open(BytesIO(content), formats=formats) as source:
            source.thumbnail(size)
            image = ImageOps.exif_transpose(source).convert("RGBA")
            image.info.clear()
            return image
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("invalid image") from exc
