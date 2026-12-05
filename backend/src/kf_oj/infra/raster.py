from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

MEDIA_TYPES = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}


def normalize_raster(content: bytes, media_type: str, size: tuple[int, int]) -> bytes:
    image = decode_raster(content, MEDIA_TYPES[media_type], size)
    result = BytesIO()
    image.save(result, "WEBP", quality=85)
    return result.getvalue()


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
