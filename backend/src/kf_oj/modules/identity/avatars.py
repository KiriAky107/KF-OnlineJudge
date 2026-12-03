from kf_oj.contracts.identity import AVATAR_BYTE_LIMIT
from kf_oj.infra.raster import MEDIA_TYPES, normalize_raster


def normalize_avatar(content: bytes, media_type: str) -> bytes:
    if media_type not in MEDIA_TYPES or len(content) > AVATAR_BYTE_LIMIT:
        raise ValueError("invalid avatar")
    return normalize_raster(content, media_type, (256, 256))
