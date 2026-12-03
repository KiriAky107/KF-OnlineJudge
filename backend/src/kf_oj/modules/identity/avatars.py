from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from kf_oj.contracts.identity import AVATAR_BYTE_LIMIT

MEDIA_TYPES = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}


def normalize_avatar(content: bytes, media_type: str) -> bytes:
    if media_type not in MEDIA_TYPES or len(content) > AVATAR_BYTE_LIMIT:
        raise ValueError("invalid avatar")
    try:
        with Image.open(BytesIO(content), formats=[MEDIA_TYPES[media_type]]) as source:
            if source.width * source.height > 8_000_000 or source.n_frames != 1:
                raise ValueError("invalid avatar")
            source.verify()
        with Image.open(BytesIO(content), formats=[MEDIA_TYPES[media_type]]) as source:
            source.thumbnail((256, 256))
            avatar = ImageOps.exif_transpose(source).convert("RGBA")
            avatar.info.clear()
            result = BytesIO()
            avatar.save(result, "WEBP", quality=85)
            return result.getvalue()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("invalid avatar") from exc
