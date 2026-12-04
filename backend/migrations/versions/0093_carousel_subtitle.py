"""Add editable homepage carousel subtitles."""

from uuid import UUID

import sqlalchemy as sa
from alembic import op

revision = "0093_carousel_subtitle"
down_revision = "0092_account_notifications"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "site_carousel", sa.Column("subtitle", sa.String(60), nullable=False, server_default="")
    )
    slides = sa.table(
        "site_carousel",
        sa.column("id", sa.Uuid),
        sa.column("title", sa.String),
        sa.column("image_url", sa.String),
        sa.column("subtitle", sa.String),
    )
    for slide_id, title, image_url, subtitle in (
        (
            "b0f378c2-4924-42bc-831f-6ab49b13c4dc",
            "练习中心",
            "/images/home-banner.svg",
            "每天一道题，稳步提升。",
        ),
        (
            "cc550e49-9656-4481-9de3-182eda96933d",
            "算法星图",
            "/images/algorithm-atlas.svg",
            "探索算法，发现新的解法。",
        ),
    ):
        op.execute(
            slides.update()
            .where(
                slides.c.id == UUID(slide_id),
                slides.c.title == title,
                slides.c.image_url == image_url,
            )
            .values(subtitle=subtitle)
        )
    op.execute("GRANT UPDATE (subtitle) ON site_carousel TO kf_oj_platform")


def downgrade():
    op.drop_column("site_carousel", "subtitle")
