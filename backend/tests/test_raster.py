from io import BytesIO

import pytest
from PIL import Image

from kf_oj.infra import raster


def test_animation_budget_counts_decoded_pixels_before_thumbnailing(monkeypatch):
    source = BytesIO()
    frames = [Image.new("RGB", (16, 16), color) for color in ("red", "blue", "green")]
    frames[0].save(source, "GIF", save_all=True, append_images=frames[1:], duration=100)

    def normalize():
        return raster.normalize_raster(source.getvalue(), "image/gif", (8, 8), allow_animated=True)

    monkeypatch.setattr(raster, "MAX_ANIMATED_PIXELS", 3 * 16 * 16)
    with Image.open(BytesIO(normalize())) as image:
        assert image.size == (8, 8) and image.n_frames == 3
    monkeypatch.setattr(raster, "MAX_ANIMATED_PIXELS", 3 * 16 * 16 - 1)
    with pytest.raises(ValueError, match="invalid image"):
        normalize()
